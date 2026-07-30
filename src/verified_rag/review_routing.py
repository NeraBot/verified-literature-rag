from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from itertools import pairwise
from typing import Any

GROBID_COORDINATE_REVIEW_POLICY = "grobid-coordinate-risk-v1"
REVIEW_BATCH_POLICY = "review-region-batch-v1"
REVIEW_IDENTITY_POLICY = "review-object-identity-v1"


def grobid_coordinate_review_candidates(
    structure: Any,
) -> list[dict[str, object]]:
    """Build deterministic coordinate-risk items from GROBID evidence.

    GROBID exposes title coordinates through the front-matter chunk, but the
    parsed author, affiliation, email, and keyword fields do not carry their
    own boxes. Cross-page prose also needs review when it begins at the first
    page boundary or when a footnote-bearing paragraph is followed by a
    same-section paragraph that crosses a page boundary.

    Other cross-page chunks remain telemetry. This keeps the complete audit
    trail without sending every ordinary page continuation to reviewers.
    """
    candidates: list[dict[str, object]] = []
    chunks = list(getattr(structure, "chunks", []))
    metadata = getattr(structure, "metadata", None)
    front_matter_chunks = [
        chunk
        for chunk in chunks
        if str(getattr(chunk, "block_kind", "")) == "metadata"
    ]
    front_boxes = [
        _box_dump(box)
        for chunk in front_matter_chunks
        for box in getattr(chunk, "boxes", [])
    ]
    front_pages = _pages_from_boxes(front_boxes) or [1]

    identity_fields = {
        "title": getattr(metadata, "title", None),
        "authors": list(getattr(metadata, "authors", []) or []),
        "affiliations": list(
            getattr(metadata, "affiliations", []) or []
        ),
        "emails": list(getattr(metadata, "emails", []) or []),
    }
    missing_identity_anchors = [
        field
        for field in ("authors", "affiliations", "emails")
        if identity_fields[field]
    ]
    if missing_identity_anchors:
        candidates.append(
            _candidate(
                object_key="grobid-metadata:identity",
                pages=front_pages,
                reason_code="metadata_fields_without_dedicated_anchors",
                severity="high",
                queue_disposition="active",
                review_batch_key=_batch_key("front-matter", front_pages),
                evidence={
                    "metadata_fields_present": [
                        field
                        for field, value in identity_fields.items()
                        if value
                    ],
                    "missing_dedicated_anchor_fields": (
                        missing_identity_anchors
                    ),
                    "title_anchor_boxes": front_boxes,
                    "content_sha256": _sha256(identity_fields),
                    "anchor_sha256": _sha256(front_boxes),
                    "identity_basis": "parsed_metadata_field_group",
                },
            )
        )

    keywords = list(getattr(metadata, "keywords", []) or [])
    if keywords:
        candidates.append(
            _candidate(
                object_key="grobid-metadata:keywords",
                pages=front_pages,
                reason_code="metadata_keywords_without_dedicated_anchors",
                severity="high",
                queue_disposition="active",
                review_batch_key=_batch_key("front-matter", front_pages),
                evidence={
                    "keyword_count": len(keywords),
                    "title_anchor_boxes": front_boxes,
                    "content_sha256": _sha256(keywords),
                    "anchor_sha256": _sha256(front_boxes),
                    "identity_basis": "parsed_metadata_keyword_group",
                },
            )
        )

    for chunk in chunks:
        boxes = [_box_dump(box) for box in getattr(chunk, "boxes", [])]
        pages = _pages_from_boxes(boxes)
        if len(pages) < 2:
            continue
        active = pages[0] == 1
        candidates.append(
            _candidate(
                object_key=f"grobid-chunk:{int(chunk.ordinal)}",
                pages=pages,
                reason_code=(
                    "first_page_prose_crosses_page_boundary"
                    if active
                    else "prose_crosses_page_boundary"
                ),
                severity="high" if active else "low",
                queue_disposition="active" if active else "telemetry",
                review_batch_key=_batch_key("page-boundary", pages),
                evidence={
                    "chunk_ordinal": int(chunk.ordinal),
                    "block_kind": str(
                        getattr(chunk, "block_kind", "paragraph")
                    ),
                    "section": getattr(chunk, "section", None),
                    "section_path": list(
                        getattr(chunk, "section_path", []) or []
                    ),
                    "tei_id": getattr(chunk, "tei_id", None),
                    "boxes": boxes,
                    "content_sha256": _sha256(
                        str(getattr(chunk, "text", ""))
                    ),
                    "anchor_sha256": _sha256(boxes),
                    "identity_basis": "grobid_chunk_ordinal",
                },
            )
        )

    for left, right in pairwise(chunks):
        right_boxes = [
            _box_dump(box) for box in getattr(right, "boxes", [])
        ]
        right_pages = _pages_from_boxes(right_boxes)
        if len(right_pages) < 2:
            continue
        if getattr(left, "section", None) != getattr(
            right, "section", None
        ):
            continue
        footnote_targets = sorted(
            {
                str(target)
                for target in getattr(left, "ref_targets", []) or []
                if "foot" in str(target).casefold()
            }
        )
        if not footnote_targets:
            continue
        left_boxes = [
            _box_dump(box) for box in getattr(left, "boxes", [])
        ]
        span_boxes = [*left_boxes, *right_boxes]
        pages = _pages_from_boxes(span_boxes)
        candidates.append(
            _candidate(
                object_key=(
                    f"grobid-span:{int(left.ordinal)}-{int(right.ordinal)}"
                ),
                pages=pages,
                reason_code="footnote_adjacent_prose_crosses_page_boundary",
                severity="high",
                queue_disposition="active",
                review_batch_key=_batch_key("page-boundary", pages),
                evidence={
                    "chunk_ordinals": [
                        int(left.ordinal),
                        int(right.ordinal),
                    ],
                    "section": getattr(left, "section", None),
                    "footnote_targets": footnote_targets,
                    "boxes": span_boxes,
                    "content_sha256": _sha256(
                        [
                            str(getattr(left, "text", "")),
                            str(getattr(right, "text", "")),
                        ]
                    ),
                    "anchor_sha256": _sha256(span_boxes),
                    "identity_basis": "adjacent_grobid_chunk_span",
                },
            )
        )
    return candidates


def review_identity_manifest(
    candidates: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    """Freeze candidate identities and evidence hashes for replay audits."""
    objects = [
        {
            "object_kind": str(candidate.get("object_kind") or ""),
            "object_key": str(candidate.get("object_key") or ""),
            "pages": _integer_pages(candidate.get("pages", [])),
            "queue_disposition": str(
                candidate.get("queue_disposition") or "active"
            ),
            "review_batch_key": str(
                candidate.get("review_batch_key") or ""
            ),
            "content_sha256": str(
                _evidence(candidate).get("content_sha256") or ""
            ),
            "anchor_sha256": str(
                _evidence(candidate).get("anchor_sha256") or ""
            ),
            "identity_basis": str(
                _evidence(candidate).get("identity_basis") or ""
            ),
        }
        for candidate in candidates
    ]
    return {
        "policy_version": REVIEW_IDENTITY_POLICY,
        "coordinate_review_policy": GROBID_COORDINATE_REVIEW_POLICY,
        "batch_policy": REVIEW_BATCH_POLICY,
        "object_count": len(objects),
        "active_object_count": sum(
            item["queue_disposition"] == "active" for item in objects
        ),
        "manifest_sha256": _sha256(objects),
        "objects": objects,
    }


def production_review_items(
    candidates: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    """Adapt benchmark candidates to the persistent parser-review schema."""
    items: list[dict[str, object]] = []
    for candidate in candidates:
        evidence = dict(_evidence(candidate))
        evidence.update(
            {
                "review_dimension": str(
                    candidate.get("review_dimension")
                    or "coordinate_fidelity"
                ),
                "target_scope": str(
                    candidate.get("target_scope") or "canonical_object"
                ),
                "pages": _integer_pages(candidate.get("pages", [])),
                "review_batch_key": str(
                    candidate.get("review_batch_key") or ""
                ),
            }
        )
        items.append(
            {
                "object_kind": str(
                    candidate.get("object_kind") or "prose"
                ),
                "object_key": str(candidate.get("object_key") or ""),
                "reason_code": str(
                    candidate.get("reason_code")
                    or "grobid_coordinate_review_required"
                ),
                "severity": str(candidate.get("severity") or "medium"),
                "queue_disposition": str(
                    candidate.get("queue_disposition") or "active"
                ),
                "recommended_action": "confirm_coordinates",
                "source_region_id": None,
                "evidence": evidence,
            }
        )
    return items


def _candidate(
    *,
    object_key: str,
    pages: list[int],
    reason_code: str,
    severity: str,
    queue_disposition: str,
    review_batch_key: str,
    evidence: dict[str, object],
) -> dict[str, object]:
    return {
        "object_kind": "prose",
        "review_dimension": "coordinate_fidelity",
        "object_key": object_key,
        "target_scope": "canonical_object",
        "pages": pages,
        "reason_code": reason_code,
        "severity": severity,
        "queue_disposition": queue_disposition,
        "review_batch_key": review_batch_key,
        "evidence": {
            "policy_version": GROBID_COORDINATE_REVIEW_POLICY,
            "review_batch_key": review_batch_key,
            **evidence,
        },
    }


def _batch_key(scope: str, pages: Sequence[int]) -> str:
    page_text = "-".join(str(page) for page in sorted(set(pages)))
    return f"{REVIEW_BATCH_POLICY}:{scope}:pages-{page_text or 'unknown'}"


def _box_dump(box: Any) -> dict[str, object]:
    if hasattr(box, "model_dump"):
        return dict(box.model_dump())
    if isinstance(box, Mapping):
        return dict(box)
    return {
        "page": int(box.page),
        "x": float(box.x),
        "y": float(box.y),
        "width": float(box.width),
        "height": float(box.height),
    }


def _pages_from_boxes(boxes: Sequence[Mapping[str, object]]) -> list[int]:
    return sorted(
        {
            int(box["page"])
            for box in boxes
            if isinstance(box.get("page"), int)
        }
    )


def _integer_pages(value: object) -> list[int]:
    if not isinstance(value, Sequence) or isinstance(
        value, (str, bytes, bytearray)
    ):
        return []
    return sorted(
        {
            int(page)
            for page in value
            if isinstance(page, int) and not isinstance(page, bool)
        }
    )


def _evidence(candidate: Mapping[str, object]) -> Mapping[str, object]:
    value = candidate.get("evidence")
    return value if isinstance(value, Mapping) else {}


def _sha256(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
