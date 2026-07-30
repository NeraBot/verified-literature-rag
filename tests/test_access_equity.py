from __future__ import annotations

import httpx
import pytest

from verified_rag.access_equity import (
    AccessEquityCertificationService,
    ProfileCertificationReport,
)
from verified_rag.db import Database
from verified_rag.model_profiles import LocalModelManager


def _passing_phase2() -> dict[str, object]:
    return {
        "format": "verified-rag-phase2-evaluation-report-v1",
        "gates": {
            "citation_completeness": {"passed": True},
            "reviewer_unsafe_escape": {"passed": True},
        },
    }


def _manager(settings):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags"
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "qwen3.5:4b-q4_K_M",
                        "digest": "sha256:exact-portable",
                        "size": 3_400_000_000,
                    }
                ]
            },
        )

    return LocalModelManager(
        settings, transport=httpx.MockTransport(handler)
    )


def _report(**changes) -> ProfileCertificationReport:
    payload = {
        "profile_id": "portable-8g-system-v1",
        "model": "qwen3.5:4b-q4_K_M",
        "artifact_digest": "sha256:exact-portable",
        "phase2_report": _passing_phase2(),
        "local_only_verified": True,
        "off_device_request_count": 0,
        "interruption_resume_passed": True,
        "duplicate_accepted_record_count": 0,
        "peak_process_memory_bytes": 4_000_000_000,
        "peak_total_system_used_bytes": 7_000_000_000,
        "wall_seconds": 100.0,
    }
    payload.update(changes)
    return ProfileCertificationReport.model_validate(payload)


def test_exact_installed_artifact_can_be_certified(database: Database) -> None:
    service = AccessEquityCertificationService(
        database, _manager(database.settings)
    )
    result = service.certify(_report())

    assert result["passed"] is True
    with database.connection() as connection:
        row = connection.execute(
            "SELECT * FROM local_model_profile_certifications"
        ).fetchone()
    assert row["artifact_digest"] == "sha256:exact-portable"
    assert row["passed"] == 1


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"artifact_digest": "sha256:wrong"}, "digest"),
        ({"off_device_request_count": 1}, "local-only"),
        ({"interruption_resume_passed": False}, "resume"),
        ({"duplicate_accepted_record_count": 1}, "duplicate"),
        ({"peak_total_system_used_bytes": 9_000_000_000}, "memory"),
        (
            {
                "phase2_report": {
                    "format": "verified-rag-phase2-evaluation-report-v1",
                    "gates": {"support": {"passed": False}},
                }
            },
            "component gate",
        ),
    ],
)
def test_certification_rejects_failed_equity_gate(
    database: Database, changes, message: str
) -> None:
    service = AccessEquityCertificationService(
        database, _manager(database.settings)
    )
    with pytest.raises(ValueError, match=message):
        service.certify(_report(**changes))
