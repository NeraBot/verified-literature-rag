from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping

REVIEW_QUALITY_POLICY = "review-aware-quality-v2"
REVIEW_EVALUATION_POLICY = "review-routing-evaluation-v4"
REVIEW_DIMENSIONS = (
    "object_detection",
    "content_fidelity",
    "coordinate_fidelity",
    "system_integrity",
)


def score_review_routing(
    outcomes: Iterable[Mapping[str, object]],
) -> dict[str, object]:
    """Score strict quality and the safety of a human-review routing policy.

    Each outcome requires ``strict_correct`` and ``routed_to_review``.
    ``reviewed_correct`` is optional and represents the final post-review
    result. Pending review items remain usable-but-unresolved, never strict
    successes.
    """
    rows = list(outcomes)
    total = len(rows)
    errors = sum(not bool(row["strict_correct"]) for row in rows)
    routed = sum(bool(row["routed_to_review"]) for row in rows)
    captured = sum(
        not bool(row["strict_correct"]) and bool(row["routed_to_review"])
        for row in rows
    )
    escaped = errors - captured
    auto_accepted = total - routed
    reviewed_count = sum(
        row.get("reviewed_correct") is not None
        for row in rows
        if bool(row["routed_to_review"])
    )
    post_review_correct = sum(
        bool(row["strict_correct"])
        or (
            bool(row["routed_to_review"])
            and row.get("reviewed_correct") is True
        )
        for row in rows
    )
    usable = sum(
        bool(row["strict_correct"]) or bool(row["routed_to_review"])
        for row in rows
    )

    def ratio(numerator: int, denominator: int) -> float | None:
        return round(numerator / denominator, 6) if denominator else None

    return {
        "policy_version": REVIEW_QUALITY_POLICY,
        "counts": {
            "objects": total,
            "strict_errors": errors,
            "routed_to_review": routed,
            "captured_errors": captured,
            "unsafe_escapes": escaped,
            "auto_accepted": auto_accepted,
            "reviewed_objects": reviewed_count,
        },
        "strict_accuracy": ratio(total - errors, total),
        "review_capture_recall": ratio(captured, errors),
        "review_precision": ratio(captured, routed),
        "unsafe_escape_rate": ratio(escaped, auto_accepted),
        "review_burden": ratio(routed, total),
        "usable_ingestion_coverage": ratio(usable, total),
        "post_review_accuracy": ratio(post_review_correct, total),
        "feasibility": {
            "target_capture_recall": 0.95,
            "minimum_rows_that_must_be_routed": (
                math.ceil(0.95 * errors) if errors else 0
            ),
            "minimum_review_burden_at_target": ratio(
                math.ceil(0.95 * errors) if errors else 0,
                total,
            ),
            "twenty_percent_burden_compatible": (
                not errors
                or math.ceil(0.95 * errors) <= math.floor(0.20 * total)
            ),
        },
    }


def build_detection_review_outcomes(
    parser_report: Mapping[str, object],
    annotations: Mapping[str, object],
    *,
    arm: str = "grobid_plus_selective_docling",
) -> dict[str, object]:
    """Map deterministic review candidates to strict, dimensioned judgements.

    Object-specific candidates require an exact canonical prediction key.
    Page-level fallback is intentionally restricted to missing-object alerts:
    it can capture an undetected gold object but cannot fan out to every
    detected object on a dense page. The returned ``rows`` and ``score`` retain
    the historical detection-only interface. ``risk_rows`` and ``risk_score``
    cover detection, exact content, coordinates, and system integrity.
    """
    report_cases = {
        str(case["case_id"]): case
        for case in parser_report.get("cases", [])
        if isinstance(case, Mapping)
    }
    rows_by_dimension: dict[str, list[dict[str, object]]] = defaultdict(list)
    candidate_tasks: list[dict[str, object]] = []
    candidate_inventory: list[dict[str, object]] = []
    for annotation_case in annotations.get("cases", []):
        if not isinstance(annotation_case, Mapping):
            continue
        case_id = str(annotation_case["case_id"])
        report_case = report_cases.get(case_id)
        if report_case is None:
            raise ValueError(f"review outcome case is absent from report: {case_id}")
        attempts = report_case.get("attempts", [])
        if not attempts:
            raise ValueError(f"review outcome case has no parser attempt: {case_id}")
        attempt = attempts[0]
        candidates = (
            attempt.get("specialist", {})
            .get("effective_selection", {})
            .get("review_candidates", [])
        )
        if not isinstance(candidates, list):
            raise TypeError(f"review candidates are invalid for case: {case_id}")
        normalized_inventory = _normalized_candidates(case_id, candidates)
        normalized_inventory.extend(
            _system_candidates(case_id, report_case, attempt)
        )
        candidate_inventory.extend(normalized_inventory)
        normalized_candidates = [
            candidate
            for candidate in normalized_inventory
            if candidate.get("queue_disposition", "active") == "active"
        ]
        candidate_tasks.extend(normalized_candidates)
        for item in annotation_case.get("gold_items", []):
            if not isinstance(item, Mapping):
                continue
            judgement = item.get("judgements", {}).get(arm)
            if not isinstance(judgement, Mapping):
                raise TypeError(
                    f"missing {arm} judgement for {item.get('item_id')}"
                )
            prediction_keys = _string_list(
                judgement.get("predicted_object_keys", [])
            )
            detected = bool(judgement.get("detected"))
            rows_by_dimension["object_detection"].append(
                _review_row(
                    case_id=case_id,
                    item_id=str(item["item_id"]),
                    kind=str(item["kind"]),
                    pages=item.get("pages", []),
                    prediction_keys=prediction_keys,
                    strict_correct=detected,
                    dimension="object_detection",
                    candidates=normalized_candidates,
                    source="gold_item",
                    blocked_by_detection=not detected,
                )
            )
            rows_by_dimension["content_fidelity"].append(
                _review_row(
                    case_id=case_id,
                    item_id=str(item["item_id"]),
                    kind=str(item["kind"]),
                    pages=(
                        judgement.get("predicted_pages", [])
                        if detected
                        else item.get("pages", [])
                    ),
                    prediction_keys=prediction_keys,
                    strict_correct=_content_is_materially_safe(
                        detected=detected,
                        required_checks=item.get("required_checks", []),
                        checks=judgement.get("checks", {}),
                        content_exact=judgement.get("content_exact"),
                    ),
                    dimension="content_fidelity",
                    candidates=normalized_candidates,
                    source="gold_item",
                    blocked_by_detection=not detected,
                    strict_exact_correct=(
                        detected and judgement.get("content_exact") is True
                    ),
                )
            )
            rows_by_dimension["coordinate_fidelity"].append(
                _review_row(
                    case_id=case_id,
                    item_id=str(item["item_id"]),
                    kind=str(item["kind"]),
                    pages=(
                        judgement.get("predicted_pages", [])
                        if detected
                        else item.get("pages", [])
                    ),
                    prediction_keys=prediction_keys,
                    strict_correct=(
                        detected
                        and judgement.get("coordinates_correct") is True
                    ),
                    dimension="coordinate_fidelity",
                    candidates=normalized_candidates,
                    source="gold_item",
                    blocked_by_detection=not detected,
                )
            )
        for item in annotation_case.get("false_positives", []):
            if not isinstance(item, Mapping) or item.get("arm") != arm:
                continue
            rows_by_dimension["object_detection"].append(
                _review_row(
                    case_id=case_id,
                    item_id=str(item["item_id"]),
                    kind=str(item["kind"]),
                    pages=item.get("predicted_pages", []),
                    prediction_keys=_string_list(
                        item.get("predicted_object_keys", [])
                    ),
                    strict_correct=False,
                    dimension="object_detection",
                    candidates=normalized_candidates,
                    source="reviewed_false_positive",
                )
            )
        rows_by_dimension["system_integrity"].extend(
            _system_rows(case_id, report_case, normalized_candidates)
        )
    detection_rows = rows_by_dimension["object_detection"]
    risk_rows = [
        row
        for dimension in REVIEW_DIMENSIONS
        for row in rows_by_dimension.get(dimension, [])
    ]
    scores_by_dimension = {
        dimension: score_review_routing(rows_by_dimension.get(dimension, []))
        for dimension in REVIEW_DIMENSIONS
    }
    promotion_rows = [
        *rows_by_dimension["object_detection"],
        *rows_by_dimension["system_integrity"],
    ]
    review_units = _build_review_units(risk_rows)
    return {
        "policy_version": REVIEW_EVALUATION_POLICY,
        "strict_target": "object_detection",
        "arm": arm,
        "routing_scope": (
            "exact_canonical_object_key_or_missing-object_page_alert"
        ),
        "candidate_filter": "all supported review dimensions",
        "rows": detection_rows,
        "score": scores_by_dimension["object_detection"],
        "risk_rows": risk_rows,
        "risk_score": score_review_routing(risk_rows),
        "review_units": review_units,
        "review_unit_score": score_review_routing(review_units),
        "promotion_scope": (
            "object-detection and parser-system integrity; content and "
            "coordinate fidelity remain strict diagnostic dimensions"
        ),
        "promotion_rows": promotion_rows,
        "promotion_score": score_review_routing(promotion_rows),
        "dimensions": {
            dimension: {
                "rows": rows_by_dimension.get(dimension, []),
                "score": scores_by_dimension[dimension],
            }
            for dimension in REVIEW_DIMENSIONS
        },
        "task_score": _score_review_tasks(candidate_tasks, risk_rows),
        "candidate_inventory": _candidate_inventory_summary(
            candidate_inventory
        ),
        "telemetry_task_score": _score_review_tasks(
            [
                candidate
                for candidate in candidate_inventory
                if candidate.get("queue_disposition") == "telemetry"
            ],
            risk_rows,
        ),
        "link_adjudication_queue": _build_link_adjudication_queue(
            candidate_tasks, risk_rows
        ),
    }


def _review_row(
    *,
    case_id: str,
    item_id: str,
    kind: str,
    pages: object,
    prediction_keys: list[str],
    strict_correct: bool,
    dimension: str,
    candidates: list[dict[str, object]],
    source: str,
    blocked_by_detection: bool = False,
    strict_exact_correct: bool | None = None,
) -> dict[str, object]:
    source_pages = _page_list(pages)
    matched: list[dict[str, object]] = []
    for candidate in candidates:
        if candidate["review_dimension"] != dimension and not (
            source == "reviewed_false_positive"
            and dimension == "object_detection"
        ):
            continue
        if not _compatible_review_kind(kind, str(candidate.get("object_kind"))):
            continue
        match_basis = _candidate_match_basis(
            candidate,
            source_pages=source_pages,
            prediction_keys=prediction_keys,
            strict_correct=strict_correct,
            source=source,
            blocked_by_detection=blocked_by_detection,
        )
        if match_basis is None:
            continue
        matched.append(
            {
                "candidate_id": candidate["candidate_id"],
                "object_key": candidate.get("object_key"),
                "reason_code": candidate.get("reason_code"),
                "severity": candidate.get("severity"),
                "pages": candidate["pages"],
                "review_batch_key": candidate.get("review_batch_key"),
                "match_basis": match_basis,
            }
        )
    return {
        "case_id": case_id,
        "item_id": item_id,
        "kind": kind,
        "pages": source_pages,
        "predicted_object_keys": prediction_keys,
        "source": source,
        "review_dimension": dimension,
        "blocked_by_detection": blocked_by_detection,
        "strict_correct": strict_correct,
        "strict_exact_correct": strict_exact_correct,
        "routed_to_review": bool(matched),
        "reviewed_correct": None,
        "matched_review_candidates": matched,
    }


def _content_is_materially_safe(
    *,
    detected: bool,
    required_checks: object,
    checks: object,
    content_exact: object,
) -> bool:
    if not detected:
        return False
    required = _string_list(required_checks)
    if required and isinstance(checks, Mapping):
        return all(checks.get(name) is True for name in required)
    return content_exact is True


def _candidate_match_basis(
    candidate: Mapping[str, object],
    *,
    source_pages: list[int],
    prediction_keys: list[str],
    strict_correct: bool,
    source: str,
    blocked_by_detection: bool,
) -> str | None:
    object_key = str(candidate.get("object_key") or "")
    if object_key and object_key in prediction_keys:
        return "canonical_object_key"
    if not object_key.startswith("page:"):
        return None
    if candidate.get("review_dimension") != "object_detection":
        return None
    if strict_correct or source != "gold_item" or not blocked_by_detection:
        return None
    candidate_pages = set(_page_list(candidate.get("pages", [])))
    if set(source_pages).intersection(candidate_pages):
        return "missing_object_page_alert"
    return None


def _normalized_candidates(
    case_id: str, candidates: object
) -> list[dict[str, object]]:
    if not isinstance(candidates, list):
        return []
    normalized: list[dict[str, object]] = []
    for ordinal, candidate in enumerate(candidates):
        if not isinstance(candidate, Mapping):
            continue
        dimension = str(
            candidate.get("review_dimension") or "object_detection"
        )
        if dimension not in REVIEW_DIMENSIONS:
            continue
        object_key = str(candidate.get("object_key") or "")
        reason_code = str(candidate.get("reason_code") or "review_required")
        normalized.append(
            {
                **dict(candidate),
                "case_id": case_id,
                "candidate_id": (
                    f"{case_id}:{dimension}:{candidate.get('object_kind')}:"
                    f"{object_key}:{reason_code}:{ordinal}"
                ),
                "object_key": object_key,
                "reason_code": reason_code,
                "review_dimension": dimension,
                "pages": _page_list(candidate.get("pages", [])),
                "queue_disposition": str(
                    candidate.get("queue_disposition") or "active"
                ),
                "review_batch_key": _case_review_batch_key(
                    case_id,
                    candidate.get("review_batch_key"),
                    _page_list(candidate.get("pages", [])),
                ),
            }
        )
    return normalized


def _default_review_batch_key(
    case_id: str, pages: list[int]
) -> str:
    page_text = "-".join(str(page) for page in pages) or "document"
    return f"{case_id}:review-region-batch-v1:pages-{page_text}"


def _case_review_batch_key(
    case_id: str, value: object, pages: list[int]
) -> str:
    if not value:
        return _default_review_batch_key(case_id, pages)
    batch_key = str(value)
    if batch_key.startswith(f"{case_id}:"):
        return batch_key
    return f"{case_id}:{batch_key}"


def _system_candidates(
    case_id: str,
    report_case: Mapping[str, object],
    attempt: Mapping[str, object],
) -> list[dict[str, object]]:
    status = str(attempt.get("status") or report_case.get("status") or "")
    specialist = attempt.get("specialist", {})
    specialist_status = (
        str(specialist.get("status") or "")
        if isinstance(specialist, Mapping)
        else ""
    )
    if (
        status not in {"failed", "completed_degraded"}
        and specialist_status not in {"failed", "degraded_to_grobid"}
    ):
        return []
    severity = "critical" if status == "failed" else "high"
    reason = (
        "parser_attempt_failed"
        if status == "failed"
        else "specialist_degraded_to_grobid"
    )
    return [
        {
            "case_id": case_id,
            "candidate_id": f"{case_id}:system_integrity:document:{reason}:0",
            "object_kind": "document",
            "review_dimension": "system_integrity",
            "object_key": "document:specialist-extraction",
            "pages": [],
            "reason_code": reason,
            "severity": severity,
            "queue_disposition": "active",
            "review_batch_key": (
                f"{case_id}:review-region-batch-v1:document"
            ),
            "evidence": {
                "attempt_status": status,
                "specialist_status": specialist_status,
            },
        }
    ]


def _system_rows(
    case_id: str,
    report_case: Mapping[str, object],
    candidates: list[dict[str, object]],
) -> list[dict[str, object]]:
    attempts = report_case.get("attempts", [])
    if not isinstance(attempts, list) or not attempts:
        return []
    attempt = attempts[0]
    if not isinstance(attempt, Mapping):
        return []
    status = str(attempt.get("status") or report_case.get("status") or "")
    specialist = attempt.get("specialist", {})
    specialist_status = (
        str(specialist.get("status") or "")
        if isinstance(specialist, Mapping)
        else ""
    )
    strict_correct = (
        status not in {"failed", "completed_degraded"}
        and specialist_status not in {"failed", "degraded_to_grobid"}
    )
    system_candidates = [
        candidate
        for candidate in candidates
        if candidate["review_dimension"] == "system_integrity"
    ]
    return [
        {
            "case_id": case_id,
            "item_id": "document:specialist-extraction",
            "kind": "document",
            "pages": [],
            "predicted_object_keys": ["document:specialist-extraction"],
            "source": "parser_attempt",
            "review_dimension": "system_integrity",
            "blocked_by_detection": False,
            "strict_correct": strict_correct,
            "routed_to_review": bool(system_candidates),
            "reviewed_correct": None,
            "matched_review_candidates": [
                {
                    "candidate_id": candidate["candidate_id"],
                    "object_key": candidate["object_key"],
                    "reason_code": candidate["reason_code"],
                    "severity": candidate.get("severity"),
                    "pages": candidate["pages"],
                    "review_batch_key": candidate.get(
                        "review_batch_key"
                    ),
                    "match_basis": "canonical_object_key",
                }
                for candidate in system_candidates
            ],
        }
    ]


def _score_review_tasks(
    candidates: list[dict[str, object]],
    rows: list[dict[str, object]],
) -> dict[str, object]:
    rows_by_candidate: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        for matched in row.get("matched_review_candidates", []):
            if isinstance(matched, Mapping):
                rows_by_candidate[str(matched["candidate_id"])].append(row)
    captured = 0
    false_alarm = 0
    unmatched = 0
    by_severity: dict[str, int] = defaultdict(int)
    page_batches: dict[str, list[dict[str, object]]] = defaultdict(list)
    for candidate in candidates:
        page_batches[str(candidate["review_batch_key"])].append(candidate)
        by_severity[str(candidate.get("severity") or "unspecified")] += 1
        matched_rows = rows_by_candidate.get(str(candidate["candidate_id"]), [])
        if any(not bool(row["strict_correct"]) for row in matched_rows):
            captured += 1
        elif matched_rows:
            false_alarm += 1
        elif str(candidate.get("object_key") or "").startswith("page:"):
            # A page-level missing-object search has no canonical object to
            # adjudicate. If it matches no strict miss, it is a completed
            # false alarm rather than an unresolved object-link task.
            false_alarm += 1
        else:
            unmatched += 1
    total = len(candidates)
    captured_batches = 0
    false_alarm_batches = 0
    unmatched_batches = 0
    for batch_candidates in page_batches.values():
        batch_rows = [
            row
            for candidate in batch_candidates
            for row in rows_by_candidate.get(
                str(candidate["candidate_id"]), []
            )
        ]
        if any(not bool(row["strict_correct"]) for row in batch_rows):
            captured_batches += 1
        elif batch_rows or any(
            str(candidate.get("object_key") or "").startswith("page:")
            for candidate in batch_candidates
        ):
            false_alarm_batches += 1
        else:
            unmatched_batches += 1
    batch_total = len(page_batches)
    return {
        "policy_version": "review-task-quality-v2",
        "review_batch_policy": "review-region-batch-v1",
        "counts": {
            "review_tasks": total,
            "captured_error_tasks": captured,
            "false_alarm_tasks": false_alarm,
            "unmatched_tasks": unmatched,
            "page_batches": batch_total,
            "captured_error_batches": captured_batches,
            "false_alarm_batches": false_alarm_batches,
            "unmatched_batches": unmatched_batches,
            "by_severity": dict(sorted(by_severity.items())),
        },
        "review_batches": [
            {
                "review_batch_key": review_batch_key,
                "case_ids": sorted(
                    {
                        str(candidate["case_id"])
                        for candidate in batch_candidates
                    }
                ),
                "pages": sorted(
                    {
                        page
                        for candidate in batch_candidates
                        for page in _page_list(
                            candidate.get("pages", [])
                        )
                    }
                ),
                "candidate_ids": [
                    str(candidate["candidate_id"])
                    for candidate in batch_candidates
                ],
                "candidate_count": len(batch_candidates),
            }
            for review_batch_key, batch_candidates in sorted(
                page_batches.items()
            )
        ],
        "task_review_precision": (
            round(captured / total, 6) if total else None
        ),
        "tasks_per_100_risk_rows": (
            round(100 * total / len(rows), 6) if rows else None
        ),
        "candidates_per_page_batch": (
            round(total / batch_total, 6) if batch_total else None
        ),
        "page_batch_review_precision": (
            round(captured_batches / batch_total, 6)
            if batch_total
            else None
        ),
    }


def _build_review_units(
    rows: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Deduplicate check-level diagnostics into one auditable object unit."""
    grouped: dict[
        tuple[str, str, str], list[dict[str, object]]
    ] = defaultdict(list)
    for row in rows:
        grouped[
            (
                str(row["case_id"]),
                str(row["item_id"]),
                str(row["source"]),
            )
        ].append(row)
    units: list[dict[str, object]] = []
    for (case_id, item_id, source), object_rows in sorted(grouped.items()):
        matched_by_id: dict[str, dict[str, object]] = {}
        for row in object_rows:
            for matched in row.get("matched_review_candidates", []):
                if isinstance(matched, Mapping):
                    matched_by_id[str(matched["candidate_id"])] = dict(matched)
        units.append(
            {
                "case_id": case_id,
                "item_id": item_id,
                "kind": object_rows[0]["kind"],
                "source": source,
                "pages": sorted(
                    {
                        page
                        for row in object_rows
                        for page in _page_list(row.get("pages", []))
                    }
                ),
                "strict_correct": all(
                    bool(row["strict_correct"]) for row in object_rows
                ),
                "routed_to_review": bool(matched_by_id),
                "reviewed_correct": None,
                "failed_dimensions": sorted(
                    {
                        str(row["review_dimension"])
                        for row in object_rows
                        if not bool(row["strict_correct"])
                    }
                ),
                "matched_review_candidates": list(matched_by_id.values()),
            }
        )
    return units


def _candidate_inventory_summary(
    candidates: list[dict[str, object]],
) -> dict[str, object]:
    by_disposition: dict[str, int] = defaultdict(int)
    by_reason: dict[str, dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    for candidate in candidates:
        disposition = str(
            candidate.get("queue_disposition") or "active"
        )
        reason = str(candidate.get("reason_code") or "review_required")
        by_disposition[disposition] += 1
        by_reason[reason][disposition] += 1
    return {
        "policy_version": "review-candidate-inventory-v1",
        "counts": {
            "total": len(candidates),
            "by_disposition": dict(sorted(by_disposition.items())),
            "by_reason": {
                reason: dict(sorted(dispositions.items()))
                for reason, dispositions in sorted(by_reason.items())
            },
        },
    }


def _build_link_adjudication_queue(
    candidates: list[dict[str, object]],
    rows: list[dict[str, object]],
) -> list[dict[str, object]]:
    matched_candidate_ids = {
        str(matched["candidate_id"])
        for row in rows
        for matched in row.get("matched_review_candidates", [])
        if isinstance(matched, Mapping)
    }
    queue: list[dict[str, object]] = []
    for candidate in candidates:
        candidate_id = str(candidate["candidate_id"])
        if (
            candidate_id in matched_candidate_ids
            or str(candidate.get("object_key") or "").startswith("page:")
            or candidate.get("review_dimension") == "system_integrity"
        ):
            continue
        candidate_pages = set(_page_list(candidate.get("pages", [])))
        possible = []
        for row in rows:
            if row["case_id"] != candidate["case_id"]:
                continue
            if row["review_dimension"] != candidate["review_dimension"]:
                continue
            if not _compatible_review_kind(
                str(row["kind"]), str(candidate.get("object_kind"))
            ):
                continue
            if not candidate_pages.intersection(_page_list(row["pages"])):
                continue
            possible.append(
                {
                    "item_id": row["item_id"],
                    "source": row["source"],
                    "pages": row["pages"],
                    "strict_correct": row["strict_correct"],
                    "strict_exact_correct": row.get(
                        "strict_exact_correct"
                    ),
                }
            )
        queue.append(
            {
                "candidate_id": candidate_id,
                "case_id": candidate["case_id"],
                "review_dimension": candidate["review_dimension"],
                "object_kind": candidate.get("object_kind"),
                "object_key": candidate.get("object_key"),
                "reason_code": candidate.get("reason_code"),
                "severity": candidate.get("severity"),
                "pages": candidate["pages"],
                "possible_annotation_items": possible,
                "adjudication_required": True,
            }
        )
    return queue


def _page_list(value: object) -> list[int]:
    if not isinstance(value, Iterable) or isinstance(
        value, (str, bytes, bytearray)
    ):
        return []
    return sorted({int(page) for page in value if isinstance(page, int)})


def _string_list(value: object) -> list[str]:
    if not isinstance(value, Iterable) or isinstance(
        value, (str, bytes, bytearray)
    ):
        return []
    return sorted({str(item) for item in value if str(item)})


def _compatible_review_kind(gold_kind: str, candidate_kind: str) -> bool:
    if gold_kind == "document" and candidate_kind == "document":
        return True
    if gold_kind == candidate_kind:
        return True
    return {gold_kind, candidate_kind}.issubset({"figure", "chart"})
