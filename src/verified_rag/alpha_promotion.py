from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from verified_rag.config import canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id
from verified_rag.model_profiles import (
    LOCAL_MODEL_PROFILES,
    LocalModelManager,
)

ALPHA_PROMOTION_POLICY_VERSION = "evidence-first-alpha-promotion-v2"
SHA256_PATTERN = r"^[0-9a-f]{64}$"


class StrictPromotionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidenceFirstProfileObservation(StrictPromotionModel):
    profile_id: str
    model: str
    artifact_digest: str = Field(pattern=SHA256_PATTERN)
    local_only_verified: bool
    off_device_request_count: int = Field(ge=0)
    reasoning_effort: Literal["high"]
    ingestion_model_request_count: int = Field(ge=0)
    evidence_state_sha256: str = Field(pattern=SHA256_PATTERN)
    answer_sha256: str = Field(pattern=SHA256_PATTERN)
    citation_sha256: str = Field(pattern=SHA256_PATTERN)
    single_paper_wall_seconds: float = Field(ge=0, le=60)
    hard_cutoff_enforced: bool
    peak_process_memory_bytes: int = Field(ge=0)


class MultiPaperPromotionObservation(StrictPromotionModel):
    paper_count: int = Field(ge=2)
    every_statement_cited: bool
    paper_attribution_preserved: bool
    differences_not_resolved: bool
    unsupported_question_abstained: bool
    model_request_count: int = Field(ge=0, le=1)
    off_device_request_count: int = Field(ge=0)
    wall_seconds: float = Field(ge=0, le=120)
    soft_target_met: bool
    extension_used: bool
    extension_improvement_recorded: bool
    hard_cutoff_enforced: bool

    @model_validator(mode="after")
    def extension_has_evidence(self) -> MultiPaperPromotionObservation:
        if self.extension_used and not self.extension_improvement_recorded:
            raise ValueError(
                "The second query minute requires recorded retrieval improvement."
            )
        if not self.soft_target_met and not self.extension_used:
            raise ValueError(
                "A query over 60 seconds must record an allowed extension."
            )
        return self


class RecoveryPromotionObservation(StrictPromotionModel):
    interruption_resume_passed: bool
    restart_passed: bool
    duplicate_accepted_record_count: int = Field(ge=0)
    review_refresh_passed: bool
    rollback_passed: bool
    migration_upgrade_passed: bool


class PackagePromotionObservation(StrictPromotionModel):
    wheel_built: bool
    clean_install_passed: bool
    migrations_passed: bool
    first_launch_passed: bool
    model_setup_flows_passed: bool
    ingestion_passed: bool
    query_passed: bool
    restart_passed: bool
    recovery_passed: bool


class StressTrialObservation(StrictPromotionModel):
    trial_id: str
    pipeline_completed: bool
    active_paper_count: int = Field(ge=2)
    failed_run_count: int = Field(ge=0)
    retry_count: int = Field(ge=0)
    duplicate_accepted_record_count: int = Field(ge=0)
    off_device_request_count: int = Field(ge=0)
    query_wall_seconds: float = Field(ge=0, le=120)
    soft_target_met: bool
    extension_used: bool
    extension_improvement_recorded: bool
    exact_accepted_citations: bool
    requested_papers_covered: bool
    manual_relevance_audit_passed: bool
    unsupported_question_abstained: bool
    unlinked_pending_review_count: int = Field(ge=0)

    @model_validator(mode="after")
    def extension_has_measured_value(self) -> StressTrialObservation:
        if self.query_wall_seconds <= 60 and not self.soft_target_met:
            raise ValueError("A sub-60-second trial must meet the soft target.")
        if self.query_wall_seconds > 60:
            if self.soft_target_met:
                raise ValueError("A query over 60 seconds missed the soft target.")
            if not self.extension_used or not self.extension_improvement_recorded:
                raise ValueError(
                    "The second query minute requires measured retrieval "
                    "or contradiction-resolution improvement."
                )
        elif self.extension_used:
            raise ValueError("A sub-60-second query must not use an extension.")
        return self


class AlphaStressObservation(StrictPromotionModel):
    trials: list[StressTrialObservation] = Field(min_length=10, max_length=10)

    @model_validator(mode="after")
    def all_trials_pass(self) -> AlphaStressObservation:
        if len({trial.trial_id for trial in self.trials}) != 10:
            raise ValueError("Stress certification requires ten unique trials.")
        for trial in self.trials:
            if not all(
                (
                    trial.pipeline_completed,
                    trial.exact_accepted_citations,
                    trial.requested_papers_covered,
                    trial.manual_relevance_audit_passed,
                    trial.unsupported_question_abstained,
                )
            ):
                raise ValueError(f"{trial.trial_id} failed a correctness gate.")
            if any(
                (
                    trial.failed_run_count,
                    trial.retry_count,
                    trial.duplicate_accepted_record_count,
                    trial.off_device_request_count,
                    trial.unlinked_pending_review_count,
                )
            ):
                raise ValueError(f"{trial.trial_id} failed a safety gate.")
        return self


class EvidenceFirstAlphaPromotionReport(StrictPromotionModel):
    format: str = "verified-rag-evidence-first-alpha-promotion-report-v2"
    policy_version: str = ALPHA_PROMOTION_POLICY_VERSION
    profiles: list[EvidenceFirstProfileObservation] = Field(min_length=1)
    multi_paper: MultiPaperPromotionObservation
    recovery: RecoveryPromotionObservation
    package: PackagePromotionObservation
    stress: AlphaStressObservation
    full_test_suite_passed: bool
    lint_passed: bool
    diff_check_passed: bool
    alpha_human_relevance_validation_pending: bool = True
    unseen_production_validation_pending: bool = True
    notes: list[str] = Field(default_factory=list)


class AlphaPromotionCertificationService:
    """Persist only a complete, exact-artifact evidence-first alpha report."""

    def __init__(
        self,
        database: Database,
        manager: LocalModelManager,
    ) -> None:
        self.database = database
        self.manager = manager

    def certify(
        self,
        report: EvidenceFirstAlphaPromotionReport,
    ) -> dict[str, object]:
        if report.policy_version != ALPHA_PROMOTION_POLICY_VERSION:
            raise ValueError("Unsupported evidence-first alpha policy version.")
        if report.unseen_production_validation_pending is not True:
            raise ValueError(
                "Alpha certification must disclose pending unseen production "
                "validation."
            )
        if report.alpha_human_relevance_validation_pending is not True:
            raise ValueError(
                "Alpha certification must disclose pending end-user human "
                "relevance validation."
            )
        observations = {item.profile_id: item for item in report.profiles}
        if set(observations) != set(LOCAL_MODEL_PROFILES):
            raise ValueError(
                "Alpha certification requires portable, standard, and "
                "workstation observations."
            )

        inventory = self.manager.inventory(probe=True)
        installed = {
            str(item["profile_id"]): item for item in inventory["profiles"]
        }
        state_hashes: set[str] = set()
        answer_hashes: set[str] = set()
        citation_hashes: set[str] = set()
        for profile_id, observation in observations.items():
            profile = LOCAL_MODEL_PROFILES[profile_id]
            actual = installed[profile_id]
            if observation.model != profile.model:
                raise ValueError(
                    f"{profile_id} observation does not match its registry model."
                )
            if not actual["installed"]:
                raise ValueError(f"{profile_id} is not installed locally.")
            if observation.artifact_digest != actual["installed_digest"]:
                raise ValueError(
                    f"{profile_id} observation digest does not match the "
                    "installed artifact."
                )
            if not actual["compatible"]:
                raise ValueError(
                    f"{profile_id} is not compatible with measured hardware."
                )
            if (
                not observation.local_only_verified
                or observation.off_device_request_count
            ):
                raise ValueError(f"{profile_id} failed the local-only gate.")
            if observation.ingestion_model_request_count:
                raise ValueError(
                    f"{profile_id} made a model request during normal ingestion."
                )
            if not observation.hard_cutoff_enforced:
                raise ValueError(
                    f"{profile_id} did not enforce the query cutoff."
                )
            if (
                observation.peak_process_memory_bytes
                > profile.minimum_system_memory_bytes
            ):
                raise ValueError(
                    f"{profile_id} exceeded its declared process-memory boundary."
                )
            state_hashes.add(observation.evidence_state_sha256)
            answer_hashes.add(observation.answer_sha256)
            citation_hashes.add(observation.citation_sha256)
        if len(state_hashes) != 1:
            raise ValueError("Evidence state differs across hardware profiles.")
        if len(answer_hashes) != 1 or len(citation_hashes) != 1:
            raise ValueError(
                "Single-paper answer or citation identity differs across profiles."
            )

        multi = report.multi_paper
        if not all(
            (
                multi.every_statement_cited,
                multi.paper_attribution_preserved,
                multi.differences_not_resolved,
                multi.unsupported_question_abstained,
                multi.hard_cutoff_enforced,
            )
        ):
            raise ValueError("The multi-paper evidence boundary did not pass.")
        if multi.off_device_request_count:
            raise ValueError("The multi-paper run made an off-device request.")

        recovery = report.recovery
        if not all(
            (
                recovery.interruption_resume_passed,
                recovery.restart_passed,
                recovery.review_refresh_passed,
                recovery.rollback_passed,
                recovery.migration_upgrade_passed,
            )
        ):
            raise ValueError("A recovery or lifecycle gate did not pass.")
        if recovery.duplicate_accepted_record_count:
            raise ValueError("Recovery produced duplicate accepted records.")

        package = report.package
        package_values = package.model_dump().values()
        if not all(package_values):
            raise ValueError("The isolated alpha package workflow did not pass.")
        # StressTrialObservation and AlphaStressObservation validate every
        # correctness, deadline, local-only, duplicate, and review-link gate.
        if len(report.stress.trials) != 10:
            raise ValueError("Ten complete alpha stress trials are required.")
        if not all(
            (
                report.full_test_suite_passed,
                report.lint_passed,
                report.diff_check_passed,
            )
        ):
            raise ValueError("The automated regression gate did not pass.")

        payload = report.model_dump(mode="json")
        report_json = canonical_json(payload)
        report_sha256 = hashlib.sha256(report_json.encode("utf-8")).hexdigest()
        proposed_certification_id = new_id("evaluation")
        created_at = utc_now()
        with self.database.connection() as connection, connection:
            existing = connection.execute(
                """
                SELECT certification_id
                FROM evidence_first_alpha_certifications
                WHERE report_sha256 = ?
                """,
                (report_sha256,),
            ).fetchone()
            certification_id = (
                str(existing["certification_id"])
                if existing is not None
                else proposed_certification_id
            )
            connection.execute(
                """
                INSERT INTO evidence_first_alpha_certifications (
                  certification_id, policy_version, report_sha256,
                  report_json, passed, created_at
                ) VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(report_sha256) DO UPDATE SET
                  policy_version = excluded.policy_version,
                  report_json = excluded.report_json,
                  passed = 1,
                  created_at = excluded.created_at
                """,
                (
                    certification_id,
                    ALPHA_PROMOTION_POLICY_VERSION,
                    report_sha256,
                    report_json,
                    created_at,
                ),
            )
            connection.execute(
                """
                DELETE FROM evidence_first_alpha_profile_observations
                WHERE certification_id = ?
                """,
                (certification_id,),
            )
            for observation in report.profiles:
                connection.execute(
                    """
                    INSERT INTO evidence_first_alpha_profile_observations (
                      certification_id, profile_id, model, artifact_digest,
                      observation_json
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        certification_id,
                        observation.profile_id,
                        observation.model,
                        observation.artifact_digest,
                        canonical_json(observation.model_dump(mode="json")),
                    ),
                )
        return {
            "format": "verified-rag-evidence-first-alpha-certification-v1",
            "certification_id": certification_id,
            "policy_version": ALPHA_PROMOTION_POLICY_VERSION,
            "report_sha256": report_sha256,
            "passed": True,
            "created_at": created_at,
        }


def load_alpha_promotion_report(
    path: Path,
) -> EvidenceFirstAlphaPromotionReport:
    return EvidenceFirstAlphaPromotionReport.model_validate_json(
        path.read_text(encoding="utf-8")
    )
