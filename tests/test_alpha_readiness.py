from __future__ import annotations

from fastapi.testclient import TestClient

from verified_rag.alpha_readiness import AlphaReadinessService
from verified_rag.api import create_app
from verified_rag.config import Settings
from verified_rag.db import Database


def test_alpha_init_reports_actionable_runtime_blockers(settings: Settings) -> None:
    database = Database(settings)
    result = AlphaReadinessService(database, settings).initialize()
    blocked = {item["code"] for item in result["blockers"]}

    assert result["status"] == "blocked"
    assert "database_integrity" not in blocked
    assert "schema_current" not in blocked
    assert {
        "active_papers",
        "active_corpus_index",
        "corpus_index_fresh",
        "phase2_evaluation",
        "accepted_evidence_objects",
        "evidence_first_alpha_certification",
        "provider_answer",
    }.issubset(blocked)
    assert "normal_ingestion_model_free" not in blocked
    assert result["active_corpus_review_summary"] == {
        "run_id": None,
        "active_only": True,
        "total": 0,
        "pending": 0,
        "needs_review_evidence_objects": 0,
        "linked_pending_tasks": 0,
        "unmaterialized_pending_risks": 0,
        "counts": {},
    }
    assert result["warnings"][0]["code"] == (
        "parser_unseen_validation_pending"
    )


def test_alpha_health_and_phase2_latest_endpoints(settings: Settings) -> None:
    configured = settings.model_copy(
        update={
            "extraction_model": "local-generation",
            "answer_model": "local-generation",
            "verification_model": "local-generation",
            "coverage_model": "local-generation",
        }
    )
    with TestClient(create_app(configured)) as client:
        readiness = client.get("/api/health/alpha")
        latest = client.get("/api/evaluations/phase2/latest")

    assert readiness.status_code == 200
    assert readiness.json()["status"] == "blocked"
    assert latest.status_code == 404
