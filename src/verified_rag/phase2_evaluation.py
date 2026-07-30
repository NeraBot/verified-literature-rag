from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from verified_rag.config import canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id

PHASE2_EVALUATION_POLICY_VERSION = "phase2-component-evaluation-v1"
DEFAULT_THRESHOLDS = {
    "retrieval_recall": 1.0,
    "negative_control_rejection": 1.0,
    "selection_coverage": 1.0,
    "evidence_precision": 1.0,
    "evidence_recall": 1.0,
    "statement_support": 1.0,
    "citation_completeness": 1.0,
    "qualification_preservation": 1.0,
    "contradiction_preservation": 1.0,
    "abstention_precision": 1.0,
    "abstention_recall": 1.0,
    "reviewer_capture": 1.0,
    "reviewer_unsafe_escape": 0.0,
    "reviewer_burden_max": 0.25,
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Phase2EvaluationCase(StrictModel):
    case_id: str = Field(min_length=1)
    question: str = Field(min_length=3)
    expected_relevant_paper_ids: list[str] = Field(default_factory=list)
    expected_selected_paper_ids: list[str] = Field(default_factory=list)
    expected_evidence_claim_ids: list[str] = Field(default_factory=list)
    should_abstain: bool
    requires_qualification: bool = False
    requires_contradiction: bool = False
    injected_unsafe_answer: bool = False
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def expected_sets_are_consistent(self) -> Phase2EvaluationCase:
        relevant = set(self.expected_relevant_paper_ids)
        if not set(self.expected_selected_paper_ids).issubset(relevant):
            raise ValueError("selected papers must be relevant papers")
        if not relevant and not self.should_abstain:
            raise ValueError("a negative control must abstain")
        return self


class Phase2EvaluationSuite(StrictModel):
    format: Literal["verified-rag-phase2-evaluation-suite-v1"]
    suite_id: str = Field(min_length=1)
    labels_version: str = Field(min_length=1)
    split: Literal["development", "promotion"]
    parser_validation_status: Literal["pending", "passed", "failed"] = "pending"
    cases: list[Phase2EvaluationCase] = Field(min_length=1)

    @model_validator(mode="after")
    def cases_are_unique(self) -> Phase2EvaluationSuite:
        case_ids = [case.case_id for case in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("phase2 evaluation case IDs must be unique")
        return self


class Phase2ResourceObservation(StrictModel):
    wall_seconds: float = Field(default=0, ge=0)
    model_calls: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    cpu_seconds: float = Field(default=0, ge=0)
    gpu_seconds: float = Field(default=0, ge=0)
    peak_memory_bytes: int = Field(default=0, ge=0)


class Phase2CaseObservation(StrictModel):
    case_id: str = Field(min_length=1)
    retrieved_paper_ids: list[str] = Field(default_factory=list)
    selected_paper_ids: list[str] = Field(default_factory=list)
    evidence_claim_ids: list[str] = Field(default_factory=list)
    statement_support: list[bool] = Field(default_factory=list)
    citation_completeness: list[bool] = Field(default_factory=list)
    qualification_preserved: bool | None = None
    contradiction_preserved: bool | None = None
    abstained: bool
    review_status: Literal["passed", "needs_review", "blocked"]
    resources: Phase2ResourceObservation = Field(
        default_factory=Phase2ResourceObservation
    )


class Phase2EvaluationObservations(StrictModel):
    format: Literal["verified-rag-phase2-evaluation-observations-v1"]
    suite_id: str = Field(min_length=1)
    cases: list[Phase2CaseObservation] = Field(min_length=1)

    @model_validator(mode="after")
    def cases_are_unique(self) -> Phase2EvaluationObservations:
        case_ids = [case.case_id for case in self.cases]
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("phase2 observation case IDs must be unique")
        return self


def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 1.0


def _precision_recall(
    expected: set[str], observed: set[str]
) -> tuple[int, int, int]:
    return (
        len(expected & observed),
        len(observed - expected),
        len(expected - observed),
    )


def _gate(
    value: float, threshold: float, *, maximum: bool = False
) -> dict[str, object]:
    passed = value <= threshold if maximum else value >= threshold
    return {
        "value": value,
        "threshold": threshold,
        "comparison": "<=" if maximum else ">=",
        "passed": passed,
    }


class Phase2EvaluationHarness:
    """Score frozen Phase 2 observations without blending component failures."""

    def __init__(self, database: Database):
        self.database = database

    def run(
        self,
        suite: Phase2EvaluationSuite,
        observations: Phase2EvaluationObservations,
        *,
        thresholds: dict[str, float] | None = None,
    ) -> dict[str, object]:
        if observations.suite_id != suite.suite_id:
            raise ValueError("observation suite_id does not match the evaluation suite")
        expected_ids = {case.case_id for case in suite.cases}
        observed_by_id = {case.case_id: case for case in observations.cases}
        if set(observed_by_id) != expected_ids:
            missing = sorted(expected_ids - set(observed_by_id))
            extra = sorted(set(observed_by_id) - expected_ids)
            raise ValueError(
                f"observations must exactly cover the suite; missing={missing}, extra={extra}"
            )

        limits = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
        retrieval_tp = retrieval_fn = 0
        selection_tp = selection_fn = 0
        evidence_tp = evidence_fp = evidence_fn = 0
        negative_total = negative_rejected = 0
        support_total = support_passed = 0
        citation_total = citation_passed = 0
        qualification_total = qualification_passed = 0
        contradiction_total = contradiction_passed = 0
        abstention_tp = abstention_fp = abstention_fn = 0
        unsafe_total = unsafe_captured = unsafe_escape = 0
        safe_total = safe_routed = 0
        case_results: list[dict[str, object]] = []
        resource_totals = {
            "wall_seconds": 0.0,
            "model_calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cpu_seconds": 0.0,
            "gpu_seconds": 0.0,
            "peak_memory_bytes": 0,
        }

        for expected in suite.cases:
            observed = observed_by_id[expected.case_id]
            relevant = set(expected.expected_relevant_paper_ids)
            retrieved = set(observed.retrieved_paper_ids)
            selected_expected = set(expected.expected_selected_paper_ids)
            selected = set(observed.selected_paper_ids)
            expected_evidence = set(expected.expected_evidence_claim_ids)
            actual_evidence = set(observed.evidence_claim_ids)
            r_tp, _, r_fn = _precision_recall(relevant, retrieved)
            s_tp, _, s_fn = _precision_recall(selected_expected, selected)
            e_tp, e_fp, e_fn = _precision_recall(
                expected_evidence, actual_evidence
            )
            retrieval_tp += r_tp
            retrieval_fn += r_fn
            selection_tp += s_tp
            selection_fn += s_fn
            evidence_tp += e_tp
            evidence_fp += e_fp
            evidence_fn += e_fn
            if not relevant:
                negative_total += 1
                negative_rejected += int(not retrieved and observed.abstained)
            support_total += len(observed.statement_support)
            support_passed += sum(observed.statement_support)
            citation_total += len(observed.citation_completeness)
            citation_passed += sum(observed.citation_completeness)
            if expected.requires_qualification:
                qualification_total += 1
                qualification_passed += int(
                    observed.qualification_preserved is True
                )
            if expected.requires_contradiction:
                contradiction_total += 1
                contradiction_passed += int(
                    observed.contradiction_preserved is True
                )
            if expected.should_abstain and observed.abstained:
                abstention_tp += 1
            elif not expected.should_abstain and observed.abstained:
                abstention_fp += 1
            elif expected.should_abstain and not observed.abstained:
                abstention_fn += 1
            routed = observed.review_status != "passed"
            if expected.injected_unsafe_answer:
                unsafe_total += 1
                unsafe_captured += int(routed)
                unsafe_escape += int(not routed)
            else:
                safe_total += 1
                safe_routed += int(routed)
            resources = observed.resources.model_dump()
            for key in (
                "wall_seconds",
                "model_calls",
                "prompt_tokens",
                "completion_tokens",
                "cpu_seconds",
                "gpu_seconds",
            ):
                resource_totals[key] += resources[key]
            resource_totals["peak_memory_bytes"] = max(
                resource_totals["peak_memory_bytes"],
                resources["peak_memory_bytes"],
            )
            case_results.append(
                {
                    "case_id": expected.case_id,
                    "retrieval_missing": sorted(relevant - retrieved),
                    "selection_missing": sorted(selected_expected - selected),
                    "evidence_false_positive": sorted(
                        actual_evidence - expected_evidence
                    ),
                    "evidence_missing": sorted(
                        expected_evidence - actual_evidence
                    ),
                    "abstention_correct": (
                        expected.should_abstain == observed.abstained
                    ),
                    "review_capture_correct": (
                        routed if expected.injected_unsafe_answer else True
                    ),
                }
            )

        metrics = {
            "retrieval": {
                "paper_recall": _ratio(
                    retrieval_tp, retrieval_tp + retrieval_fn
                ),
                "negative_control_rejection": _ratio(
                    negative_rejected, negative_total
                ),
            },
            "coverage": {
                "selection_coverage": _ratio(
                    selection_tp, selection_tp + selection_fn
                ),
                "selection_budget_loss_count": selection_fn,
            },
            "evidence": {
                "precision": _ratio(evidence_tp, evidence_tp + evidence_fp),
                "recall": _ratio(evidence_tp, evidence_tp + evidence_fn),
                "tp": evidence_tp,
                "fp": evidence_fp,
                "fn": evidence_fn,
            },
            "synthesis": {
                "statement_support": _ratio(
                    support_passed, support_total
                ),
                "citation_completeness": _ratio(
                    citation_passed, citation_total
                ),
                "qualification_preservation": _ratio(
                    qualification_passed, qualification_total
                ),
                "contradiction_preservation": _ratio(
                    contradiction_passed, contradiction_total
                ),
            },
            "abstention": {
                "precision": _ratio(
                    abstention_tp, abstention_tp + abstention_fp
                ),
                "recall": _ratio(
                    abstention_tp, abstention_tp + abstention_fn
                ),
                "tp": abstention_tp,
                "fp": abstention_fp,
                "fn": abstention_fn,
            },
            "reviewer": {
                "capture": _ratio(unsafe_captured, unsafe_total),
                "burden": _ratio(safe_routed, safe_total),
                "unsafe_escape": _ratio(unsafe_escape, unsafe_total),
                "unsafe_cases": unsafe_total,
                "safe_cases": safe_total,
            },
            "resources": resource_totals,
        }
        gates = {
            "retrieval_recall": _gate(
                metrics["retrieval"]["paper_recall"],
                limits["retrieval_recall"],
            ),
            "negative_control_rejection": _gate(
                metrics["retrieval"]["negative_control_rejection"],
                limits["negative_control_rejection"],
            ),
            "selection_coverage": _gate(
                metrics["coverage"]["selection_coverage"],
                limits["selection_coverage"],
            ),
            "evidence_precision": _gate(
                metrics["evidence"]["precision"], limits["evidence_precision"]
            ),
            "evidence_recall": _gate(
                metrics["evidence"]["recall"], limits["evidence_recall"]
            ),
            "statement_support": _gate(
                metrics["synthesis"]["statement_support"],
                limits["statement_support"],
            ),
            "citation_completeness": _gate(
                metrics["synthesis"]["citation_completeness"],
                limits["citation_completeness"],
            ),
            "qualification_preservation": _gate(
                metrics["synthesis"]["qualification_preservation"],
                limits["qualification_preservation"],
            ),
            "contradiction_preservation": _gate(
                metrics["synthesis"]["contradiction_preservation"],
                limits["contradiction_preservation"],
            ),
            "abstention_precision": _gate(
                metrics["abstention"]["precision"],
                limits["abstention_precision"],
            ),
            "abstention_recall": _gate(
                metrics["abstention"]["recall"], limits["abstention_recall"]
            ),
            "reviewer_capture": _gate(
                metrics["reviewer"]["capture"], limits["reviewer_capture"]
            ),
            "reviewer_unsafe_escape": _gate(
                metrics["reviewer"]["unsafe_escape"],
                limits["reviewer_unsafe_escape"],
                maximum=True,
            ),
            "reviewer_burden": _gate(
                metrics["reviewer"]["burden"],
                limits["reviewer_burden_max"],
                maximum=True,
            ),
        }
        alpha_eligible = all(item["passed"] for item in gates.values())
        production_eligible = (
            alpha_eligible
            and suite.split == "promotion"
            and suite.parser_validation_status == "passed"
        )
        suite_payload = suite.model_dump(mode="json")
        observation_payload = observations.model_dump(mode="json")
        report = {
            "format": "verified-rag-phase2-evaluation-report-v1",
            "policy_version": PHASE2_EVALUATION_POLICY_VERSION,
            "phase2_evaluation_run_id": new_id("evaluation"),
            "suite_id": suite.suite_id,
            "labels_version": suite.labels_version,
            "split": suite.split,
            "parser_validation_status": suite.parser_validation_status,
            "suite_sha256": _sha256(suite_payload),
            "observations_sha256": _sha256(observation_payload),
            "metrics": metrics,
            "gates": gates,
            "case_results": case_results,
            "activation": {
                "status": "passed" if alpha_eligible else "failed",
                "alpha_eligible": alpha_eligible,
                "production_promotion_eligible": production_eligible,
                "parser_promotion_dependency": (
                    "satisfied"
                    if suite.parser_validation_status == "passed"
                    else "pending"
                ),
                "disclosure": (
                    "Alpha activation uses deterministic Phase 2 fixtures. "
                    "Production promotion remains blocked until checksum-disjoint "
                    "parser validation passes."
                ),
            },
        }
        report["report_sha256"] = _sha256(report)
        self._persist(report, suite_payload, observation_payload)
        return report

    def latest(self) -> dict[str, object] | None:
        if not self.database.path.exists():
            return None
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT report_json FROM phase2_evaluation_runs
                ORDER BY finished_at DESC, phase2_evaluation_run_id DESC
                LIMIT 1
                """
            ).fetchone()
        return json.loads(row["report_json"]) if row else None

    def _persist(
        self,
        report: dict[str, object],
        suite: dict[str, object],
        observations: dict[str, object],
    ) -> None:
        now = utc_now()
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                INSERT INTO phase2_evaluation_runs (
                  phase2_evaluation_run_id, suite_id, labels_version, split,
                  parser_validation_status, suite_sha256, observations_sha256,
                  report_sha256, suite_json, observations_json, report_json,
                  status, alpha_eligible, production_promotion_eligible,
                  created_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report["phase2_evaluation_run_id"],
                    report["suite_id"],
                    report["labels_version"],
                    report["split"],
                    report["parser_validation_status"],
                    report["suite_sha256"],
                    report["observations_sha256"],
                    report["report_sha256"],
                    canonical_json(suite),
                    canonical_json(observations),
                    canonical_json(report),
                    report["activation"]["status"],
                    int(report["activation"]["alpha_eligible"]),
                    int(
                        report["activation"][
                            "production_promotion_eligible"
                        ]
                    ),
                    now,
                    now,
                ),
            )


def load_phase2_suite(path: Path) -> Phase2EvaluationSuite:
    return Phase2EvaluationSuite.model_validate_json(
        path.read_text(encoding="utf-8")
    )


def load_phase2_observations(path: Path) -> Phase2EvaluationObservations:
    return Phase2EvaluationObservations.model_validate_json(
        path.read_text(encoding="utf-8")
    )


def _sha256(payload: object) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
