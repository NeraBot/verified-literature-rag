from __future__ import annotations

from fastapi.testclient import TestClient

from conftest import make_pdf
from verified_rag.api import create_app
from verified_rag.config import Settings


def test_health_and_upload_endpoint(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        health = client.get("/api/health")
        response = client.post(
            "/api/uploads",
            files={"file": ("paper.pdf", make_pdf(marker="api"), "application/pdf")},
            data={"title": "Endpoint paper", "authors_json": '["One Author"]'},
        )

    assert health.status_code == 200
    assert health.json() == {"status": "ok", "database": "ok", "schema_version": 3}
    assert response.status_code == 201
    assert response.json()["status"] == "queued"
    assert response.json()["current_step"] == "I1_parse"


def test_upload_endpoint_returns_existing_identity_for_exact_duplicate(settings: Settings) -> None:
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
    assert duplicate.json()["detail"]["existing"]["paper_id"] == first.json()["paper_id"]


def test_run_activity_endpoints(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        uploaded = client.post(
            "/api/uploads",
            files={"file": ("paper.pdf", make_pdf(marker="activity"), "application/pdf")},
            data={"title": "Activity paper"},
        ).json()
        listing = client.get("/api/runs?limit=1")
        detail = client.get(f"/api/runs/{uploaded['run_id']}")
        missing = client.get("/api/runs/r-missing")

    assert listing.status_code == 200
    assert listing.json()[0]["run_id"] == uploaded["run_id"]
    assert detail.status_code == 200
    assert detail.json()["run"]["current_step"] == "I1_parse"
    assert detail.json()["steps"][0]["step_name"] == "I0_validate"
    assert detail.json()["events"] == []
    assert missing.status_code == 404
