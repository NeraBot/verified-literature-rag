from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence

from verified_rag.config import canonical_json
from verified_rag.operational_quality import score_review_routing


CANONICAL_ARM = "grobid_plus_selective_docling"
HARDWARE_PARITY_POLICY = "hardware-canonical-parity-v2"
HARDWARE_PARITY_BBOX_DECIMALS = 5


def compare_hardware_canonical_parity(
    left_report: Mapping[str, object],
    right_report: Mapping[str, object],
) -> dict[str, object]:
    left = _selection_hashes(left_report)
    right = _selection_hashes(right_report)
    keys = sorted(set(left) | set(right))
    mismatches = [
        {
            "case": key,
            "left_sha256": left.get(key),
            "right_sha256": right.get(key),
        }
        for key in keys
        if left.get(key) != right.get(key)
    ]
    return {
        "policy_version": HARDWARE_PARITY_POLICY,
        "normalization": {
            "bbox_containment_decimal_places": (
                HARDWARE_PARITY_BBOX_DECIMALS
            ),
            "raw_artifact_coordinates_preserved": True,
            "selection_membership_and_payload_decisions_unchanged": True,
        },
        "compared_attempts": len(keys),
        "matching_attempts": len(keys) - len(mismatches),
        "mismatches": mismatches,
        "passed": bool(keys) and not mismatches,
    }


def build_milestone_report(
    strict_score: Mapping[str, object],
    *,
    review_outcomes: (
        Sequence[Mapping[str, object]] | Mapping[str, object]
    ) = (),
    reliability: Mapping[str, object] | None = None,
    cpu_report: Mapping[str, object] | None = None,
    accelerated_report: Mapping[str, object] | None = None,
    minimum_detection: float = 0.90,
    minimum_review_capture: float = 0.95,
    maximum_unsafe_escape: float = 0.01,
    minimum_usable_coverage: float = 0.95,
    maximum_review_burden: float = 0.20,
) -> dict[str, object]:
    aggregate = strict_score["aggregate"]
    strict = aggregate.get("overall_micro", {}).get(CANONICAL_ARM)
    if strict is None:
        strict = aggregate["micro"][CANONICAL_ARM]["overall"]
    if isinstance(review_outcomes, Mapping):
        review_rows = review_outcomes.get(
            "promotion_rows", review_outcomes.get("rows", [])
        )
        supplied_score = review_outcomes.get(
            "promotion_score", review_outcomes.get("score")
        )
    else:
        review_rows = review_outcomes
        supplied_score = None
    operational = (
        dict(supplied_score)
        if isinstance(supplied_score, Mapping)
        else score_review_routing(review_rows)
        if review_rows
        else None
    )
    parity = (
        compare_hardware_canonical_parity(cpu_report, accelerated_report)
        if cpu_report is not None and accelerated_report is not None
        else None
    )
    reliability_checks = dict(reliability or {})
    required_reliability = (
        "pause_resume",
        "crash_recovery",
        "checkpoint_integrity",
    )
    reliability_passed = {
        name: _reliability_check_passed(reliability_checks.get(name))
        for name in required_reliability
    }
    gates = {
        "strict_precision": {
            "value": strict["precision"],
            "threshold": minimum_detection,
            "passed": float(strict["precision"]) >= minimum_detection,
        },
        "strict_recall": {
            "value": strict["recall"],
            "threshold": minimum_detection,
            "passed": float(strict["recall"]) >= minimum_detection,
        },
        "strict_f1": {
            "value": strict["f1"],
            "threshold": minimum_detection,
            "passed": float(strict["f1"]) >= minimum_detection,
        },
        "review_capture": _optional_gate(
            operational,
            "review_capture_recall",
            minimum_review_capture,
            comparison="minimum",
        ),
        "unsafe_escape": _optional_gate(
            operational,
            "unsafe_escape_rate",
            maximum_unsafe_escape,
            comparison="maximum",
        ),
        "usable_ingestion": _optional_gate(
            operational,
            "usable_ingestion_coverage",
            minimum_usable_coverage,
            comparison="minimum",
        ),
        "review_burden": _optional_gate(
            operational,
            "review_burden",
            maximum_review_burden,
            comparison="maximum",
        ),
        "reliability": {
            "value": reliability_checks,
            "required": list(required_reliability),
            "check_results": reliability_passed,
            "passed": all(reliability_passed.values()),
            "evaluated": reliability is not None,
        },
        "hardware_canonical_parity": {
            "value": parity,
            "passed": bool(parity and parity["passed"]),
            "evaluated": parity is not None,
        },
    }
    passed = all(
        bool(gate["passed"]) and gate.get("evaluated", True)
        for gate in gates.values()
    )
    return {
        "protocol": "parser_milestone_benchmark_v1",
        "strict_quality": strict,
        "operational_quality": operational,
        "reliability": reliability_checks or None,
        "hardware_parity": parity,
        "compute": {
            "cpu": _compute_summary(cpu_report),
            "accelerated": _compute_summary(accelerated_report),
        },
        "promotion": {
            "passed": passed,
            "gates": gates,
            "note": (
                "Strict accuracy is unchanged by review routing. Operational "
                "promotion covers object detection and parser-system integrity. "
                "Content and coordinate fidelity remain separately reported "
                "strict diagnostics and never become correct merely because "
                "an item entered review."
            ),
        },
    }


def _selection_hashes(
    report: Mapping[str, object],
) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for case in report.get("cases", []):
        source_sha256 = case["source"]["sha256"]
        for attempt in case.get("attempts", []):
            repetition = int(attempt["repetition"])
            specialist = attempt.get("specialist", {})
            selection = specialist.get("effective_selection")
            if not selection:
                continue
            key = f"{source_sha256}:repeat-{repetition}"
            hashes[key] = hashlib.sha256(
                canonical_json(
                    _hardware_canonical_selection(selection)
                ).encode("utf-8")
            ).hexdigest()
    return hashes


def _hardware_canonical_selection(value: object) -> object:
    """Normalize diagnostic float noise without changing parser decisions.

    CPU and CUDA can differ by a few millionths when calculating the derived
    table-box containment diagnostic. Raw artifacts retain those measurements.
    The parity signature rounds only that named diagnostic and excludes the
    independently versioned review-candidate and identity-manifest diagnostics.
    Selected ordinals, payload choices, verdicts, counts, and every other
    canonical value remain exact.
    """
    if isinstance(value, Mapping):
        return {
            str(key): (
                round(float(item), HARDWARE_PARITY_BBOX_DECIMALS)
                if key == "bbox_containment"
                and isinstance(item, (int, float))
                and not isinstance(item, bool)
                else _hardware_canonical_selection(item)
            )
            for key, item in value.items()
            if key not in {"review_candidates", "review_identity_manifest"}
        }
    if isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    ):
        return [_hardware_canonical_selection(item) for item in value]
    return value


def _compute_summary(
    report: Mapping[str, object] | None,
) -> dict[str, object] | None:
    if report is None:
        return None
    incremental = 0.0
    peak_memory = 0
    routed_pages = 0
    completed = 0
    for case in report.get("cases", []):
        for attempt in case.get("attempts", []):
            specialist = attempt.get("specialist", {})
            if specialist.get("status") != "completed":
                continue
            completed += 1
            incremental += float(
                specialist.get("incremental_duration_seconds", 0)
            )
            routed_pages += len(specialist.get("routed_pages", []))
            isolated = specialist.get("compute", {}).get(
                "isolated_process", {}
            )
            peak_memory = max(
                peak_memory,
                int(
                    isolated.get("peak_job_memory_bytes")
                    or isolated.get("peak_process_memory_bytes")
                    or 0
                ),
            )
    return {
        "completed_attempts": completed,
        "incremental_wall_seconds": round(incremental, 6),
        "peak_memory_bytes": peak_memory,
        "routed_pages": routed_pages,
    }


def _optional_gate(
    operational: Mapping[str, object] | None,
    key: str,
    threshold: float,
    *,
    comparison: str,
) -> dict[str, object]:
    value = operational.get(key) if operational is not None else None
    passed = (
        value is not None
        and (
            float(value) >= threshold
            if comparison == "minimum"
            else float(value) <= threshold
        )
    )
    return {
        "value": value,
        "threshold": threshold,
        "comparison": comparison,
        "passed": passed,
        "evaluated": operational is not None,
    }


def _reliability_check_passed(value: object) -> bool:
    if value is True:
        return True
    if not isinstance(value, Mapping):
        return False
    evidence = value.get("evidence")
    return (
        value.get("passed") is True
        and isinstance(evidence, Sequence)
        and not isinstance(evidence, (str, bytes, bytearray))
        and bool(evidence)
    )
