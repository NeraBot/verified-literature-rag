from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Literal

from verified_rag.config import canonical_json
from verified_rag.db import utc_now
from verified_rag.ids import new_id


EQUIVALENCE_POLICY_VERSION = "evidence-equivalence-v1"


@dataclass(frozen=True)
class EvidenceCompatibility:
    verdict: Literal["exact", "normalized_equivalent", "material_change", "ambiguous"]
    carry_forward_allowed: bool
    details: dict[str, object]


def compare_evidence_rows(
    source: sqlite3.Row | dict[str, object],
    candidate: sqlite3.Row | dict[str, object],
) -> EvidenceCompatibility:
    left = dict(source)
    right = dict(candidate)
    required_equal = {
        "source_sha256": left.get("source_sha256") == right.get("source_sha256"),
        "page_range": (left.get("page_start"), left.get("page_end"))
        == (right.get("page_start"), right.get("page_end")),
        "source_kind": left.get("source_kind") == right.get("source_kind"),
        "normalized_quote_hash": left.get("normalized_quote_hash")
        == right.get("normalized_quote_hash"),
        "table_semantics": _canonical_optional_json(left.get("table_cell_json"))
        == _canonical_optional_json(right.get("table_cell_json")),
    }
    overlap = _maximum_box_overlap(left.get("bbox_json"), right.get("bbox_json"))
    details: dict[str, object] = {
        **required_equal,
        "maximum_bbox_iou": overlap,
        "policy_version": EQUIVALENCE_POLICY_VERSION,
    }
    if not all(required_equal.values()):
        return EvidenceCompatibility("material_change", False, details)
    exact = (
        left.get("quote_text") == right.get("quote_text")
        and _canonical_optional_json(left.get("bbox_json"))
        == _canonical_optional_json(right.get("bbox_json"))
    )
    if exact:
        return EvidenceCompatibility("exact", True, details)
    if overlap is None or overlap < 0.8:
        return EvidenceCompatibility("ambiguous", False, details)
    return EvidenceCompatibility("normalized_equivalent", True, details)


def record_evidence_equivalence(
    connection: sqlite3.Connection,
    *,
    from_span_id: str,
    to_span_id: str,
) -> EvidenceCompatibility:
    rows = []
    for span_id in (from_span_id, to_span_id):
        row = connection.execute(
            """
            SELECT s.*, dv.source_sha256
            FROM evidence_spans s
            JOIN document_versions dv
              ON dv.document_version_id = s.document_version_id
            WHERE s.span_id = ?
            """,
            (span_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Evidence span {span_id!r} does not exist")
        rows.append(row)
    result = compare_evidence_rows(rows[0], rows[1])
    connection.execute(
        """
        INSERT INTO evidence_equivalence_decisions (
          equivalence_id, from_span_id, to_span_id, verdict,
          carry_forward_allowed, policy_version, details_json,
          decided_by, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'deterministic', ?)
        """,
        (
            new_id("equivalence"),
            from_span_id,
            to_span_id,
            result.verdict,
            int(result.carry_forward_allowed),
            EQUIVALENCE_POLICY_VERSION,
            canonical_json(result.details),
            utc_now(),
        ),
    )
    return result


def _canonical_optional_json(value: object) -> str | None:
    if value is None:
        return None
    try:
        decoded = json.loads(str(value))
    except (TypeError, json.JSONDecodeError):
        return None
    return canonical_json(decoded)


def _maximum_box_overlap(left_value: object, right_value: object) -> float | None:
    try:
        left_boxes = json.loads(str(left_value))
        right_boxes = json.loads(str(right_value))
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(left_boxes, list) or not isinstance(right_boxes, list):
        return None
    overlaps = [
        _box_iou(left, right)
        for left in left_boxes
        for right in right_boxes
        if isinstance(left, dict)
        and isinstance(right, dict)
        and left.get("page") == right.get("page")
    ]
    return max(overlaps) if overlaps else None


def _box_iou(left: dict[str, object], right: dict[str, object]) -> float:
    try:
        lx, ly, lw, lh = (float(left[key]) for key in ("x", "y", "width", "height"))
        rx, ry, rw, rh = (float(right[key]) for key in ("x", "y", "width", "height"))
    except (KeyError, TypeError, ValueError):
        return 0.0
    intersection_width = max(0.0, min(lx + lw, rx + rw) - max(lx, rx))
    intersection_height = max(0.0, min(ly + lh, ry + rh) - max(ly, ry))
    intersection = intersection_width * intersection_height
    union = lw * lh + rw * rh - intersection
    return intersection / union if union > 0 else 0.0
