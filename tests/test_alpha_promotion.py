from __future__ import annotations

import pytest

from verified_rag.alpha_promotion import (
    AlphaPromotionCertificationService,
    AlphaStressObservation,
    EvidenceFirstAlphaPromotionReport,
    EvidenceFirstProfileObservation,
    MultiPaperPromotionObservation,
    PackagePromotionObservation,
    RecoveryPromotionObservation,
    StressTrialObservation,
)
from verified_rag.model_profiles import LOCAL_MODEL_PROFILES


class FixtureModelManager:
    def __init__(self, digests: dict[str, str]) -> None:
        self.digests = digests

    def inventory(self, *, probe: bool) -> dict[str, object]:
        assert probe is True
        return {
            "profiles": [
                {
                    "profile_id": profile_id,
                    "installed": True,
                    "installed_digest": self.digests[profile_id],
                    "compatible": True,
                }
                for profile_id in LOCAL_MODEL_PROFILES
            ]
        }


def _report() -> tuple[EvidenceFirstAlphaPromotionReport, dict[str, str]]:
    digests = {
        profile_id: f"{index:064x}"
        for index, profile_id in enumerate(LOCAL_MODEL_PROFILES, start=1)
    }
    profiles = [
        EvidenceFirstProfileObservation(
            profile_id=profile_id,
            model=profile.model,
            artifact_digest=digests[profile_id],
            local_only_verified=True,
            off_device_request_count=0,
            reasoning_effort="high",
            ingestion_model_request_count=0,
            evidence_state_sha256="a" * 64,
            answer_sha256="b" * 64,
            citation_sha256="c" * 64,
            single_paper_wall_seconds=0.05,
            hard_cutoff_enforced=True,
            peak_process_memory_bytes=64 * 1024 * 1024,
        )
        for profile_id, profile in LOCAL_MODEL_PROFILES.items()
    ]
    return (
        EvidenceFirstAlphaPromotionReport(
            profiles=profiles,
            multi_paper=MultiPaperPromotionObservation(
                paper_count=2,
                every_statement_cited=True,
                paper_attribution_preserved=True,
                differences_not_resolved=True,
                unsupported_question_abstained=True,
                model_request_count=1,
                off_device_request_count=0,
                wall_seconds=55,
                soft_target_met=True,
                extension_used=False,
                extension_improvement_recorded=False,
                hard_cutoff_enforced=True,
            ),
            recovery=RecoveryPromotionObservation(
                interruption_resume_passed=True,
                restart_passed=True,
                duplicate_accepted_record_count=0,
                review_refresh_passed=True,
                rollback_passed=True,
                migration_upgrade_passed=True,
            ),
            package=PackagePromotionObservation(
                wheel_built=True,
                clean_install_passed=True,
                migrations_passed=True,
                first_launch_passed=True,
                model_setup_flows_passed=True,
                ingestion_passed=True,
                query_passed=True,
                restart_passed=True,
                recovery_passed=True,
            ),
            stress=AlphaStressObservation(
                trials=[
                    StressTrialObservation(
                        trial_id=f"trial-{index}",
                        pipeline_completed=True,
                        active_paper_count=2,
                        failed_run_count=0,
                        retry_count=0,
                        duplicate_accepted_record_count=0,
                        off_device_request_count=0,
                        query_wall_seconds=0.5,
                        soft_target_met=True,
                        extension_used=False,
                        extension_improvement_recorded=False,
                        exact_accepted_citations=True,
                        requested_papers_covered=True,
                        manual_relevance_audit_passed=True,
                        unsupported_question_abstained=True,
                        unlinked_pending_review_count=0,
                    )
                    for index in range(1, 11)
                ]
            ),
            full_test_suite_passed=True,
            lint_passed=True,
            diff_check_passed=True,
        ),
        digests,
    )


def test_evidence_first_alpha_certification_is_exact_and_idempotent(
    database,
) -> None:
    report, digests = _report()
    service = AlphaPromotionCertificationService(
        database,
        FixtureModelManager(digests),
    )

    first = service.certify(report)
    second = service.certify(report)

    assert first["passed"] is True
    assert second["certification_id"] == first["certification_id"]
    with database.connection() as connection:
        certifications = connection.execute(
            "SELECT count(*) FROM evidence_first_alpha_certifications"
        ).fetchone()[0]
        observations = connection.execute(
            "SELECT count(*) FROM evidence_first_alpha_profile_observations"
        ).fetchone()[0]
    assert certifications == 1
    assert observations == 3


def test_evidence_first_alpha_certification_rejects_profile_drift(
    database,
) -> None:
    report, digests = _report()
    changed = report.model_copy(deep=True)
    changed.profiles[1].answer_sha256 = "d" * 64

    with pytest.raises(ValueError, match="answer or citation identity"):
        AlphaPromotionCertificationService(
            database,
            FixtureModelManager(digests),
        ).certify(changed)


def test_stress_observation_rejects_any_failed_manual_relevance_gate() -> None:
    report, _ = _report()
    payload = report.model_dump()
    payload["stress"]["trials"][4]["manual_relevance_audit_passed"] = False

    with pytest.raises(ValueError, match="correctness gate"):
        EvidenceFirstAlphaPromotionReport.model_validate(payload)


def test_certification_requires_alpha_human_relevance_disclosure(
    database,
) -> None:
    report, digests = _report()
    changed = report.model_copy(deep=True)
    changed.alpha_human_relevance_validation_pending = False

    with pytest.raises(ValueError, match="end-user human relevance"):
        AlphaPromotionCertificationService(
            database,
            FixtureModelManager(digests),
        ).certify(changed)
