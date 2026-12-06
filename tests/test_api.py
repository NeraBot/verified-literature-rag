from __future__ import annotations

from conftest import make_pdf
from fastapi.testclient import TestClient

from verified_rag.api import create_app
from verified_rag.bootstrap import DependencyBootstrapService
from verified_rag.config import Settings
from verified_rag.grobid_sidecar import (
    SIDECAR_ACCURACY_CONTRACT,
    GrobidSidecarStatus,
)


def test_health_and_upload_endpoint(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        health = client.get("/api/health")
        retrieval_health = client.get("/api/health/retrieval")
        response = client.post(
            "/api/uploads",
            files={"file": ("paper.pdf", make_pdf(marker="api"), "application/pdf")},
            data={"title": "Endpoint paper", "authors_json": '["One Author"]'},
        )

    assert health.status_code == 200
    assert health.json() == {"status": "ok", "database": "ok", "schema_version": 23}
    assert retrieval_health.status_code == 200
    assert retrieval_health.json()["configured"] is False
    assert retrieval_health.json()["last_evaluation"] is None
    assert response.status_code == 201
    assert response.json()["status"] == "queued"
    assert response.json()["current_step"] == "I1_parse"


def test_first_launch_routes_through_dependencies_then_models(
    settings: Settings,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        DependencyBootstrapService,
        "status",
        lambda _self: {
            "format": "verified-rag-dependency-bootstrap-v1",
            "ready": False,
            "blockers": ["ollama", "grobid"],
        },
    )
    with TestClient(create_app(settings)) as client:
        first_launch = client.get("/", follow_redirects=False)
        setup_page = client.get("/setup")
        models_page = client.get("/models")
        client.app.state.local_models.select("portable-8g-system-v1")
        monkeypatch.setattr(
            DependencyBootstrapService,
            "status",
            lambda _self: {
                "format": "verified-rag-dependency-bootstrap-v1",
                "ready": True,
                "blockers": [],
            },
        )
        configured_launch = client.get("/", follow_redirects=False)

    assert first_launch.status_code == 307
    assert first_launch.headers["location"] == "/setup"
    assert setup_page.status_code == 200
    assert "Prepare local dependencies" in setup_page.text
    assert "/api/setup/dependencies" in setup_page.text
    assert "/api/setup/dependencies/${encodeURIComponent(dependency)}/start" in (
        setup_page.text
    )
    assert "setupRequestActive" in setup_page.text
    assert "Repeated starts are intentionally blocked" in setup_page.text
    assert "A single startup is already running" in setup_page.text
    assert "Startup failed without a diagnostic" in setup_page.text
    assert "Download and verify local parser" in setup_page.text
    assert "Start and verify local parser" in setup_page.text
    assert "GROBID startup progress" in setup_page.text
    assert "Active library review boundary" in setup_page.text
    assert "active_corpus_review_summary" in setup_page.text
    assert "Stage ${index} of ${total}" in setup_page.text
    assert "progress-bar indeterminate" in setup_page.text
    assert models_page.status_code == 200
    assert "Choose your reasoning engine" in models_page.text
    assert "Use recommended profile" in models_page.text
    assert "Install compatible profiles" in models_page.text
    assert "Installed does not mean certified" in models_page.text
    assert "Local-only inference is enforced" in models_page.text
    assert 'href="/models">Local Models</a>' in models_page.text
    assert "/api/local-models" in models_page.text
    assert "/api/health/alpha" in models_page.text
    assert configured_launch.status_code == 307
    assert configured_launch.headers["location"] == "/ask"


def test_review_counts_agree_across_review_setup_and_readiness(
    settings: Settings,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        DependencyBootstrapService,
        "status",
        lambda _self: {
            "format": "verified-rag-dependency-bootstrap-v1",
            "ready": False,
            "local_only": True,
            "system": {
                "total_system_memory_bytes": 0,
                "available_disk_bytes": 0,
            },
            "dependencies": [],
            "operations": {},
        },
    )
    with TestClient(create_app(settings)) as client:
        canonical = client.get(
            "/api/parser-review/summary",
            params={"active_only": True},
        ).json()
        setup = client.get("/api/setup/dependencies").json()
        readiness = client.get("/api/health/alpha").json()

    assert setup["active_corpus_review_summary"] == canonical
    assert readiness["active_corpus_review_summary"] == canonical


def test_setup_rejects_starting_an_unavailable_grobid_runtime(
    settings: Settings,
) -> None:
    class MissingGrobid:
        def status(self) -> GrobidSidecarStatus:
            return GrobidSidecarStatus(
                installed=False,
                reachable=False,
                can_start=False,
                managed=False,
                ownership="none",
                version=None,
                detail="Docker Desktop is required.",
                root=None,
                certification_id=None,
                accuracy_contract=SIDECAR_ACCURACY_CONTRACT,
            )

        def start(self) -> GrobidSidecarStatus:
            raise FileNotFoundError("Docker Desktop is required.")

        def stop(self, *, timeout_seconds: float = 10.0) -> None:
            del timeout_seconds

    isolated = settings.model_copy(update={"grobid_url": "http://127.0.0.1:9"})
    with TestClient(
        create_app(isolated, grobid_sidecar=MissingGrobid())  # type: ignore[arg-type]
    ) as client:
        response = client.post("/api/setup/dependencies/grobid/start")

    assert response.status_code == 409
    assert "Docker Desktop is required" in response.json()["detail"]


def test_retrieval_preview_requires_an_active_corpus_index(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        response = client.get(
            "/api/retrieval/preview",
            params={"q": "Which papers discuss semantic parsing?"},
        )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "corpus_index_unavailable"
    assert "Build the Phase 2 corpus index" in response.json()["detail"]["message"]


def test_library_reset_requires_exact_confirmation_and_is_scheduled(
    settings: Settings,
) -> None:
    with TestClient(create_app(settings)) as client:
        page = client.get("/library")
        rejected = client.post(
            "/api/library/reset",
            data={"confirmation": "reset"},
        )
        accepted = client.post(
            "/api/library/reset",
            data={"confirmation": "RESET LIBRARY"},
        )
        scheduled_page = client.get("/library")

    assert page.status_code == 200
    assert "Reset library" in page.text
    assert rejected.status_code == 400
    assert "RESET LIBRARY" in rejected.json()["detail"]
    assert accepted.status_code == 202
    assert accepted.json()["status"] == "scheduled"
    assert accepted.json()["restart_required"] is True
    assert scheduled_page.status_code == 200
    assert "Library reset scheduled" in scheduled_page.text


def test_per_paper_removal_hides_paper_and_exact_reupload_restores_it(
    settings: Settings,
) -> None:
    payload = make_pdf(marker="remove and restore")
    with TestClient(create_app(settings)) as client:
        uploaded = client.post(
            "/api/uploads",
            files={"file": ("paper.pdf", payload, "application/pdf")},
            data={"title": "Removable paper"},
        )
        paper_id = uploaded.json()["paper_id"]
        original_run_id = uploaded.json()["run_id"]
        with client.app.state.database.connection() as connection, connection:
            connection.execute(
                """
                UPDATE pipeline_runs
                SET status = 'active', updated_at = current_timestamp
                WHERE run_id = ?
                """,
                (original_run_id,),
            )
            connection.execute(
                """
                UPDATE papers
                SET status = 'active', active_run_id = ?
                WHERE paper_id = ?
                """,
                (original_run_id, paper_id),
            )

        rejected = client.post(
            f"/api/library/{paper_id}/remove",
            data={"confirmation": "remove"},
        )
        removed = client.post(
            f"/api/library/{paper_id}/remove",
            data={"confirmation": "REMOVE PAPER"},
        )
        library = client.get("/library")
        restored = client.post(
            "/api/uploads",
            files={"file": ("same-paper.pdf", payload, "application/pdf")},
            data={"title": "Restored paper"},
        )

        with client.app.state.database.connection() as connection:
            paper = connection.execute(
                "SELECT status, tombstoned_at FROM papers WHERE paper_id = ?",
                (paper_id,),
            ).fetchone()
            refresh = connection.execute(
                """
                SELECT reason, status
                FROM retrieval_refresh_queue
                ORDER BY created_at DESC
                LIMIT 1
                """
            ).fetchone()

    assert rejected.status_code == 409
    assert "REMOVE PAPER" in rejected.json()["detail"]
    assert removed.status_code == 200
    assert removed.json()["status"] == "removed"
    assert "Removable paper" not in library.text
    assert restored.status_code == 201
    assert restored.json()["paper_id"] == paper_id
    assert restored.json()["run_id"] != original_run_id
    assert tuple(paper) == ("pending", None)
    assert tuple(refresh) == ("paper_removed", "completed")


def test_ask_requires_a_selected_generation_profile(settings: Settings) -> None:
    strict = settings.model_copy(update={"require_selected_generation_profile": True})
    with TestClient(create_app(strict)) as client:
        ask_page = client.get("/ask")
        single = client.post(
            "/api/ask",
            json={"paper": "p-missing", "question": "What is the method?"},
        )
        corpus = client.post(
            "/api/ask/corpus",
            json={"question": "How do the papers differ?"},
        )

    assert "deterministic evidence views" in ask_page.text
    assert single.status_code == 409
    assert single.json()["detail"]["code"] == "local_model_not_selected"
    assert corpus.status_code == 409
    assert corpus.json()["detail"]["code"] == "local_model_not_selected"


def test_upload_endpoint_returns_existing_identity_for_exact_duplicate(
    settings: Settings,
) -> None:
    payload = make_pdf(marker="duplicate api")
    with TestClient(create_app(settings)) as client:
        first = client.post(
            "/api/uploads",
            files={"file": ("paper.pdf", payload, "application/pdf")},
            data={"title": "First"},
        )
        duplicate = client.post(
            "/api/uploads",
            files={"file": ("copy.pdf", payload, "application/pdf")},
            data={"title": "Copy"},
        )

    assert first.status_code == 201
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "exact_duplicate"
    assert (
        duplicate.json()["detail"]["existing"]["paper_id"] == first.json()["paper_id"]
    )


def test_run_activity_endpoints(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        uploaded = client.post(
            "/api/uploads",
            files={
                "file": ("paper.pdf", make_pdf(marker="activity"), "application/pdf")
            },
            data={"title": "Activity paper"},
        ).json()
        listing = client.get("/api/runs?limit=1")
        detail = client.get(f"/api/runs/{uploaded['run_id']}")
        missing = client.get("/api/runs/r-missing")

    assert listing.status_code == 200
    assert listing.json()[0]["run_id"] == uploaded["run_id"]
    assert listing.json()[0]["title"] == "Activity paper"
    assert detail.status_code == 200
    assert detail.json()["run"]["current_step"] == "I1_parse"
    assert detail.json()["steps"][0]["step_name"] == "I0_validate"
    assert detail.json()["events"] == []
    assert detail.json()["timing"]["eta_lower_seconds"] > 0
    assert (
        detail.json()["timing"]["eta_upper_seconds"]
        >= detail.json()["timing"]["eta_lower_seconds"]
    )
    assert detail.json()["timing"]["confidence"] == "low"
    assert detail.json()["timing"]["basis"] == "laptop_baseline"
    assert missing.status_code == 404


def test_upload_page_has_durable_progress_feedback(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        response = client.get("/upload")

    assert response.status_code == 200
    assert "location.reload" not in response.text
    assert "XMLHttpRequest" in response.text
    assert 'id="upload-progress"' in response.text
    assert 'aria-live="polite"' in response.text
    assert "Upload complete. Checking PDF structure" in response.text
    assert "Processing failed at" in response.text
    assert "Estimated completion:" in response.text
    assert "conservative laptop baseline" in response.text
    assert "Cancel ingestion" in response.text
    assert "Retry parse" in response.text
    assert "/retry-parse" in response.text
    assert '<a href="/help">Help</a>' in response.text
    assert str(settings.max_upload_bytes) in response.text
    assert str(settings.max_pdf_pages) in response.text


def test_upload_endpoint_returns_actionable_invalid_pdf_error(
    settings: Settings,
) -> None:
    with TestClient(create_app(settings)) as client:
        response = client.post(
            "/api/uploads",
            files={"file": ("not-a-paper.pdf", b"plain text", "application/pdf")},
        )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_pdf"
    assert response.json()["detail"]["message"]


def test_queued_ingestion_can_be_cancelled_and_resumed(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        uploaded = client.post(
            "/api/uploads",
            files={
                "file": ("paper.pdf", make_pdf(marker="cancel api"), "application/pdf")
            },
            data={"title": "Cancellable paper"},
        ).json()
        cancelled = client.post(f"/api/runs/{uploaded['run_id']}/cancel")
        cancelled_detail = client.get(f"/api/runs/{uploaded['run_id']}")
        resumed = client.post(f"/api/runs/{uploaded['run_id']}/resume")

    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["can_resume"] is True
    assert cancelled_detail.json()["run"]["status"] == "cancelled"
    assert cancelled_detail.json()["events"][-1]["event_type"] == "cancelled"
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "queued"
    assert resumed.json()["current_step"] == "I1_parse"


def test_queued_ingestion_can_be_paused_and_resumed(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        uploaded = client.post(
            "/api/uploads",
            files={
                "file": ("paper.pdf", make_pdf(marker="pause api"), "application/pdf")
            },
            data={"title": "Pausable paper"},
        ).json()
        paused = client.post(f"/api/runs/{uploaded['run_id']}/pause")
        detail = client.get(f"/api/runs/{uploaded['run_id']}")
        resumed = client.post(f"/api/runs/{uploaded['run_id']}/resume")

    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"
    assert paused.json()["can_resume"] is True
    assert detail.json()["run"]["status"] == "paused"
    assert detail.json()["events"][-1]["event_type"] == "paused"
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "queued"


def test_failed_run_exposes_plain_language_help(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        uploaded = client.post(
            "/api/uploads",
            files={
                "file": ("paper.pdf", make_pdf(marker="help api"), "application/pdf")
            },
            data={"title": "Help paper"},
        ).json()
        with client.app.state.database.connection() as connection, connection:
            connection.execute(
                """
                UPDATE pipeline_runs SET status = 'failed', current_step = 'I3_verify',
                  error_code = 'verification_blocked',
                  error_message = 'One field failed verification.'
                WHERE run_id = ?
                """,
                (uploaded["run_id"],),
            )
        detail = client.get(f"/api/runs/{uploaded['run_id']}")
        help_page = client.get(f"/help?run={uploaded['run_id']}")

    assert detail.json()["diagnostics"]["title"] == (
        "Extracted claims did not pass source verification"
    )
    assert detail.json()["diagnostics"]["help_url"].endswith(uploaded["run_id"])
    assert help_page.status_code == 200
    assert "The paper was deliberately not activated" in help_page.text
    assert uploaded["run_id"] in help_page.text


def test_failed_parse_can_be_retried_without_duplicate_run(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        uploaded = client.post(
            "/api/uploads",
            files={
                "file": ("paper.pdf", make_pdf(marker="retry parse"), "application/pdf")
            },
            data={"title": "Retry parse paper"},
        ).json()
        with client.app.state.database.connection() as connection, connection:
            connection.execute(
                """
                UPDATE pipeline_runs
                SET status = 'failed', retry_count = 1,
                    error_code = 'permanent_step_failure',
                    error_message = 'Checkpoint persistence failed.',
                    finished_at = updated_at
                WHERE run_id = ?
                """,
                (uploaded["run_id"],),
            )

        retried = client.post(f"/api/runs/{uploaded['run_id']}/retry-parse")
        repeated = client.post(f"/api/runs/{uploaded['run_id']}/retry-parse")

        with client.app.state.database.connection() as connection:
            run = connection.execute(
                """
                SELECT status, current_step, retry_count, error_code,
                       error_message, finished_at
                FROM pipeline_runs WHERE run_id = ?
                """,
                (uploaded["run_id"],),
            ).fetchone()
            events = connection.execute(
                """
                SELECT event_type, from_status, to_status, details_json
                FROM pipeline_run_events
                WHERE run_id = ? AND event_type = 'requeued'
                """,
                (uploaded["run_id"],),
            ).fetchall()

    assert retried.status_code == 200
    assert retried.json() == {
        "run_id": uploaded["run_id"],
        "status": "queued",
        "current_step": "I1_parse",
    }
    assert repeated.status_code == 409
    assert tuple(run) == ("queued", "I1_parse", 0, None, None, None)
    assert len(events) == 1
    assert tuple(events[0][:3]) == ("requeued", "failed", "queued")
    assert '"step": "I1_parse"' in events[0]["details_json"]
