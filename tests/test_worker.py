from __future__ import annotations

from datetime import UTC, datetime, timedelta
from io import BytesIO
from threading import Event

import pytest

from conftest import make_pdf
from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.uploads import UploadService
from verified_rag.worker import (
    LeaseLost,
    PipelineWorker,
    RetryableStepFailure,
    StepOutcome,
    WorkerRepository,
)


NOW = datetime(2026, 7, 17, 1, 0, tzinfo=UTC)


def registered_run(database: Database, settings: Settings, marker: str = "worker"):
    return UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker=marker)),
        filename=f"{marker}.pdf",
        content_type="application/pdf",
        title=marker,
    )


def test_only_one_worker_can_claim_a_run(database: Database, settings: Settings) -> None:
    registration = registered_run(database, settings)
    repository = WorkerRepository(database, settings)

    first = repository.claim_next("worker-a", supported_steps=["I1_parse"], now=NOW)
    second = repository.claim_next("worker-b", supported_steps=["I1_parse"], now=NOW)

    assert first is not None and first.run_id == registration.run_id
    assert second is None


def test_worker_finishes_later_pipeline_stages_before_starting_more_extraction(
    database: Database, settings: Settings
) -> None:
    extraction = registered_run(database, settings, "older-extraction")
    verification = registered_run(database, settings, "newer-verification")
    with database.connection() as connection, connection:
        connection.execute(
            """
            UPDATE pipeline_runs SET current_step = 'I2_extract', updated_at = ?
            WHERE run_id = ?
            """,
            ((NOW - timedelta(minutes=5)).isoformat(), extraction.run_id),
        )
        connection.execute(
            """
            UPDATE pipeline_runs SET current_step = 'I3_verify', updated_at = ?
            WHERE run_id = ?
            """,
            (NOW.isoformat(), verification.run_id),
        )

    claim = WorkerRepository(database, settings).claim_next(
        "stage-priority-worker",
        supported_steps=["I2_extract", "I3_verify"],
        now=NOW + timedelta(seconds=1),
    )

    assert claim is not None
    assert claim.run_id == verification.run_id
    assert claim.current_step == "I3_verify"


def test_checkpoint_requeues_next_stage_atomically(
    database: Database, settings: Settings
) -> None:
    registration = registered_run(database, settings)
    repository = WorkerRepository(database, settings)
    claim = repository.claim_next("worker-a", supported_steps=["I1_parse"], now=NOW)
    assert claim is not None
    attempt = repository.begin_step(claim, now=NOW + timedelta(seconds=1))

    def persist(connection):
        connection.execute(
            """
            INSERT INTO run_artifacts (
              artifact_id, run_id, artifact_kind, store_kind, artifact_uri,
              status, created_at
            ) VALUES ('ar-test', ?, 'test', 'filesystem', 'staged/test', 'verified', ?)
            """,
            (claim.run_id, NOW.isoformat()),
        )

    target = repository.complete_step(
        claim,
        attempt,
        StepOutcome(next_step="I2_extract", persist=persist, artifact_manifest={"ok": True}),
        now=NOW + timedelta(seconds=2),
    )
    with database.connection() as connection:
        run = connection.execute(
            "SELECT * FROM pipeline_runs WHERE run_id = ?", (registration.run_id,)
        ).fetchone()
        step = connection.execute(
            "SELECT * FROM pipeline_steps WHERE run_id = ? AND step_name = 'I1_parse'",
            (registration.run_id,),
        ).fetchone()
        event_types = [
            row[0]
            for row in connection.execute(
                "SELECT event_type FROM pipeline_run_events WHERE run_id = ? ORDER BY created_at",
                (registration.run_id,),
            )
        ]

    assert target == "queued"
    assert run["status"] == "queued"
    assert run["current_step"] == "I2_extract"
    assert run["lease_owner"] is None
    assert step["status"] == "completed"
    assert event_types == ["claimed", "step_started", "step_completed"]


def test_expired_lease_is_marked_and_auto_recovered(
    database: Database, settings: Settings
) -> None:
    registration = registered_run(database, settings)
    repository = WorkerRepository(database, settings)
    claim = repository.claim_next("worker-a", supported_steps=["I1_parse"], now=NOW)
    assert claim is not None
    repository.begin_step(claim, now=NOW + timedelta(seconds=1))

    recovered = repository.recover_expired_leases(
        now=NOW + timedelta(seconds=settings.worker_lease_seconds + 1)
    )
    with database.connection() as connection:
        run = connection.execute(
            "SELECT * FROM pipeline_runs WHERE run_id = ?", (registration.run_id,)
        ).fetchone()
        step = connection.execute(
            "SELECT * FROM pipeline_steps WHERE run_id = ? AND step_name = 'I1_parse'",
            (registration.run_id,),
        ).fetchone()

    assert recovered == [registration.run_id]
    assert run["status"] == "queued"
    assert run["retry_count"] == 1
    assert run["error_code"] == "worker_lease_expired"
    assert step["status"] == "failed"


def test_renew_rejects_an_expired_lease(database: Database, settings: Settings) -> None:
    registered_run(database, settings)
    repository = WorkerRepository(database, settings)
    claim = repository.claim_next("worker-a", supported_steps=["I1_parse"], now=NOW)
    assert claim is not None
    with pytest.raises(LeaseLost):
        repository.renew_lease(
            claim, now=NOW + timedelta(seconds=settings.worker_lease_seconds + 1)
        )


def test_expired_lease_stops_after_retry_budget(tmp_path) -> None:
    exhausted_settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "exhausted",
        worker_lease_seconds=60,
        grobid_timeout_seconds=30,
        worker_max_retries=0,
    )
    exhausted_db = Database(exhausted_settings)
    exhausted_db.initialize()
    registration = registered_run(exhausted_db, exhausted_settings, "exhausted")
    repository = WorkerRepository(exhausted_db, exhausted_settings)
    claim = repository.claim_next("worker-a", supported_steps=["I1_parse"], now=NOW)
    assert claim is not None
    repository.begin_step(claim, now=NOW + timedelta(seconds=1))

    repository.recover_expired_leases(now=NOW + timedelta(seconds=61))
    with exhausted_db.connection() as connection:
        run = connection.execute(
            "SELECT status, retry_count, finished_at FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
    assert run["status"] == "failed"
    assert run["retry_count"] == 1
    assert run["finished_at"] is not None


def test_retryable_failure_respects_retry_budget(
    database: Database, settings: Settings
) -> None:
    registration = registered_run(database, settings)
    repository = WorkerRepository(database, settings)
    claim = repository.claim_next("worker-a", supported_steps=["I1_parse"], now=NOW)
    assert claim is not None
    attempt = repository.begin_step(claim, now=NOW + timedelta(seconds=1))

    status = repository.fail_step(
        claim,
        attempt,
        RetryableStepFailure("temporary outage"),
        now=NOW + timedelta(seconds=2),
    )
    with database.connection() as connection:
        run = connection.execute(
            "SELECT * FROM pipeline_runs WHERE run_id = ?", (registration.run_id,)
        ).fetchone()
    assert status == "retrying"
    assert run["retry_count"] == 1


def test_cancellation_wins_when_in_flight_external_call_fails(
    database: Database, settings: Settings
) -> None:
    registration = registered_run(database, settings, "cancel failed call")
    repository = WorkerRepository(database, settings)
    claim = repository.claim_next("worker-cancel", supported_steps=["I1_parse"], now=NOW)
    assert claim is not None
    attempt = repository.begin_step(claim, now=NOW + timedelta(seconds=1))
    with database.connection() as connection, connection:
        connection.execute(
            "UPDATE pipeline_runs SET cancel_requested = 1 WHERE run_id = ?",
            (registration.run_id,),
        )

    persisted = False

    def must_not_persist(_connection):
        nonlocal persisted
        persisted = True

    status = repository.fail_step(
        claim,
        attempt,
        RetryableStepFailure("model timed out", persist=must_not_persist),
        now=NOW + timedelta(seconds=2),
    )

    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, retry_count, error_code FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        step = connection.execute(
            """
            SELECT status FROM pipeline_steps
            WHERE run_id = ? AND step_name = 'I1_parse' AND attempt = ?
            """,
            (registration.run_id, attempt),
        ).fetchone()
        event = connection.execute(
            """
            SELECT event_type, to_status FROM pipeline_run_events
            WHERE run_id = ? ORDER BY created_at DESC, event_id DESC LIMIT 1
            """,
            (registration.run_id,),
        ).fetchone()

    assert status == "cancelled"
    assert tuple(run) == ("cancelled", 0, None)
    assert step["status"] == "cancelled"
    assert tuple(event) == ("cancelled", "cancelled")
    assert persisted is False


def test_pipeline_worker_does_not_claim_unknown_stages(
    database: Database, settings: Settings
) -> None:
    registration = registered_run(database, settings)
    with database.connection() as connection, connection:
        connection.execute(
            "UPDATE pipeline_runs SET current_step = 'I2_extract' WHERE run_id = ?",
            (registration.run_id,),
        )
    worker = PipelineWorker(
        WorkerRepository(database, settings), owner="worker-a", handlers={"I1_parse": lambda _: StepOutcome(None)}
    )
    assert worker.run_once() is None


def test_pipeline_worker_renews_lease_during_long_handler(
    database: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    registration = registered_run(database, settings, "heartbeat")
    repository = WorkerRepository(database, settings)
    renewed = Event()
    original_renew = repository.renew_lease

    def track_renewal(claim):
        result = original_renew(claim)
        renewed.set()
        return result

    monkeypatch.setattr(repository, "renew_lease", track_renewal)

    def wait_for_heartbeat(_claim):
        assert renewed.wait(timeout=1)
        return StepOutcome(next_step="I2_extract")

    worker = PipelineWorker(
        repository,
        owner="worker-heartbeat",
        handlers={"I1_parse": wait_for_heartbeat},
        heartbeat_interval_seconds=0.01,
    )

    assert worker.run_once() is not None
    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, current_step FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        renewals = connection.execute(
            """
            SELECT count(*) FROM pipeline_run_events
            WHERE run_id = ? AND event_type = 'lease_renewed'
            """,
            (registration.run_id,),
        ).fetchone()[0]

    assert run["status"] == "queued"
    assert run["current_step"] == "I2_extract"
    assert renewals >= 1


def test_cancellation_discards_in_flight_result_at_safe_checkpoint(
    database: Database, settings: Settings
) -> None:
    registration = registered_run(database, settings, "cancel checkpoint")
    repository = WorkerRepository(database, settings)
    claim = repository.claim_next("worker-cancel", supported_steps=["I1_parse"])
    assert claim is not None
    attempt = repository.begin_step(claim)
    with database.connection() as connection, connection:
        connection.execute(
            "UPDATE pipeline_runs SET cancel_requested = 1 WHERE run_id = ?",
            (registration.run_id,),
        )

    def must_not_persist(connection):
        connection.execute(
            """
            INSERT INTO run_artifacts (
              artifact_id, run_id, artifact_kind, store_kind, artifact_uri,
              status, created_at
            ) VALUES ('ar-cancelled', ?, 'test', 'sqlite', 'discarded',
                      'staged', '2026-07-17T00:00:00Z')
            """,
            (registration.run_id,),
        )

    target = repository.complete_step(
        claim,
        attempt,
        StepOutcome(next_step="I2_extract", persist=must_not_persist),
    )
    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, current_step FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        step = connection.execute(
            """
            SELECT status FROM pipeline_steps
            WHERE run_id = ? AND step_name = 'I1_parse' AND attempt = ?
            """,
            (registration.run_id, attempt),
        ).fetchone()
        artifact = connection.execute(
            "SELECT 1 FROM run_artifacts WHERE artifact_id = 'ar-cancelled'"
        ).fetchone()

    assert target == "cancelled"
    assert run["status"] == "cancelled"
    assert run["current_step"] == "I1_parse"
    assert step["status"] == "cancelled"
    assert artifact is None
