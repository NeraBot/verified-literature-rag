from __future__ import annotations

from conftest import make_pdf
from fastapi.testclient import TestClient

from verified_rag.api import create_app
from verified_rag.config import Settings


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
    assert health.json() == {"status": "ok", "database": "ok", "schema_version": 13}
    assert retrieval_health.status_code == 200
    assert retrieval_health.json()["configured"] is False
    assert retrieval_health.json()["last_evaluation"] is None
    assert response.status_code == 201
    assert response.json()["status"] == "queued"
    assert response.json()["current_step"] == "I1_parse"


def test_retrieval_preview_requires_an_active_corpus_index(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        response = client.get(
            "/api/retrieval/preview",
            params={"q": "Which papers discuss semantic parsing?"},
        )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "corpus_index_unavailable"
    assert "Build the Phase 2 corpus index" in response.json()["detail"]["message"]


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
