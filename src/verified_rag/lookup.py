from __future__ import annotations

import json
import sqlite3

from verified_rag.db import Database
from verified_rag.evidence_presentation import EvidencePresentationService
from verified_rag.uploads import normalize_doi, normalize_title


class PaperNotFound(KeyError):
    pass


def _responsive_highlight_boxes(
    raw_boxes: object,
    *,
    page: int,
    page_width: float,
    page_height: float,
    fallback_page: int | None = None,
) -> list[dict[str, float]]:
    """Map parser PDF units to responsive percentages without guessing."""
    if (
        not isinstance(raw_boxes, list)
        or page_width <= 0
        or page_height <= 0
    ):
        return []
    boxes: list[dict[str, float]] = []
    for raw in raw_boxes:
        if not isinstance(raw, dict):
            continue
        try:
            box_page = int(raw.get("page") or fallback_page or 0)
            x = float(raw["x"])
            y = float(raw["y"])
            box_width = float(raw["width"])
            box_height = float(raw["height"])
        except (KeyError, TypeError, ValueError):
            continue
        if box_page != page or box_width <= 0 or box_height <= 0:
            continue
        left = max(0.0, min(page_width, x))
        top = max(0.0, min(page_height, y))
        right = max(left, min(page_width, x + box_width))
        bottom = max(top, min(page_height, y + box_height))
        if right <= left or bottom <= top:
            continue
        boxes.append(
            {
                "left_percent": left / page_width * 100.0,
                "top_percent": top / page_height * 100.0,
                "width_percent": (right - left) / page_width * 100.0,
                "height_percent": (bottom - top) / page_height * 100.0,
            }
        )
    return boxes


class LookupService:
    def __init__(self, database: Database):
        self.database = database

    def lookup(self, identifier: str) -> dict[str, object]:
        with self.database.connection() as connection:
            paper = self._resolve_paper(connection, identifier)
            if paper is None:
                raise PaperNotFound(identifier)
            claims = self._claims(connection, paper["paper_id"])
            attributes = [
                {
                    **dict(row),
                    "value": json.loads(row["value_json"]),
                }
                for row in connection.execute(
                    """
                    SELECT a.attribute_id, a.name, a.value_json, a.verification_status,
                           s.span_id, s.quote_text, s.page_start, s.page_end, s.bbox_json
                    FROM study_attributes a
                    JOIN extractions e ON e.extraction_id = a.extraction_id AND e.is_current = 1
                    JOIN evidence_spans s ON s.span_id = a.span_id
                    WHERE a.paper_id = ? AND a.verification_status IN ('verified','qualified')
                    ORDER BY a.name
                    """,
                    (paper["paper_id"],),
                )
            ]
            extraction = connection.execute(
                """
                SELECT extraction_id, document_version_id, run_id, parse_id,
                       prompt_version, model_config_version, navigation_summary,
                       extraction_mode, created_at
                FROM extractions WHERE paper_id = ? AND is_current = 1
                """,
                (paper["paper_id"],),
            ).fetchone()
            coverage_rows = connection.execute(
                """
                SELECT c.claim_kind, c.verification_status, count(*) AS count
                FROM claims c
                JOIN extractions e ON e.extraction_id = c.extraction_id AND e.is_current = 1
                WHERE c.paper_id = ?
                GROUP BY c.claim_kind, c.verification_status
                """,
                (paper["paper_id"],),
            ).fetchall()
            active_kinds = sorted(
                {
                    row["claim_kind"]
                    for row in coverage_rows
                    if row["verification_status"] in {"verified", "qualified"}
                }
            )
            excluded_kinds = sorted(
                {
                    row["claim_kind"]
                    for row in coverage_rows
                    if row["verification_status"] == "excluded"
                }
                - set(active_kinds)
            )
            evidence_objects = []
            for row in connection.execute(
                """
                SELECT current.evidence_object_id, current.object_kind,
                       current.display_text, current.canonical_payload_json,
                       current.page_start,
                       current.page_end, current.bbox_json,
                       current.source_authority, current.verification_state,
                       current.verified_at, navigation.card_title,
                       navigation.description,
                       navigation.description_method,
                       navigation.answer_eligibility,
                       navigation.eligibility_reason,
                       navigation.duplicate_of_evidence_object_id,
                       navigation.support_evidence_ids_json,
                       navigation.validation_status
                         AS navigation_validation_status,
                       navigation.policy_version
                         AS navigation_policy_version
                FROM current_evidence_objects current
                LEFT JOIN evidence_navigation_metadata navigation
                  ON navigation.evidence_object_id =
                     current.evidence_object_id
                WHERE current.paper_id = ?
                  AND current.run_id = ?
                  AND current.verification_state IN ('accepted','needs_review')
                ORDER BY current.page_start, current.object_kind,
                         current.evidence_object_id
                LIMIT 1000
                """,
                (paper["paper_id"], paper["active_run_id"]),
            ):
                item = {
                    **dict(row),
                    "canonical_payload": json.loads(
                        row["canonical_payload_json"]
                    ),
                    "bbox": json.loads(row["bbox_json"]),
                }
                evidence_objects.append(
                    EvidencePresentationService.decorate(item)
                )
            evidence_quality: dict[str, int] = {}
            for item in evidence_objects:
                eligibility = str(item["answer_eligibility"])
                evidence_quality[eligibility] = (
                    evidence_quality.get(eligibility, 0) + 1
                )
        return {
            "paper": {**dict(paper), "authors": json.loads(paper["authors_json"])},
            "extraction": dict(extraction) if extraction else None,
            "claims": claims,
            "study_attributes": attributes,
            "evidence_objects": evidence_objects,
            "evidence_quality": evidence_quality,
            "coverage": {
                "active_claim_kinds": active_kinds,
                "excluded_claim_kinds": excluded_kinds,
                "status_counts": [dict(row) for row in coverage_rows],
            },
        }

    @staticmethod
    def _resolve_paper(connection: sqlite3.Connection, identifier: str):
        value = identifier.strip()
        doi = normalize_doi(value)
        title = normalize_title(value)
        rows = connection.execute(
            """
            SELECT p.* FROM papers p
            JOIN pipeline_runs r ON r.run_id = p.active_run_id AND r.status = 'active'
            WHERE p.status = 'active'
            ORDER BY p.ingested_at DESC
            """
        ).fetchall()
        for row in rows:
            if doi and row["doi"] and normalize_doi(row["doi"]) == doi:
                return row
            if normalize_title(row["title"]) == title:
                return row
            if any(normalize_title(alias) == title for alias in json.loads(row["aliases_json"])):
                return row
            if row["paper_id"] == value:
                return row
        return None

    @staticmethod
    def _claims(connection: sqlite3.Connection, paper_id: str) -> list[dict[str, object]]:
        rows = connection.execute(
            """
            SELECT c.claim_id, c.lineage_id, c.claim_kind, c.claim_text,
                   c.population, c.intervention_or_system, c.outcome, c.metric,
                   c.value_json, c.unit, c.conditions_json, c.hedges,
                   c.verification_status, c.verified_at,
                   s.span_id, s.quote_text, s.page_start, s.page_end, s.section,
                   s.bbox_json, s.source_kind, s.table_cell_json,
                   s.source_locator_kind, s.source_locator_id,
                   vr.faithfulness_status, vr.context_status, vr.hedge_status
            FROM claims c
            JOIN extractions e ON e.extraction_id = c.extraction_id AND e.is_current = 1
            JOIN claim_evidence ce ON ce.claim_id = c.claim_id
            JOIN evidence_spans s ON s.span_id = ce.span_id
            LEFT JOIN verification_results vr ON vr.target_type = 'claim'
              AND vr.target_id = c.claim_id AND vr.attempt = (
                SELECT max(v2.attempt) FROM verification_results v2
                WHERE v2.target_type = 'claim' AND v2.target_id = c.claim_id
              )
            WHERE c.paper_id = ? AND c.verification_status IN ('verified','qualified')
            ORDER BY c.claim_kind, c.claim_id, s.span_id
            """,
            (paper_id,),
        ).fetchall()
        claims: dict[str, dict[str, object]] = {}
        for row in rows:
            item = claims.setdefault(
                row["claim_id"],
                {
                    "claim_id": row["claim_id"],
                    "lineage_id": row["lineage_id"],
                    "claim_kind": row["claim_kind"],
                    "claim_text": row["claim_text"],
                    "population": row["population"],
                    "intervention_or_system": row["intervention_or_system"],
                    "outcome": row["outcome"],
                    "metric": row["metric"],
                    "value": json.loads(row["value_json"]) if row["value_json"] else None,
                    "unit": row["unit"],
                    "conditions": json.loads(row["conditions_json"])
                    if row["conditions_json"]
                    else None,
                    "hedges": row["hedges"],
                    "verification_status": row["verification_status"],
                    "verified_at": row["verified_at"],
                    "verification": {
                        "faithfulness": row["faithfulness_status"],
                        "context": row["context_status"],
                        "hedge": row["hedge_status"],
                    },
                    "evidence": [],
                },
            )
            item["evidence"].append(
                {
                    "span_id": row["span_id"],
                    "quote_text": row["quote_text"],
                    "page_start": row["page_start"],
                    "page_end": row["page_end"],
                    "section": row["section"],
                    "bbox": json.loads(row["bbox_json"]),
                    "source_kind": row["source_kind"],
                    "source_locator_kind": row["source_locator_kind"],
                    "source_locator_id": row["source_locator_id"],
                    "table_cell": json.loads(row["table_cell_json"])
                    if row["table_cell_json"]
                    else None,
                }
            )
        return list(claims.values())

    def evidence_detail(self, span_id: str) -> dict[str, object]:
        if span_id.startswith("eo-"):
            from verified_rag.evidence_objects import EvidenceObjectService

            try:
                return EvidenceObjectService(self.database).detail(span_id)
            except KeyError as exc:
                raise PaperNotFound(span_id) from exc
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT s.*, c.claim_id, c.claim_text, c.verification_status,
                       p.paper_id, p.title, dv.pdf_path, e.extraction_id,
                       e.model_config_version, e.prompt_version, e.parse_id
                FROM evidence_spans s
                JOIN claim_evidence ce ON ce.span_id = s.span_id
                JOIN claims c ON c.claim_id = ce.claim_id
                JOIN extractions e ON e.extraction_id = c.extraction_id AND e.is_current = 1
                JOIN papers p ON p.paper_id = c.paper_id
                  AND p.status = 'active' AND p.active_run_id = e.run_id
                JOIN document_versions dv ON dv.document_version_id = s.document_version_id
                WHERE s.span_id = ?
                """,
                (span_id,),
            ).fetchone()
        if row is None:
            raise PaperNotFound(span_id)
        result = dict(row)
        result["bbox"] = json.loads(result.pop("bbox_json"))
        result["table_cell"] = (
            json.loads(result.pop("table_cell_json"))
            if result["table_cell_json"]
            else None
        )
        return result

    def evidence_highlight(
        self,
        *,
        paper_id: str,
        span_id: str,
        page: int,
    ) -> dict[str, object]:
        item = self.evidence_detail(span_id)
        if str(item["paper_id"]) != paper_id:
            raise PaperNotFound(span_id)
        parse_id = str(item["parse_id"])
        with self.database.connection() as connection:
            page_row = connection.execute(
                """
                SELECT width, height FROM document_pages
                WHERE parse_id = ? AND page_number = ?
                """,
                (parse_id, page),
            ).fetchone()
        if page_row is None:
            raise PaperNotFound(span_id)
        width = float(page_row["width"])
        height = float(page_row["height"])
        if width <= 0 or height <= 0:
            raise PaperNotFound(span_id)
        raw_boxes = item.get("bbox")
        boxes = _responsive_highlight_boxes(
            raw_boxes,
            page=page,
            page_width=width,
            page_height=height,
            fallback_page=(
                int(item["page_start"])
                if item.get("page_start") is not None
                else None
            ),
        )
        source_pages: set[int] = set()
        if isinstance(raw_boxes, list):
            for raw in raw_boxes:
                if not isinstance(raw, dict):
                    continue
                try:
                    source_page = int(
                        raw.get("page") or item.get("page_start") or 0
                    )
                except (TypeError, ValueError):
                    continue
                if source_page > 0:
                    source_pages.add(source_page)
        pages = sorted(source_pages)
        if not pages and item.get("page_start") is not None:
            start = int(item["page_start"])
            end = int(item.get("page_end") or start)
            pages = list(range(start, end + 1))
        return {
            "evidence_id": span_id,
            "paper_id": paper_id,
            "page": page,
            "pages": pages,
            "boxes": boxes,
            "exact_region_available": bool(boxes),
            "coordinate_system": "pdf_units_top_left",
            "transform_version": "responsive-highlight-v1",
            "reference_page": {"width": width, "height": height},
            "object_kind": str(
                item.get("object_kind")
                or item.get("source_kind")
                or item.get("section")
                or "evidence"
            ),
        }
