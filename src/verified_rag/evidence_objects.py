from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from verified_rag.config import canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.evidence_presentation import EvidencePresentationService
from verified_rag.ids import new_id
from verified_rag.worker import PermanentStepFailure, RunClaim, StepHandler, StepOutcome

EVIDENCE_ADMISSION_POLICY = "evidence-object-admission-v1"
EVIDENCE_FIDELITY_POLICY = "evidence-object-source-fidelity-v1"
TOKEN_RE = re.compile(r"[a-z0-9]+")
QUERY_STOPWORDS = {
    "a",
    "an",
    "and",
    "anything",
    "are",
    "authors",
    "but",
    "does",
    "describe",
    "discuss",
    "explain",
    "for",
    "from",
    "give",
    "in",
    "is",
    "it",
    "me",
    "mention",
    "of",
    "or",
    "paper",
    "report",
    "reported",
    "reports",
    "state",
    "tell",
    "that",
    "the",
    "their",
    "this",
    "to",
    "used",
    "was",
    "were",
    "what",
    "which",
    "with",
}


class EvidenceFidelityFailure(PermanentStepFailure):
    code = "evidence_fidelity_failure"


@dataclass(frozen=True)
class EvidenceCandidate:
    object_kind: str
    source_locator_kind: str
    source_locator_id: str
    display_text: str
    canonical_payload: dict[str, object]
    page_start: int | None
    page_end: int | None
    bbox: object
    source_region_id: str | None = None
    source_ordinal: int | None = None


class EvidenceObjectService:
    """Materialize and verify immutable I1 parser objects without model inference."""

    def __init__(self, database: Database):
        self.database = database

    def build_candidates(
        self,
        connection: sqlite3.Connection,
        *,
        parse_id: str,
    ) -> list[EvidenceCandidate]:
        candidates: list[EvidenceCandidate] = []
        for row in connection.execute(
            """
            SELECT chunk_id, ordinal, section, text_content, normalized_text,
                   page_start, page_end, bbox_json, structure_json
            FROM document_chunks WHERE parse_id = ? ORDER BY ordinal
            """,
            (parse_id,),
        ):
            text = str(row["text_content"]).strip()
            section = str(row["section"] or "")
            object_kind = (
                "algorithm"
                if "algorithm" in section.casefold()
                or re.match(r"^\s*algorithm\s+\d+", text, flags=re.IGNORECASE)
                else "prose"
            )
            candidates.append(
                EvidenceCandidate(
                    object_kind=object_kind,
                    source_locator_kind="chunk",
                    source_locator_id=str(row["chunk_id"]),
                    display_text=text,
                    canonical_payload={
                        "text": text,
                        "normalized_text": row["normalized_text"],
                        "section": row["section"],
                        "structure": self._json(row["structure_json"], {}),
                    },
                    page_start=int(row["page_start"]),
                    page_end=int(row["page_end"]),
                    bbox=self._json(row["bbox_json"], []),
                    source_ordinal=int(row["ordinal"]),
                )
            )

        for row in connection.execute(
            """
            SELECT table_id, source_region_id, caption, linearized_text,
                   cells_json, structure_sha256, reconciliation_status,
                   extraction_status, page_start, page_end, bbox_json
            FROM parsed_tables WHERE parse_id = ? ORDER BY ordinal
            """,
            (parse_id,),
        ):
            text = " ".join(
                part.strip()
                for part in (
                    str(row["caption"] or ""),
                    str(row["linearized_text"] or ""),
                )
                if part and part.strip()
            )
            if not text:
                continue
            candidates.append(
                EvidenceCandidate(
                    object_kind="table",
                    source_locator_kind="table",
                    source_locator_id=str(row["table_id"]),
                    display_text=text,
                    canonical_payload={
                        "caption": row["caption"],
                        "linearized_text": row["linearized_text"],
                        "cells": self._json(row["cells_json"], []),
                        "structure_sha256": row["structure_sha256"],
                        "reconciliation_status": row["reconciliation_status"],
                        "extraction_status": row["extraction_status"],
                    },
                    page_start=int(row["page_start"]),
                    page_end=int(row["page_end"]),
                    bbox=self._json(row["bbox_json"], []),
                    source_region_id=row["source_region_id"],
                )
            )

        for row in connection.execute(
            """
            SELECT note_id, note_kind, text_content, normalized_text,
                   page_start, page_end, bbox_json, structure_json
            FROM document_notes WHERE parse_id = ? ORDER BY ordinal
            """,
            (parse_id,),
        ):
            candidates.append(
                EvidenceCandidate(
                    object_kind=str(row["note_kind"]),
                    source_locator_kind="note",
                    source_locator_id=str(row["note_id"]),
                    display_text=str(row["text_content"]).strip(),
                    canonical_payload={
                        "text": row["text_content"],
                        "normalized_text": row["normalized_text"],
                        "structure": self._json(row["structure_json"], {}),
                    },
                    page_start=(
                        int(row["page_start"])
                        if row["page_start"] is not None
                        else None
                    ),
                    page_end=(
                        int(row["page_end"]) if row["page_end"] is not None else None
                    ),
                    bbox=self._json(row["bbox_json"], []),
                )
            )

        candidates.extend(self._canonical_region_candidates(connection, parse_id))
        return candidates

    def backfill_parser_grounded(self) -> dict[str, object]:
        """Project existing parser-grounded extractions without rerunning I1."""
        created_at = utc_now()
        migrated: list[dict[str, object]] = []
        with self.database.connection() as connection, connection:
            rows = connection.execute(
                """
                SELECT e.extraction_id, e.run_id, e.paper_id,
                       e.document_version_id, e.parse_id,
                       r.run_kind, r.config_version
                FROM extractions e
                JOIN pipeline_runs r ON r.run_id = e.run_id
                WHERE e.extraction_mode = 'parser_grounded'
                ORDER BY e.created_at, e.extraction_id
                """
            ).fetchall()
            for row in rows:
                existing_count = connection.execute(
                    """
                    SELECT count(*) FROM evidence_objects
                    WHERE extraction_id = ?
                    """,
                    (row["extraction_id"],),
                ).fetchone()[0]
                inserted = {
                    "candidate_count": existing_count,
                    "inserted_count": 0,
                    "linked_review_count": 0,
                }
                if existing_count == 0:
                    candidates = self.build_candidates(
                        connection,
                        parse_id=str(row["parse_id"]),
                    )
                    claim = RunClaim(
                        run_id=str(row["run_id"]),
                        paper_id=str(row["paper_id"]),
                        document_version_id=str(row["document_version_id"]),
                        run_kind=str(row["run_kind"]),
                        current_step="I3_verify",
                        config_version=str(row["config_version"]),
                        owner="evidence-realignment",
                        lease_expires_at=created_at,
                    )
                    inserted = self.admit(
                        connection,
                        claim=claim,
                        extraction_id=str(row["extraction_id"]),
                        candidates=candidates,
                        created_at=created_at,
                    )
                inserted["linked_review_count"] += self.link_pending_reviews(
                    connection,
                    extraction_id=str(row["extraction_id"]),
                    created_at=created_at,
                )
                verified = self.verify_extraction(
                    connection,
                    extraction_id=str(row["extraction_id"]),
                    created_at=created_at,
                )
                migrated.append(
                    {
                        "extraction_id": row["extraction_id"],
                        "run_id": row["run_id"],
                        "admission": inserted,
                        "verification": verified,
                    }
                )
        return {
            "policy_version": EVIDENCE_FIDELITY_POLICY,
            "extraction_count": len(migrated),
            "model_request_count": 0,
            "off_device_request_count": 0,
            "extractions": migrated,
        }

    def link_pending_reviews(
        self,
        connection: sqlite3.Connection,
        *,
        extraction_id: str,
        created_at: str,
    ) -> int:
        """Backfill fail-closed links for parser-native review identities."""

        parse_id = self._parse_id(connection, extraction_id)
        reviews = connection.execute(
            """
            SELECT review_item_id, source_region_id, object_kind, object_key,
                   evidence_json
            FROM parser_review_items
            WHERE parse_id = ? AND status = 'pending'
            """,
            (parse_id,),
        ).fetchall()
        rows = connection.execute(
            """
            SELECT evidence.*, chunk.ordinal AS source_ordinal
            FROM evidence_objects evidence
            LEFT JOIN document_chunks chunk
              ON evidence.source_locator_kind = 'chunk'
             AND chunk.chunk_id = evidence.source_locator_id
            WHERE evidence.extraction_id = ?
            """,
            (extraction_id,),
        ).fetchall()
        linked = 0
        for row in rows:
            candidate = EvidenceCandidate(
                object_kind=str(row["object_kind"]),
                source_locator_kind=str(row["source_locator_kind"]),
                source_locator_id=str(row["source_locator_id"]),
                display_text=str(row["display_text"]),
                canonical_payload=self._json(row["canonical_payload_json"], {}),
                page_start=row["page_start"],
                page_end=row["page_end"],
                bbox=self._json(row["bbox_json"], []),
                source_region_id=row["source_region_id"],
                source_ordinal=(
                    int(row["source_ordinal"])
                    if row["source_ordinal"] is not None
                    else None
                ),
            )
            for review in reviews:
                if not self._review_matches(candidate, review):
                    continue
                connection.execute(
                    """
                    INSERT OR IGNORE INTO evidence_object_review_links (
                      evidence_object_id, review_item_id, created_at
                    ) VALUES (?, ?, ?)
                    """,
                    (
                        row["evidence_object_id"],
                        review["review_item_id"],
                        created_at,
                    ),
                )
                linked += int(connection.execute("SELECT changes()").fetchone()[0])
        return linked

    def admit(
        self,
        connection: sqlite3.Connection,
        *,
        claim: RunClaim,
        extraction_id: str,
        candidates: list[EvidenceCandidate],
        created_at: str,
    ) -> dict[str, int]:
        inserted = 0
        linked_reviews = 0
        review_rows = connection.execute(
            """
            SELECT review_item_id, source_region_id, object_kind, object_key,
                   evidence_json
            FROM parser_review_items
            WHERE parse_id = ? AND status = 'pending'
            """,
            (self._parse_id(connection, extraction_id),),
        ).fetchall()
        for candidate in candidates:
            payload_json = canonical_json(candidate.canonical_payload)
            content_sha256 = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
            evidence_object_id = new_id("evidence_object")
            connection.execute(
                """
                INSERT INTO evidence_objects (
                  evidence_object_id, run_id, paper_id, document_version_id,
                  extraction_id, parse_id, object_kind, source_locator_kind,
                  source_locator_id, source_region_id, display_text,
                  canonical_payload_json, content_sha256, page_start, page_end,
                  bbox_json, source_authority, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          'immutable_i1_parse', ?)
                ON CONFLICT(
                  extraction_id, object_kind, source_locator_kind,
                  source_locator_id, content_sha256
                ) DO NOTHING
                """,
                (
                    evidence_object_id,
                    claim.run_id,
                    claim.paper_id,
                    claim.document_version_id,
                    extraction_id,
                    self._parse_id(connection, extraction_id),
                    candidate.object_kind,
                    candidate.source_locator_kind,
                    candidate.source_locator_id,
                    candidate.source_region_id,
                    candidate.display_text,
                    payload_json,
                    content_sha256,
                    candidate.page_start,
                    candidate.page_end,
                    canonical_json(candidate.bbox),
                    created_at,
                ),
            )
            if connection.execute("SELECT changes()").fetchone()[0]:
                inserted += 1
            else:
                existing = connection.execute(
                    """
                    SELECT evidence_object_id FROM evidence_objects
                    WHERE extraction_id = ? AND object_kind = ?
                      AND source_locator_kind = ? AND source_locator_id = ?
                      AND content_sha256 = ?
                    """,
                    (
                        extraction_id,
                        candidate.object_kind,
                        candidate.source_locator_kind,
                        candidate.source_locator_id,
                        content_sha256,
                    ),
                ).fetchone()
                evidence_object_id = str(existing["evidence_object_id"])
            self.append_event(
                connection,
                evidence_object_id=evidence_object_id,
                state="admitted",
                reason_code="immutable_i1_object_admitted",
                policy_version=EVIDENCE_ADMISSION_POLICY,
                details={"source_locator_id": candidate.source_locator_id},
                created_at=created_at,
            )
            for review in review_rows:
                if not self._review_matches(candidate, review):
                    continue
                connection.execute(
                    """
                    INSERT OR IGNORE INTO evidence_object_review_links (
                      evidence_object_id, review_item_id, created_at
                    ) VALUES (?, ?, ?)
                    """,
                    (
                        evidence_object_id,
                        review["review_item_id"],
                        created_at,
                    ),
                )
                linked_reviews += int(
                    connection.execute("SELECT changes()").fetchone()[0]
                )
        return {
            "candidate_count": len(candidates),
            "inserted_count": inserted,
            "linked_review_count": linked_reviews,
        }

    def verify_extraction(
        self,
        connection: sqlite3.Connection,
        *,
        extraction_id: str,
        created_at: str,
    ) -> dict[str, int]:
        rows = connection.execute(
            """
            SELECT current.*, (
              SELECT count(*) FROM evidence_object_review_links link
              JOIN parser_review_items review
                ON review.review_item_id = link.review_item_id
              WHERE link.evidence_object_id = current.evidence_object_id
                AND review.status = 'pending'
            ) AS pending_review_count
            FROM current_evidence_objects current
            WHERE current.extraction_id = ?
            ORDER BY current.evidence_object_id
            """,
            (extraction_id,),
        ).fetchall()
        counts = {
            "total": len(rows),
            "accepted": 0,
            "needs_review": 0,
            "quarantined": 0,
        }
        for row in rows:
            state, reason, details = self._fidelity_decision(connection, row)
            self.append_event(
                connection,
                evidence_object_id=str(row["evidence_object_id"]),
                state=state,
                reason_code=reason,
                policy_version=EVIDENCE_FIDELITY_POLICY,
                details=details,
                created_at=created_at,
            )
            counts[state] += 1
        return counts

    def search(
        self,
        *,
        question: str,
        paper_ids: list[str],
        per_paper_limit: int = 8,
    ) -> list[dict[str, object]]:
        if not paper_ids:
            return []
        placeholders = ",".join("?" for _ in paper_ids)
        with self.database.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT current.*, p.title
                FROM current_evidence_objects current
                JOIN papers p ON p.paper_id = current.paper_id
                WHERE current.verification_state = 'accepted'
                  AND current.paper_id IN ({placeholders})
                  AND p.status = 'active' AND p.active_run_id = current.run_id
                ORDER BY current.paper_id, current.page_start,
                         current.evidence_object_id
                """,
                tuple(paper_ids),
            ).fetchall()
        question_lower = question.casefold()
        excluded = self._excluded_intents(question_lower)
        question_tokens = self._tokens(question) - excluded - QUERY_STOPWORDS
        formula_question = "formula" not in excluded and any(
            term in question_lower
            for term in (
                "formula",
                "formulas",
                "equation",
                "equations",
                "objective",
                "objectives",
            )
        )
        table_question = any(term in question_lower for term in ("table", "tables"))
        by_paper: dict[str, list[tuple[float, dict[str, object]]]] = {
            paper_id: [] for paper_id in paper_ids
        }
        for row in rows:
            item = self._public_object(row)
            if item["answer_eligibility"] != "answer_eligible":
                continue
            kind = str(item.get("object_kind") or "").casefold()
            formula_like_prose = False
            # Parser notes without a page anchor are overwhelmingly bibliography
            # entries. They remain reviewable source objects, but must not answer
            # ordinary research questions ahead of page-grounded content.
            if kind in {"reference", "bibliography"} or (
                kind == "note" and item.get("page_start") is None
            ):
                continue
            if formula_question and kind != "formula":
                # A formula can remain embedded in an accepted prose object
                # when the parser's separate formula candidate was routed to
                # review. Keep the accepted, page-grounded source available,
                # but require visible mathematical structure.
                formula_like_prose = bool(
                    re.search(
                        r"(?:=|\u2208|\u2264|\u2265|"
                        r"\b(?:log|softmax|argmin|argmax|max|min)\s*\()",
                        str(item.get("display_text") or ""),
                        flags=re.IGNORECASE,
                    )
                )
                if not formula_like_prose:
                    continue
            if table_question and kind != "table":
                continue
            text_tokens = self._tokens(str(item["display_text"]))
            # Paper titles are prepended to every indexed evidence object. A
            # title match therefore identifies the paper boundary, not the
            # relevance of an individual object.
            content_question_tokens = question_tokens - self._tokens(
                str(item.get("title") or "")
            )
            overlap = len(content_question_tokens & text_tokens)
            overview_question = (
                not content_question_tokens
                or self._is_corpus_overview_question(question_lower)
            )
            method_question = (
                self._is_method_question(question_lower) and "method" not in excluded
            )
            intent_score = self._intent_score(
                item,
                question_lower,
                excluded=excluded,
            )
            if formula_question and formula_like_prose:
                intent_score = max(intent_score, 10.0)
            if overview_question and not excluded:
                intent_score = max(intent_score, 1.0)
            # Centrality may break ties after a real lexical or intent match;
            # it must never override a formula, result, limitation, data, or
            # experiment-specific question.
            score = (
                float(overlap)
                + intent_score
                + (
                    self._centrality_score(
                        item,
                        method_question=method_question,
                    )
                    if (method_question or overview_question)
                    and (overlap or intent_score)
                    else 0.0
                )
            )
            if score > 0:
                item["score"] = score
                by_paper[str(item["paper_id"])].append((score, item))
        selected: list[dict[str, object]] = []
        for paper_id in paper_ids:
            ranked = sorted(
                by_paper[paper_id],
                key=lambda pair: (
                    -pair[0],
                    int(pair[1]["page_start"] or 0),
                    str(pair[1]["evidence_object_id"]),
                ),
            )
            selected.extend(item for _, item in ranked[:per_paper_limit])
        return selected

    def accepted_by_ids(
        self,
        *,
        evidence_object_ids: list[str],
        paper_ids: list[str],
    ) -> list[dict[str, object]]:
        if not evidence_object_ids or not paper_ids:
            return []
        id_placeholders = ",".join("?" for _ in evidence_object_ids)
        paper_placeholders = ",".join("?" for _ in paper_ids)
        with self.database.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT current.*, p.title
                FROM current_evidence_objects current
                JOIN papers p ON p.paper_id = current.paper_id
                WHERE current.verification_state = 'accepted'
                  AND current.evidence_object_id IN ({id_placeholders})
                  AND current.paper_id IN ({paper_placeholders})
                  AND p.status = 'active' AND p.active_run_id = current.run_id
                """,
                (*evidence_object_ids, *paper_ids),
            ).fetchall()
        by_id: dict[str, dict[str, object]] = {}
        for row in rows:
            item = self._public_object(row)
            if item["answer_eligibility"] == "answer_eligible":
                by_id[str(row["evidence_object_id"])] = item
        return [
            by_id[evidence_id]
            for evidence_id in evidence_object_ids
            if evidence_id in by_id
        ]

    @staticmethod
    def _intent_score(
        item: dict[str, object],
        question: str,
        *,
        excluded: set[str] | None = None,
    ) -> float:
        text = str(item.get("display_text") or "").casefold()
        kind = str(item.get("object_kind") or "").casefold()
        payload = item.get("canonical_payload")
        section = ""
        if isinstance(payload, dict):
            section = str(payload.get("section") or "")
            structure = payload.get("structure")
            if not section and isinstance(structure, dict):
                path = structure.get("section_path")
                if isinstance(path, list):
                    section = " ".join(str(value) for value in path)
        section = section.casefold()
        blocked = excluded or set()
        profiles = (
            (
                (
                    "experiment",
                    "experiments",
                    "evaluate",
                    "evaluation",
                    "benchmark",
                    "baselines",
                ),
                (
                    "experiment",
                    "evaluation",
                    "benchmark",
                    "baseline",
                    "compare",
                    "empirical",
                ),
            ),
            (
                ("limitation", "limitations", "weakness", "caveat", "threat"),
                (
                    "limitation",
                    "limited",
                    "however",
                    "future work",
                    "caveat",
                    "threat to validity",
                ),
            ),
            (
                ("result", "results", "finding", "findings", "performance"),
                ("result", "results", "outperform", "achieve", "improve", "finding"),
            ),
            (
                ("dataset", "data", "corpus", "sample"),
                (
                    "dataset",
                    "data set",
                    "data sets",
                    "data",
                    "corpus",
                    "sample",
                    "training set",
                ),
            ),
            (
                ("method", "approach", "procedure", "algorithm"),
                (
                    "method",
                    "approach",
                    "procedure",
                    "algorithm",
                    "framework",
                    "technique",
                    "we introduce",
                    "we propose",
                    "we present",
                    "we advocate",
                    "our aim",
                ),
            ),
        )
        if "formula" not in blocked and any(
            word in question
            for word in (
                "formula",
                "formulas",
                "equation",
                "equations",
                "objective",
                "objectives",
            )
        ):
            return 20.0 if kind == "formula" else 0.0
        if any(word in question for word in ("table", "tables")):
            return 20.0 if kind == "table" else 0.0
        if "abstract" in question:
            return 20.0 if "abstract" in section else 0.0
        for question_terms, source_terms in profiles:
            if set(question_terms) & blocked:
                continue
            if any(term in question for term in question_terms):
                if not any(term in text for term in source_terms):
                    return 0.0
                if "dataset" in question_terms and re.search(
                    r"\b(?:data\s+sets?|datasets?)\s+we\s+"
                    r"(?:used|use|employed)\b",
                    text,
                ):
                    return 9.0
                return 5.0
        return 0.0

    @staticmethod
    def _is_method_question(question: str) -> bool:
        if any(
            term in question
            for term in ("method", "approach", "procedure", "algorithm")
        ):
            return True
        return bool(
            re.search(
                r"\bhow\b.{0,80}\b(?:work|works|operate|operates|function|functions)\b",
                question,
            )
        )

    @staticmethod
    def _is_corpus_overview_question(question: str) -> bool:
        return bool(
            re.search(
                r"\b(?:compare|comparison|contrast)\b.{0,80}\bpapers?\b"
                r"|\bpapers?\b.{0,80}\b(?:differ|difference|differences|compare)\b"
                r"|\bacross\b.{0,80}\bpapers?\b",
                question,
            )
        )

    @staticmethod
    def _excluded_intents(question: str) -> set[str]:
        excluded: set[str] = set()
        aliases = {
            "method": ("method", "approach", "procedure", "algorithm"),
            "result": ("result", "results", "finding", "findings"),
            "limitation": ("limitation", "limitations", "weakness", "threat"),
            "dataset": ("dataset", "data", "corpus", "sample"),
            "formula": (
                "formula",
                "formulas",
                "equation",
                "equations",
                "objective",
                "objectives",
            ),
        }
        for canonical, terms in aliases.items():
            for term in terms:
                if re.search(
                    rf"\b(?:not|except|excluding)\s+(?:the\s+)?{re.escape(term)}\b"
                    rf"|\banything\s+but\s+(?:the\s+)?{re.escape(term)}\b",
                    question,
                ):
                    excluded.update(terms)
                    excluded.add(canonical)
        return excluded

    @staticmethod
    def _centrality_score(
        item: dict[str, object],
        *,
        method_question: bool,
    ) -> float:
        """Prefer author-stated contributions over incidental lexical matches."""

        payload = item.get("canonical_payload")
        section = ""
        if isinstance(payload, dict):
            section = str(payload.get("section") or "")
            structure = payload.get("structure")
            if not section and isinstance(structure, dict):
                path = structure.get("section_path")
                if isinstance(path, list):
                    section = " ".join(str(value) for value in path)
        section_lower = section.casefold()
        text_lower = str(item.get("display_text") or "").casefold()
        score = 0.0
        if any(name in section_lower for name in ("abstract", "introduction")):
            score += 4.0
        if any(
            name in section_lower
            for name in ("method", "methodology", "approach", "algorithm")
        ):
            score += 3.0
        if int(item.get("page_start") or 9999) == 1:
            score += 1.0
        if any(
            phrase in text_lower
            for phrase in (
                "we introduce",
                "we propose",
                "we present",
                "our method",
                "the method computes",
                "the proposed",
            )
        ):
            score += 4.0
        if method_question and any(
            word in text_lower
            for word in ("method", "algorithm", "procedure", "we propose")
        ):
            score += 2.0
        if any(
            name in section_lower
            for name in (
                "background",
                "related work",
                "references",
                "bibliography",
            )
        ):
            score -= 6.0
        if str(item.get("object_kind") or "") in {
            "footnote",
            "page_footer",
            "reference",
        }:
            score -= 8.0
        if method_question and str(item.get("object_kind") or "") == "table":
            score -= 4.0
        return score

    def detail(self, evidence_object_id: str) -> dict[str, object]:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT current.*, p.title, e.model_config_version
                FROM current_evidence_objects current
                JOIN papers p ON p.paper_id = current.paper_id
                JOIN extractions e ON e.extraction_id = current.extraction_id
                WHERE current.evidence_object_id = ?
                  AND p.status = 'active'
                  AND p.active_run_id = current.run_id
                """,
                (evidence_object_id,),
            ).fetchone()
        if row is None:
            raise KeyError(evidence_object_id)
        item = self._public_object(row)
        return {
            **item,
            "claim_id": evidence_object_id,
            "span_id": evidence_object_id,
            "claim_text": item["display_text"],
            "quote_text": item["display_text"],
            "verification_status": item["verification_state"],
            "section": item["object_kind"],
        }

    def apply_review_decision(
        self,
        connection: sqlite3.Connection,
        *,
        review_item_id: str,
        decision: str,
        reviewer: str,
        value: dict[str, object],
        created_at: str,
    ) -> None:
        linked = connection.execute(
            """
            SELECT current.* FROM evidence_object_review_links link
            JOIN current_evidence_objects current
              ON current.evidence_object_id = link.evidence_object_id
            WHERE link.review_item_id = ?
            ORDER BY current.evidence_object_id
            """,
            (review_item_id,),
        ).fetchall()
        selected_evidence_object_id = str(
            value.get("evidence_object_id") or ""
        ).strip()
        for row in linked:
            evidence_object_id = str(row["evidence_object_id"])
            if decision in {"accepted", "resolved"}:
                self.append_event(
                    connection,
                    evidence_object_id=evidence_object_id,
                    state="accepted",
                    reason_code="human_review_accepted",
                    policy_version=EVIDENCE_FIDELITY_POLICY,
                    details={"review_item_id": review_item_id, "decision": decision},
                    reviewer=reviewer,
                    created_at=created_at,
                )
            elif decision == "rejected":
                self.append_event(
                    connection,
                    evidence_object_id=evidence_object_id,
                    state="quarantined",
                    reason_code="human_review_rejected",
                    policy_version=EVIDENCE_FIDELITY_POLICY,
                    details={"review_item_id": review_item_id},
                    reviewer=reviewer,
                    created_at=created_at,
                )
            elif decision == "edited":
                if (
                    selected_evidence_object_id
                    and evidence_object_id != selected_evidence_object_id
                ):
                    continue
                self._append_human_correction(
                    connection,
                    row=row,
                    review_item_id=review_item_id,
                    reviewer=reviewer,
                    value=value,
                    created_at=created_at,
                )

    @staticmethod
    def append_event(
        connection: sqlite3.Connection,
        *,
        evidence_object_id: str,
        state: str,
        reason_code: str,
        policy_version: str,
        details: dict[str, object],
        created_at: str | None = None,
        reviewer: str | None = None,
    ) -> None:
        connection.execute(
            """
            INSERT OR IGNORE INTO evidence_object_events (
              evidence_object_event_id, evidence_object_id, state, reason_code,
              policy_version, details_json, reviewer, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_id("evidence_object_event"),
                evidence_object_id,
                state,
                reason_code,
                policy_version,
                canonical_json(details),
                reviewer,
                created_at or utc_now(),
            ),
        )

    def _canonical_region_candidates(
        self,
        connection: sqlite3.Connection,
        parse_id: str,
    ) -> list[EvidenceCandidate]:
        rows = {
            str(row["region_extraction_id"]): row
            for row in connection.execute(
                """
                SELECT re.region_extraction_id, re.source_region_id,
                       re.structured_json, re.display_text, re.content_sha256,
                       re.confidence, re.extraction_status,
                       sr.region_kind, sr.page_start, sr.page_end, sr.bbox_json
                FROM region_extractions re
                JOIN source_regions sr
                  ON sr.source_region_id = re.source_region_id
                WHERE re.parse_id = ? AND re.extraction_status <> 'failed'
                ORDER BY sr.page_start, sr.region_kind, sr.ordinal,
                         re.region_extraction_id
                """,
                (parse_id,),
            )
        }
        paired: set[str] = set()
        selected: set[str] = set()
        review_region_by_extraction: dict[str, str] = {}
        for reconciliation in connection.execute(
            """
            SELECT source_region_id, left_region_extraction_id,
                   right_region_extraction_id, verdict, details_json
            FROM parser_reconciliations WHERE parse_id = ?
            ORDER BY created_at, reconciliation_id
            """,
            (parse_id,),
        ):
            left = str(reconciliation["left_region_extraction_id"])
            right = str(reconciliation["right_region_extraction_id"])
            paired.update((left, right))
            details = self._json(reconciliation["details_json"], {})
            recommendation = str(details.get("recommended_payload") or "specialist")
            chosen = left if recommendation == "structure" else right
            if chosen in rows:
                selected.add(chosen)
                if reconciliation["source_region_id"] is not None:
                    review_region_by_extraction[chosen] = str(
                        reconciliation["source_region_id"]
                    )
        selected.update(set(rows) - paired)

        parsed_table_regions = {
            str(row[0])
            for row in connection.execute(
                """
                SELECT source_region_id FROM parsed_tables
                WHERE parse_id = ? AND source_region_id IS NOT NULL
                """,
                (parse_id,),
            )
        }
        candidates: list[EvidenceCandidate] = []
        for extraction_id in sorted(
            selected,
            key=lambda value: (
                int(rows[value]["page_start"]),
                str(rows[value]["region_kind"]),
                value,
            ),
        ):
            row = rows[extraction_id]
            if (
                row["region_kind"] == "table"
                and str(row["source_region_id"]) in parsed_table_regions
            ):
                continue
            structured = self._json(row["structured_json"], {})
            display_text = str(row["display_text"] or "").strip()
            if not display_text:
                display_text = self._payload_text(structured)
            if not display_text:
                continue
            source_region_id = review_region_by_extraction.get(
                extraction_id, str(row["source_region_id"])
            )
            candidates.append(
                EvidenceCandidate(
                    object_kind=str(row["region_kind"]),
                    source_locator_kind="region_extraction",
                    source_locator_id=extraction_id,
                    display_text=display_text,
                    canonical_payload={
                        "structured": structured,
                        "display_text": row["display_text"],
                        "parser_content_sha256": row["content_sha256"],
                        "confidence": row["confidence"],
                        "extraction_status": row["extraction_status"],
                    },
                    page_start=int(row["page_start"]),
                    page_end=int(row["page_end"]),
                    bbox=self._json(row["bbox_json"], []),
                    source_region_id=source_region_id,
                )
            )
        return candidates

    def _append_human_correction(
        self,
        connection: sqlite3.Connection,
        *,
        row: sqlite3.Row,
        review_item_id: str,
        reviewer: str,
        value: dict[str, object],
        created_at: str,
    ) -> None:
        display_text = str(value.get("display_text") or "").strip()
        canonical_payload = value.get("canonical_payload")
        if not display_text or not isinstance(canonical_payload, dict):
            self.append_event(
                connection,
                evidence_object_id=str(row["evidence_object_id"]),
                state="needs_review",
                reason_code="human_edit_missing_canonical_payload",
                policy_version=EVIDENCE_FIDELITY_POLICY,
                details={"review_item_id": review_item_id},
                reviewer=reviewer,
                created_at=created_at,
            )
            return
        payload_json = canonical_json(canonical_payload)
        content_sha256 = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        correction_id = new_id("evidence_object")
        connection.execute(
            """
            INSERT INTO evidence_objects (
              evidence_object_id, run_id, paper_id, document_version_id,
              extraction_id, parse_id, object_kind, source_locator_kind,
              source_locator_id, source_region_id,
              supersedes_evidence_object_id, display_text,
              canonical_payload_json, content_sha256, page_start, page_end,
              bbox_json, source_authority, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      'human_correction', ?)
            """,
            (
                correction_id,
                row["run_id"],
                row["paper_id"],
                row["document_version_id"],
                row["extraction_id"],
                row["parse_id"],
                row["object_kind"],
                row["source_locator_kind"],
                f"{row['source_locator_id']}:review:{review_item_id}",
                row["source_region_id"],
                row["evidence_object_id"],
                display_text,
                payload_json,
                content_sha256,
                value.get("page_start", row["page_start"]),
                value.get("page_end", row["page_end"]),
                canonical_json(value.get("bbox", json.loads(row["bbox_json"]))),
                created_at,
            ),
        )
        self.append_event(
            connection,
            evidence_object_id=str(row["evidence_object_id"]),
            state="superseded",
            reason_code="human_review_correction_appended",
            policy_version=EVIDENCE_FIDELITY_POLICY,
            details={
                "review_item_id": review_item_id,
                "corrected_evidence_object_id": correction_id,
            },
            reviewer=reviewer,
            created_at=created_at,
        )
        self.append_event(
            connection,
            evidence_object_id=correction_id,
            state="accepted",
            reason_code="human_corrected_source_object",
            policy_version=EVIDENCE_FIDELITY_POLICY,
            details={
                "review_item_id": review_item_id,
                "supersedes_evidence_object_id": row["evidence_object_id"],
            },
            reviewer=reviewer,
            created_at=created_at,
        )

    def _fidelity_decision(
        self, connection: sqlite3.Connection, row: sqlite3.Row
    ) -> tuple[str, str, dict[str, object]]:
        try:
            payload = json.loads(row["canonical_payload_json"])
            bbox = json.loads(row["bbox_json"])
        except (TypeError, json.JSONDecodeError):
            return (
                "quarantined",
                "invalid_canonical_json",
                {"source_locator_id": row["source_locator_id"]},
            )
        expected_hash = hashlib.sha256(
            canonical_json(payload).encode("utf-8")
        ).hexdigest()
        if expected_hash != row["content_sha256"]:
            return (
                "quarantined",
                "canonical_payload_hash_mismatch",
                {"expected_sha256": expected_hash},
            )
        if not str(row["display_text"]).strip():
            return ("quarantined", "empty_display_text", {})
        if not isinstance(bbox, (list, dict)):
            return ("quarantined", "invalid_bbox_shape", {})
        if row["page_start"] is not None:
            page_exists = connection.execute(
                """
                SELECT 1 FROM document_pages
                WHERE parse_id = ? AND page_number = ?
                """,
                (row["parse_id"], row["page_start"]),
            ).fetchone()
            if page_exists is None:
                return (
                    "quarantined",
                    "page_anchor_missing",
                    {"page_start": row["page_start"]},
                )
        if int(row["pending_review_count"]) > 0:
            return (
                "needs_review",
                "linked_parser_review_pending",
                {"pending_review_count": int(row["pending_review_count"])},
            )
        if (
            row["source_locator_kind"] == "region_extraction"
            and payload.get("extraction_status") == "partial"
        ):
            return ("needs_review", "partial_region_extraction", {})
        return (
            "accepted",
            "deterministic_source_fidelity_passed",
            {
                "source_locator_kind": row["source_locator_kind"],
                "source_locator_id": row["source_locator_id"],
                "content_sha256": row["content_sha256"],
            },
        )

    @staticmethod
    def _review_matches(candidate: EvidenceCandidate, review: sqlite3.Row) -> bool:
        if (
            candidate.source_region_id is not None
            and review["source_region_id"] == candidate.source_region_id
        ):
            return True
        if str(review["object_key"]) == candidate.source_locator_id:
            return True
        evidence = EvidenceObjectService._json(review["evidence_json"], {})
        if candidate.source_locator_kind == "chunk":
            ordinals = evidence.get("chunk_ordinals")
            if not isinstance(ordinals, list):
                ordinal = evidence.get("chunk_ordinal")
                ordinals = [ordinal] if ordinal is not None else []
            if candidate.source_ordinal in {
                int(value) for value in ordinals if str(value).isdigit()
            }:
                return True
            if (
                str(review["object_key"]).startswith("grobid-metadata:")
                and str(candidate.canonical_payload.get("section") or "").casefold()
                == "document metadata"
            ):
                return True
        return False

    @staticmethod
    def _parse_id(connection: sqlite3.Connection, extraction_id: str) -> str:
        row = connection.execute(
            "SELECT parse_id FROM extractions WHERE extraction_id = ?",
            (extraction_id,),
        ).fetchone()
        if row is None:
            raise EvidenceFidelityFailure(
                "Evidence objects require a staged extraction."
            )
        return str(row["parse_id"])

    @staticmethod
    def _json(value: Any, default: Any) -> Any:
        if value is None:
            return default
        if isinstance(value, (dict, list)):
            return value
        try:
            return json.loads(value)
        except (TypeError, json.JSONDecodeError):
            return default

    @classmethod
    def _payload_text(cls, payload: object) -> str:
        if isinstance(payload, str):
            return payload.strip()
        if isinstance(payload, dict):
            preferred = (
                "latex",
                "text",
                "content",
                "caption",
                "formula",
                "markdown",
            )
            parts = [
                cls._payload_text(payload[key]) for key in preferred if key in payload
            ]
            text = " ".join(part for part in parts if part)
            return text or canonical_json(payload)
        if isinstance(payload, list):
            return " ".join(
                part for item in payload if (part := cls._payload_text(item))
            )
        return str(payload or "").strip()

    @staticmethod
    def _tokens(value: str) -> set[str]:
        return set(TOKEN_RE.findall(value.casefold()))

    @staticmethod
    def _public_object(row: sqlite3.Row) -> dict[str, object]:
        item = dict(row)
        item["canonical_payload"] = json.loads(item.pop("canonical_payload_json"))
        item["bbox"] = json.loads(item.pop("bbox_json"))
        return EvidencePresentationService.decorate(item)


class I3EvidenceFidelityHandler:
    """Route parser-grounded runs through deterministic fidelity checks."""

    def __init__(
        self,
        database: Database,
        semantic_verification: StepHandler,
    ) -> None:
        self.database = database
        self.semantic_verification = semantic_verification
        self.evidence = EvidenceObjectService(database)

    def __call__(self, claim: RunClaim) -> StepOutcome:
        with self.database.connection() as connection:
            extraction = connection.execute(
                """
                SELECT extraction_id, extraction_mode FROM extractions
                WHERE run_id = ?
                """,
                (claim.run_id,),
            ).fetchone()
        if extraction is None:
            raise EvidenceFidelityFailure("I3 requires a staged extraction.")
        if extraction["extraction_mode"] != "parser_grounded":
            return self.semantic_verification(claim)

        created_at = utc_now()
        with self.database.connection() as connection, connection:
            self.evidence.link_pending_reviews(
                connection,
                extraction_id=str(extraction["extraction_id"]),
                created_at=created_at,
            )
            counts = self.evidence.verify_extraction(
                connection,
                extraction_id=str(extraction["extraction_id"]),
                created_at=created_at,
            )
        if counts["total"] == 0 or counts["accepted"] == 0:
            raise EvidenceFidelityFailure(
                "Parser-grounded I3 requires at least one source-faithful object."
            )
        return StepOutcome(
            next_step="I6_activate",
            target_status="queued",
            artifact_manifest={
                "extraction_id": extraction["extraction_id"],
                "verification_policy": EVIDENCE_FIDELITY_POLICY,
                "model_request_count": 0,
                "evidence_objects": counts,
            },
        )
