from __future__ import annotations

from collections.abc import Iterable, Mapping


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
        "policy_version": "review-aware-quality-v1",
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
    }


def build_detection_review_outcomes(
    parser_report: Mapping[str, object],
    annotations: Mapping[str, object],
    *,
    arm: str = "grobid_plus_selective_docling",
) -> dict[str, object]:
    """Map deterministic parser review candidates to detection judgements.

    A gold item or reviewed false positive is routed only when an emitted
    review candidate has a compatible object kind on an overlapping source
    page. This deliberately evaluates object-detection safety; transcription
    and coordinate diagnostics remain separate strict metrics.
    """
    report_cases = {
        str(case["case_id"]): case
        for case in parser_report.get("cases", [])
        if isinstance(case, Mapping)
    }
    rows: list[dict[str, object]] = []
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
            raise ValueError(f"review candidates are invalid for case: {case_id}")
        detection_candidates = [
            candidate
            for candidate in candidates
            if isinstance(candidate, Mapping)
            and candidate.get("review_dimension", "object_detection")
            == "object_detection"
        ]
        for item in annotation_case.get("gold_items", []):
            if not isinstance(item, Mapping):
                continue
            judgement = item.get("judgements", {}).get(arm)
            if not isinstance(judgement, Mapping):
                raise ValueError(
                    f"missing {arm} judgement for {item.get('item_id')}"
                )
            rows.append(
                _detection_review_row(
                    case_id=case_id,
                    item_id=str(item["item_id"]),
                    kind=str(item["kind"]),
                    pages=item.get("pages", []),
                    strict_correct=bool(judgement.get("detected")),
                    candidates=detection_candidates,
                    source="gold_item",
                )
            )
        for item in annotation_case.get("false_positives", []):
            if not isinstance(item, Mapping) or item.get("arm") != arm:
                continue
            rows.append(
                _detection_review_row(
                    case_id=case_id,
                    item_id=str(item["item_id"]),
                    kind=str(item["kind"]),
                    pages=item.get("predicted_pages", []),
                    strict_correct=False,
                    candidates=detection_candidates,
                    source="reviewed_false_positive",
                )
            )
    return {
        "policy_version": "review-routing-evaluation-v2",
        "strict_target": "object_detection",
        "arm": arm,
        "routing_scope": "compatible_kind_and_overlapping_source_page",
        "candidate_filter": "review_dimension=object_detection",
        "rows": rows,
        "score": score_review_routing(rows),
    }


def _detection_review_row(
    *,
    case_id: str,
    item_id: str,
    kind: str,
    pages: object,
    strict_correct: bool,
    candidates: list[object],
    source: str,
) -> dict[str, object]:
    source_pages = sorted(
        {
            int(page)
            for page in pages
            if isinstance(page, int)
        }
    ) if isinstance(pages, Iterable) and not isinstance(
        pages, (str, bytes, bytearray)
    ) else []
    matched: list[dict[str, object]] = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        candidate_pages = {
            int(page)
            for page in candidate.get("pages", [])
            if isinstance(page, int)
        }
        if not set(source_pages).intersection(candidate_pages):
            continue
        if not _compatible_review_kind(kind, str(candidate.get("object_kind"))):
            continue
        matched.append(
            {
                "object_key": candidate.get("object_key"),
                "reason_code": candidate.get("reason_code"),
                "severity": candidate.get("severity"),
                "pages": sorted(candidate_pages),
            }
        )
    return {
        "case_id": case_id,
        "item_id": item_id,
        "kind": kind,
        "pages": source_pages,
        "source": source,
        "strict_correct": strict_correct,
        "routed_to_review": bool(matched),
        "reviewed_correct": None,
        "matched_review_candidates": matched,
    }


def _compatible_review_kind(gold_kind: str, candidate_kind: str) -> bool:
    if gold_kind == candidate_kind:
        return True
    return {gold_kind, candidate_kind}.issubset({"figure", "chart"})
