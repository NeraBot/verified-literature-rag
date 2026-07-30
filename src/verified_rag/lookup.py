from __future__ import annotations

import json
import sqlite3

from verified_rag.db import Database
from verified_rag.uploads import normalize_doi, normalize_title


class PaperNotFound(KeyError):
    pass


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
            evidence_objects = [
                {
                    **dict(row),
                    "bbox": json.loads(row["bbox_json"]),
                }
                for row in connection.execute(
                    """
                    SELECT evidence_object_id, object_kind, display_text,
                           page_start, page_end, bbox_json, source_authority,
                           verification_state, verified_at
                    FROM current_evidence_objects
                    WHERE paper_id = ? AND verification_state = 'accepted'
                    ORDER BY page_start, object_kind, evidence_object_id
                    LIMIT 500
                    """,
                    (paper["paper_id"],),
                )
            ]
        return {
            "paper": {**dict(paper), "authors": json.loads(paper["authors_json"])},
            "extraction": dict(extraction) if extraction else None,
            "claims": claims,
            "study_attributes": attributes,
            "evidence_objects": evidence_objects,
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
                JOIN papers p ON p.paper_id = c.paper_id AND p.status = 'active'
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
