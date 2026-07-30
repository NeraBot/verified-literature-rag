from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from verified_rag.config import canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id
from verified_rag.model_profiles import (
    LOCAL_MODEL_PROFILES,
    LocalModelManager,
)


class ProfileCertificationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: str = "verified-rag-access-equity-profile-report-v1"
    profile_id: str
    model: str
    artifact_digest: str = Field(min_length=1)
    phase2_report: dict[str, object]
    local_only_verified: bool
    off_device_request_count: int = Field(ge=0)
    interruption_resume_passed: bool
    duplicate_accepted_record_count: int = Field(ge=0)
    peak_process_memory_bytes: int = Field(ge=0)
    peak_total_system_used_bytes: int = Field(ge=0)
    wall_seconds: float = Field(ge=0)


class AccessEquityCertificationService:
    """Persist certification only when the exact installed artifact passes."""

    def __init__(
        self,
        database: Database,
        manager: LocalModelManager,
    ):
        self.database = database
        self.manager = manager

    def certify(
        self, report: ProfileCertificationReport
    ) -> dict[str, object]:
        profile = LOCAL_MODEL_PROFILES.get(report.profile_id)
        if profile is None:
            raise ValueError(f"Unknown local model profile: {report.profile_id}")
        if report.model != profile.model:
            raise ValueError("Certification model does not match the profile registry.")
        inventory = self.manager.inventory(probe=True)
        installed = next(
            item
            for item in inventory["profiles"]
            if item["profile_id"] == report.profile_id
        )
        if not installed["installed"]:
            raise ValueError("The certification model is not installed locally.")
        if installed["installed_digest"] != report.artifact_digest:
            raise ValueError(
                "Certification digest does not match the installed artifact."
            )
        phase2 = report.phase2_report
        if phase2.get("format") != "verified-rag-phase2-evaluation-report-v1":
            raise ValueError("Certification requires a P2.5 evaluation report.")
        gates = phase2.get("gates")
        if not isinstance(gates, dict) or not gates or not all(
            isinstance(gate, dict) and gate.get("passed") is True
            for gate in gates.values()
        ):
            raise ValueError("Every P2.5 component gate must pass.")
        if not report.local_only_verified or report.off_device_request_count:
            raise ValueError("The local-only gate did not pass.")
        if not report.interruption_resume_passed:
            raise ValueError("Interruption and checkpoint resume did not pass.")
        if report.duplicate_accepted_record_count:
            raise ValueError("Resume produced duplicate accepted records.")
        if (
            report.peak_total_system_used_bytes
            > profile.minimum_system_memory_bytes
        ):
            raise ValueError(
                "Measured total system memory exceeded the declared profile boundary."
            )

        certification_id = new_id("evaluation")
        payload = report.model_dump(mode="json")
        now = utc_now()
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                INSERT INTO local_model_profile_certifications (
                  certification_id, profile_id, model, artifact_digest,
                  profile_manifest_json, evaluation_report_json, passed, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(profile_id, artifact_digest) DO UPDATE SET
                  certification_id = excluded.certification_id,
                  model = excluded.model,
                  profile_manifest_json = excluded.profile_manifest_json,
                  evaluation_report_json = excluded.evaluation_report_json,
                  passed = 1,
                  created_at = excluded.created_at
                """,
                (
                    certification_id,
                    profile.profile_id,
                    profile.model,
                    report.artifact_digest,
                    canonical_json(profile.manifest()),
                    canonical_json(payload),
                    now,
                ),
            )
        return {
            "format": "verified-rag-access-equity-certification-v1",
            "certification_id": certification_id,
            "profile_id": profile.profile_id,
            "model": profile.model,
            "artifact_digest": report.artifact_digest,
            "passed": True,
            "created_at": now,
        }


def load_profile_certification_report(path: Path) -> ProfileCertificationReport:
    return ProfileCertificationReport.model_validate_json(
        path.read_text(encoding="utf-8")
    )
