from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from typing import Protocol

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id
from verified_rag.telemetry import StageMeasurement


class LeaseLost(RuntimeError):
    pass


class StepAlreadyCompleted(RuntimeError):
    pass


class StepFailure(RuntimeError):
    code = "step_failure"
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        persist: Callable[[sqlite3.Connection], None] | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.persist = persist


class RetryableStepFailure(StepFailure):
    code = "retryable_step_failure"
    retryable = True


class PermanentStepFailure(StepFailure):
    code = "permanent_step_failure"


@dataclass(frozen=True)
class RunClaim:
    run_id: str
    paper_id: str
    document_version_id: str
    run_kind: str
    current_step: str
    config_version: str
    owner: str
    lease_expires_at: str


PersistCallback = Callable[[sqlite3.Connection], None]


@dataclass(frozen=True)
class StepOutcome:
    next_step: str | None
    artifact_manifest: Mapping[str, object] = field(default_factory=dict)
    target_status: str = "queued"
    persist: PersistCallback | None = None


class StepHandler(Protocol):
    def __call__(self, claim: RunClaim) -> StepOutcome: ...


def _as_utc(value: datetime | None = None) -> datetime:
    current = value or datetime.now(UTC)
    if current.tzinfo is None:
        raise ValueError("Worker timestamps must be timezone-aware")
    return current.astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds")


class WorkerRepository:
    """Atomic leases and checkpoints for the single durable worker."""

    def __init__(self, database: Database, settings: Settings):
        self.database = database
        self.settings = settings

    def claim_next(
        self,
        owner: str,
        *,
        supported_steps: Sequence[str],
        now: datetime | None = None,
    ) -> RunClaim | None:
        if not owner.strip():
            raise ValueError("Lease owner must not be empty")
        if not supported_steps:
            return None
        claimed_at = _as_utc(now)
        lease_expires = claimed_at + timedelta(seconds=self.settings.worker_lease_seconds)
        placeholders = ",".join("?" for _ in supported_steps)
        with self.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._recover_expired_in_transaction(connection, claimed_at)
                row = connection.execute(
                    f"""
                    SELECT run_id, paper_id, document_version_id, run_kind,
                           current_step, config_version, status
                    FROM pipeline_runs
                    WHERE status IN ('queued','retrying')
                      AND cancel_requested = 0
                      AND pause_requested = 0
                      AND current_step IN ({placeholders})
                    ORDER BY CASE current_step
                               WHEN 'I6_activate' THEN 0
                               WHEN 'I3_verify' THEN 1
                               WHEN 'I2_extract' THEN 2
                               WHEN 'I1_parse' THEN 3
                               ELSE 4
                             END,
                             updated_at, run_id
                    LIMIT 1
                    """,
                    tuple(supported_steps),
                ).fetchone()
                if row is None:
                    connection.commit()
                    return None
                changed = connection.execute(
                    """
                    UPDATE pipeline_runs
                    SET status = 'running', lease_owner = ?, lease_expires_at = ?,
                        started_at = COALESCE(started_at, ?), updated_at = ?,
                        error_code = NULL, error_message = NULL
                    WHERE run_id = ? AND status = ?
                    """,
                    (
                        owner,
                        _iso(lease_expires),
                        _iso(claimed_at),
                        _iso(claimed_at),
                        row["run_id"],
                        row["status"],
                    ),
                ).rowcount
                if changed != 1:
                    raise LeaseLost(f"Run {row['run_id']} was claimed concurrently")
                self._event(
                    connection,
                    row["run_id"],
                    "claimed",
                    row["status"],
                    "running",
                    {"owner": owner, "lease_expires_at": _iso(lease_expires)},
                    _iso(claimed_at),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return RunClaim(
            run_id=row["run_id"],
            paper_id=row["paper_id"],
            document_version_id=row["document_version_id"],
            run_kind=row["run_kind"],
            current_step=row["current_step"],
            config_version=row["config_version"],
            owner=owner,
            lease_expires_at=_iso(lease_expires),
        )

    def renew_lease(
        self, claim: RunClaim, *, now: datetime | None = None
    ) -> RunClaim:
        renewed_at = _as_utc(now)
        expires = renewed_at + timedelta(seconds=self.settings.worker_lease_seconds)
        with self.database.connection() as connection, connection:
            changed = connection.execute(
                """
                UPDATE pipeline_runs
                SET lease_expires_at = ?, updated_at = ?
                WHERE run_id = ? AND status = 'running' AND lease_owner = ?
                  AND lease_expires_at > ?
                """,
                (
                    _iso(expires),
                    _iso(renewed_at),
                    claim.run_id,
                    claim.owner,
                    _iso(renewed_at),
                ),
            ).rowcount
            if changed != 1:
                raise LeaseLost(f"Lease for run {claim.run_id} is no longer owned by {claim.owner}")
            self._event(
                connection,
                claim.run_id,
                "lease_renewed",
                "running",
                "running",
                {"owner": claim.owner, "lease_expires_at": _iso(expires)},
                _iso(renewed_at),
            )
        return RunClaim(**{**claim.__dict__, "lease_expires_at": _iso(expires)})

    def begin_step(self, claim: RunClaim, *, now: datetime | None = None) -> int:
        started_at = _iso(_as_utc(now))
        with self.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._assert_lease(connection, claim, started_at)
                completed = connection.execute(
                    """
                    SELECT 1 FROM pipeline_steps
                    WHERE run_id = ? AND step_name = ? AND status = 'completed'
                    """,
                    (claim.run_id, claim.current_step),
                ).fetchone()
                if completed:
                    raise StepAlreadyCompleted(
                        f"Step {claim.current_step} for {claim.run_id} is already complete"
                    )
                attempt = connection.execute(
                    """
                    SELECT COALESCE(max(attempt), 0) + 1
                    FROM pipeline_steps WHERE run_id = ? AND step_name = ?
                    """,
                    (claim.run_id, claim.current_step),
                ).fetchone()[0]
                connection.execute(
                    """
                    INSERT INTO pipeline_steps (
                      run_id, step_name, status, attempt, started_at
                    ) VALUES (?, ?, 'running', ?, ?)
                    """,
                    (claim.run_id, claim.current_step, attempt, started_at),
                )
                self._event(
                    connection,
                    claim.run_id,
                    "step_started",
                    "running",
                    "running",
                    {"step": claim.current_step, "attempt": attempt},
                    started_at,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return attempt

    def complete_step(
        self,
        claim: RunClaim,
        attempt: int,
        outcome: StepOutcome,
        *,
        now: datetime | None = None,
    ) -> str:
        completed_at = _iso(_as_utc(now))
        if outcome.target_status not in {"queued", "staged", "active", "completed"}:
            raise ValueError(f"Unsupported successful target status: {outcome.target_status}")
        with self.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                run = self._assert_lease(connection, claim, completed_at)
                if run["cancel_requested"]:
                    connection.execute(
                        """
                        UPDATE pipeline_steps
                        SET status = 'cancelled', finished_at = ?,
                            error_message = 'Cancelled by user at a safe checkpoint.'
                        WHERE run_id = ? AND step_name = ? AND attempt = ?
                          AND status = 'running'
                        """,
                        (completed_at, claim.run_id, claim.current_step, attempt),
                    )
                    connection.execute(
                        """
                        UPDATE pipeline_runs
                        SET status = 'cancelled', updated_at = ?, finished_at = ?,
                            lease_owner = NULL, lease_expires_at = NULL
                        WHERE run_id = ? AND status = 'running' AND lease_owner = ?
                        """,
                        (completed_at, completed_at, claim.run_id, claim.owner),
                    )
                    self._event(
                        connection,
                        claim.run_id,
                        "cancelled",
                        "running",
                        "cancelled",
                        {
                            "step": claim.current_step,
                            "attempt": attempt,
                            "result_discarded": True,
                        },
                        completed_at,
                    )
                    connection.commit()
                    return "cancelled"
                if outcome.persist is not None:
                    outcome.persist(connection)
                connection.execute(
                    """
                    UPDATE pipeline_steps
                    SET status = 'completed', progress_current = 1, progress_total = 1,
                        artifact_manifest_json = ?, finished_at = ?
                    WHERE run_id = ? AND step_name = ? AND attempt = ? AND status = 'running'
                    """,
                    (
                        canonical_json(outcome.artifact_manifest),
                        completed_at,
                        claim.run_id,
                        claim.current_step,
                        attempt,
                    ),
                )
                target = outcome.target_status
                event_type = "step_completed"
                if run["pause_requested"] and target == "queued":
                    target = "paused"
                    event_type = "paused"
                terminal = target in {"active", "completed", "cancelled"}
                connection.execute(
                    """
                    UPDATE pipeline_runs
                    SET status = ?, current_step = ?, updated_at = ?,
                        finished_at = CASE WHEN ? THEN ? ELSE NULL END,
                        lease_owner = NULL, lease_expires_at = NULL
                    WHERE run_id = ? AND status = 'running' AND lease_owner = ?
                    """,
                    (
                        target,
                        outcome.next_step,
                        completed_at,
                        int(terminal),
                        completed_at,
                        claim.run_id,
                        claim.owner,
                    ),
                )
                self._event(
                    connection,
                    claim.run_id,
                    event_type,
                    "running",
                    target,
                    {"step": claim.current_step, "attempt": attempt},
                    completed_at,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return target

    def fail_step(
        self,
        claim: RunClaim,
        attempt: int,
        failure: StepFailure,
        *,
        now: datetime | None = None,
    ) -> str:
        failed_at = _iso(_as_utc(now))
        with self.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                run = self._assert_lease(connection, claim, failed_at)
                if run["cancel_requested"]:
                    connection.execute(
                        """
                        UPDATE pipeline_steps
                        SET status = 'cancelled', finished_at = ?,
                            error_message = 'Cancelled by user at a safe checkpoint.'
                        WHERE run_id = ? AND step_name = ? AND attempt = ?
                          AND status = 'running'
                        """,
                        (failed_at, claim.run_id, claim.current_step, attempt),
                    )
                    connection.execute(
                        """
                        UPDATE pipeline_runs
                        SET status = 'cancelled', updated_at = ?, finished_at = ?,
                            error_code = NULL, error_message = NULL,
                            lease_owner = NULL, lease_expires_at = NULL
                        WHERE run_id = ? AND status = 'running' AND lease_owner = ?
                        """,
                        (failed_at, failed_at, claim.run_id, claim.owner),
                    )
                    self._event(
                        connection,
                        claim.run_id,
                        "cancelled",
                        "running",
                        "cancelled",
                        {
                            "step": claim.current_step,
                            "attempt": attempt,
                            "result_discarded": True,
                            "external_failure": failure.code,
                        },
                        failed_at,
                    )
                    connection.commit()
                    return "cancelled"
                if failure.persist is not None:
                    failure.persist(connection)
                retry_count = run["retry_count"] + 1
                target = (
                    "retrying"
                    if failure.retryable and retry_count <= self.settings.worker_max_retries
                    else "failed"
                )
                connection.execute(
                    """
                    UPDATE pipeline_steps
                    SET status = 'failed', error_message = ?, finished_at = ?
                    WHERE run_id = ? AND step_name = ? AND attempt = ? AND status = 'running'
                    """,
                    (failure.message, failed_at, claim.run_id, claim.current_step, attempt),
                )
                connection.execute(
                    """
                    UPDATE pipeline_runs
                    SET status = ?, retry_count = ?, error_code = ?, error_message = ?,
                        updated_at = ?, finished_at = CASE WHEN ? = 'failed' THEN ? ELSE NULL END,
                        lease_owner = NULL, lease_expires_at = NULL
                    WHERE run_id = ? AND lease_owner = ?
                    """,
                    (
                        target,
                        retry_count,
                        failure.code,
                        failure.message,
                        failed_at,
                        target,
                        failed_at,
                        claim.run_id,
                        claim.owner,
                    ),
                )
                self._event(
                    connection,
                    claim.run_id,
                    "step_failed",
                    "running",
                    target,
                    {
                        "step": claim.current_step,
                        "attempt": attempt,
                        "error_code": failure.code,
                        "retryable": failure.retryable,
                    },
                    failed_at,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return target

    def recover_expired_leases(self, *, now: datetime | None = None) -> list[str]:
        recovered_at = _as_utc(now)
        with self.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                recovered = self._recover_expired_in_transaction(connection, recovered_at)
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return recovered

    def _recover_expired_in_transaction(
        self, connection: sqlite3.Connection, now: datetime
    ) -> list[str]:
        timestamp = _iso(now)
        rows = connection.execute(
            """
            SELECT run_id, status, retry_count FROM pipeline_runs
            WHERE status = 'running' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?
            """,
            (timestamp,),
        ).fetchall()
        recovered: list[str] = []
        for row in rows:
            retry_count = row["retry_count"] + 1
            if not self.settings.auto_recover_interrupted_runs:
                target = "recovery_required"
            elif retry_count <= self.settings.worker_max_retries:
                target = "queued"
            else:
                target = "failed"
            connection.execute(
                """
                UPDATE pipeline_steps
                SET status = 'failed', finished_at = ?,
                    error_message = 'Worker lease expired; the step is safe to retry.'
                WHERE run_id = ? AND status = 'running'
                """,
                (timestamp, row["run_id"]),
            )
            connection.execute(
                """
                UPDATE pipeline_runs
                SET status = ?, retry_count = ?,
                    lease_owner = NULL, lease_expires_at = NULL,
                    error_code = 'worker_lease_expired',
                    error_message = 'The previous worker stopped before its durable checkpoint.',
                    updated_at = ?,
                    finished_at = CASE WHEN ? = 'failed' THEN ? ELSE NULL END
                WHERE run_id = ? AND status = 'running'
                """,
                (target, retry_count, timestamp, target, timestamp, row["run_id"]),
            )
            self._event(
                connection,
                row["run_id"],
                "lease_expired",
                "running",
                target,
                {
                    "auto_recovered": target == "queued",
                    "retry_budget_exhausted": target == "failed",
                },
                timestamp,
            )
            recovered.append(row["run_id"])
        return recovered

    @staticmethod
    def _assert_lease(
        connection: sqlite3.Connection, claim: RunClaim, at_timestamp: str
    ) -> sqlite3.Row:
        row = connection.execute(
            """
            SELECT status, current_step, retry_count, pause_requested, cancel_requested
            FROM pipeline_runs
            WHERE run_id = ? AND status = 'running' AND lease_owner = ?
              AND lease_expires_at > ?
            """,
            (claim.run_id, claim.owner, at_timestamp),
        ).fetchone()
        if row is None or row["current_step"] != claim.current_step:
            raise LeaseLost(f"Lease for run {claim.run_id} is no longer valid")
        return row

    @staticmethod
    def _event(
        connection: sqlite3.Connection,
        run_id: str,
        event_type: str,
        from_status: str,
        to_status: str,
        details: Mapping[str, object],
        created_at: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO pipeline_run_events (
              event_id, run_id, event_type, from_status, to_status, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_id("event"),
                run_id,
                event_type,
                from_status,
                to_status,
                json.dumps(details, sort_keys=True, separators=(",", ":")),
                created_at,
            ),
        )


class PipelineWorker:
    def __init__(
        self,
        repository: WorkerRepository,
        *,
        owner: str,
        handlers: Mapping[str, StepHandler],
        heartbeat_interval_seconds: float | None = None,
    ):
        self.repository = repository
        self.owner = owner
        self.handlers = dict(handlers)
        self.heartbeat_interval_seconds = heartbeat_interval_seconds or max(
            1.0, min(60.0, repository.settings.worker_lease_seconds / 3)
        )

    def _run_handler_with_heartbeat(
        self, claim: RunClaim
    ) -> StepOutcome:
        stop = Event()
        heartbeat_errors: list[Exception] = []

        def heartbeat() -> None:
            while not stop.wait(self.heartbeat_interval_seconds):
                try:
                    self.repository.renew_lease(claim)
                except Exception as exc:  # noqa: BLE001 - heartbeat failure is captured
                    heartbeat_errors.append(exc)
                    return

        thread = Thread(
            target=heartbeat,
            name=f"lease-heartbeat-{claim.run_id}",
            daemon=True,
        )
        thread.start()
        try:
            outcome = self.handlers[claim.current_step](claim)
        finally:
            stop.set()
            thread.join(timeout=self.heartbeat_interval_seconds + 1)
        if heartbeat_errors:
            raise heartbeat_errors[0]
        return outcome

    def _fail_if_owned(
        self, claim: RunClaim, attempt: int, failure: StepFailure
    ) -> None:
        try:
            self.repository.fail_step(claim, attempt, failure)
        except LeaseLost:
            # Another worker can safely recover the expired checkpoint. A lost
            # lease must not terminate the continuous worker process.
            return

    def _record_telemetry(
        self,
        claim: RunClaim,
        attempt: int,
        measurement: Mapping[str, object],
        *,
        status: str,
        manifest: Mapping[str, object] | None = None,
    ) -> None:
        artifact_manifest = dict(manifest or {})
        routed = artifact_manifest.get("routed_pages")
        if routed is None:
            routed = artifact_manifest.get("specialist_routed_pages")
        if isinstance(routed, list):
            routed_pages = len(routed)
        elif isinstance(routed, int):
            routed_pages = routed
        else:
            routed_pages = None
        artifact_bytes = sum(
            int(value)
            for key, value in artifact_manifest.items()
            if key.endswith("_bytes") and isinstance(value, int) and value >= 0
        )
        policy_fingerprint = artifact_manifest.get("policy_fingerprint")
        if not (
            isinstance(policy_fingerprint, str)
            and len(policy_fingerprint) == 64
        ):
            policy_fingerprint = None
        isolated = artifact_manifest.get("isolated_process_usage")
        if not isinstance(isolated, dict):
            isolated = {}

        def combined(name: str, isolated_name: str | None = None):
            primary = measurement.get(name)
            secondary = isolated.get(isolated_name or name)
            values = [
                value
                for value in (primary, secondary)
                if isinstance(value, (int, float))
            ]
            return sum(values) if values else None

        peak_values = [
            value
            for value in (
                measurement.get("peak_memory_bytes"),
                isolated.get("peak_process_memory_bytes"),
                isolated.get("peak_job_memory_bytes"),
            )
            if isinstance(value, (int, float))
        ]
        try:
            with self.repository.database.connection() as connection, connection:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO stage_telemetry (
                      telemetry_id, run_id, step_name, attempt,
                      policy_fingerprint, wall_seconds, cpu_user_seconds,
                      cpu_kernel_seconds, peak_memory_bytes, read_bytes,
                      write_bytes, routed_pages, artifact_bytes, status,
                      details_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("telemetry"),
                        claim.run_id,
                        claim.current_step,
                        attempt,
                        policy_fingerprint,
                        measurement["wall_seconds"],
                        combined("cpu_user_seconds"),
                        combined("cpu_kernel_seconds"),
                        max(peak_values) if peak_values else None,
                        combined("read_bytes"),
                        combined("write_bytes"),
                        routed_pages,
                        artifact_bytes or None,
                        status,
                        canonical_json(
                            {
                                "manifest_keys": sorted(artifact_manifest),
                                "telemetry_policy": "production-stage-v1",
                            }
                        ),
                        utc_now(),
                    ),
                )
        except sqlite3.Error:
            # Telemetry must not change the stage's correctness or activation result.
            return

    def run_once(self) -> RunClaim | None:
        claim = self.repository.claim_next(
            self.owner, supported_steps=tuple(self.handlers)
        )
        if claim is None:
            return None
        attempt = self.repository.begin_step(claim)
        measurement = StageMeasurement.start()
        try:
            outcome = self._run_handler_with_heartbeat(claim)
        except StepFailure as failure:
            self._fail_if_owned(claim, attempt, failure)
            self._record_telemetry(
                claim,
                attempt,
                measurement.finish(),
                status="failed",
            )
            return claim
        except LeaseLost:
            self._record_telemetry(
                claim,
                attempt,
                measurement.finish(),
                status="cancelled",
            )
            return claim
        except Exception as exc:  # noqa: BLE001 - worker boundary records all failures
            self._fail_if_owned(
                claim,
                attempt,
                PermanentStepFailure(f"Unhandled {type(exc).__name__}: {exc}"),
            )
            self._record_telemetry(
                claim,
                attempt,
                measurement.finish(),
                status="failed",
            )
            return claim
        try:
            target = self.repository.complete_step(claim, attempt, outcome)
            self._record_telemetry(
                claim,
                attempt,
                measurement.finish(),
                status="cancelled" if target == "cancelled" else "completed",
                manifest=outcome.artifact_manifest,
            )
        except LeaseLost:
            self._record_telemetry(
                claim,
                attempt,
                measurement.finish(),
                status="cancelled",
                manifest=outcome.artifact_manifest,
            )
            return claim
        except Exception as exc:  # noqa: BLE001 - persistence boundary is fail-closed
            self._fail_if_owned(
                claim,
                attempt,
                PermanentStepFailure(f"Checkpoint persistence failed: {exc}"),
            )
            self._record_telemetry(
                claim,
                attempt,
                measurement.finish(),
                status="failed",
                manifest=outcome.artifact_manifest,
            )
        return claim
