from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Literal, Protocol

import httpx
import lancedb
from lancedb.index import FTS
from pydantic import BaseModel, ConfigDict, Field

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, ensure_default_config, utc_now
from verified_rag.evidence_presentation import EvidencePresentationService
from verified_rag.ids import new_id
from verified_rag.model_profiles import (
    adaptive_setting,
    role_max_output_tokens,
)
from verified_rag.providers import (
    ProviderPolicyError,
    model_endpoint,
    normalize_ollama_optional_strings,
    structured_chat_completion,
)
from verified_rag.query_transformation import DeterministicQueryTransformer

TOKEN_RE = re.compile(r"[a-z0-9]+")
RRF_K = 60
CORPUS_RETRIEVAL_POLICY_VERSION = "corpus-hybrid-rrf-v3"
CORPUS_COVERAGE_POLICY_VERSION = "corpus-coverage-manifest-v1"
COVERAGE_MODEL_TOTAL_BUDGET_SECONDS = 40.0
FACTUAL_RECORD_KINDS = {
    "claim",
    "verified_claim",
    "verified_summary",
    "table_cell",
    "study_attribute",
    "evidence_object",
}
RELEVANCE_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "about",
    "argument",
    "be",
    "by",
    "central",
    "does",
    "for",
    "framework",
    "from",
    "how",
    "in",
    "is",
    "it",
    "measure",
    "measured",
    "method",
    "of",
    "on",
    "paper",
    "report",
    "reports",
    "result",
    "results",
    "say",
    "technique",
    "the",
    "to",
    "used",
    "what",
    "which",
    "with",
}


class CorpusIndexError(RuntimeError):
    pass


class CorpusIndexUnavailable(CorpusIndexError):
    pass


class CoverageCheckError(RuntimeError):
    pass


class CoverageCheckUnavailable(CoverageCheckError):
    pass


class CoverageCheckInvalidResponse(CoverageCheckError):
    pass


class EmbeddingProvider(Protocol):
    @property
    def model_name(self) -> str: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class RelevanceDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_key: str
    relevant: bool
    confidence: Literal["low", "medium", "high"]
    reason: str = Field(min_length=1, max_length=240)


class RelevanceDecisionBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decisions: list[RelevanceDecision]


class RelevanceProvider(Protocol):
    @property
    def model_name(self) -> str: ...

    def judge(
        self,
        *,
        question: str,
        candidates: list[dict[str, object]],
    ) -> list[dict[str, object]]: ...


class DeterministicRelevanceProvider:
    """Fast, auditable relevance gate over the already-ranked retrieval union."""

    model_name = "deterministic-title-evidence-v1"

    def judge(
        self,
        *,
        question: str,
        candidates: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        question_tokens = _tokens(question) - RELEVANCE_STOPWORDS
        corpus_scope_question = bool(
            re.search(
                r"\b(?:these|the|all)\s+papers?\b"
                r"|\bacross\b.{0,80}\bpapers?\b"
                r"|\bpapers?\b.{0,80}\b(?:differ|difference|differences|compare)\b"
                r"|\b(?:compare|comparison|contrast)\b.{0,80}\bpapers?\b",
                question.casefold(),
            )
        )
        decisions: list[dict[str, object]] = []
        for candidate in candidates:
            title_tokens = _tokens(str(candidate.get("title") or ""))
            evidence_tokens: set[str] = set()
            factual_evidence_count = 0
            for item in candidate.get("evidence", []):
                evidence_tokens.update(_tokens(str(item.get("text") or "")))
                factual = (
                    bool(item["factual"])
                    if "factual" in item
                    else item.get("evidence_role") == "factual"
                )
                if factual:
                    factual_evidence_count += 1
            title_overlap = question_tokens & title_tokens
            evidence_overlap = question_tokens & evidence_tokens
            relevant = bool(
                factual_evidence_count
                and (corpus_scope_question or title_overlap or evidence_overlap)
            )
            if corpus_scope_question and factual_evidence_count:
                confidence: Literal["low", "medium", "high"] = "high"
                reason = (
                    "The question explicitly scopes the active papers, and this "
                    "candidate has retrieved factual source evidence."
                )
            elif title_overlap:
                confidence = "high"
                reason = (
                    "The question names terms in the paper title and factual "
                    "source evidence was retrieved."
                )
            elif evidence_overlap:
                confidence = "medium"
                reason = (
                    "A substantive question term occurs in retrieved factual "
                    "source evidence."
                )
            else:
                confidence = "high"
                reason = (
                    "Retrieved factual source evidence lacks a substantive "
                    "title or question-term match."
                )
            decisions.append(
                {
                    "paper_id": candidate["paper_id"],
                    "relevant": relevant,
                    "confidence": confidence,
                    "reason": reason,
                }
            )
        return decisions


class OpenAICompatibleEmbeddingProvider:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._transport = transport

    @property
    def model_name(self) -> str:
        return model_endpoint(self.settings, "embedding").model

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if self.model_name == "unconfigured":
            raise CorpusIndexError(
                "Configure VRAG_EMBEDDING_MODEL before building the corpus index"
            )
        vectors: list[list[float]] = []
        try:
            provider = model_endpoint(self.settings, "embedding")
        except ProviderPolicyError as exc:
            raise CorpusIndexError(str(exc)) from exc
        endpoint = f"{provider.base_url}/embeddings"
        with httpx.Client(
            timeout=self.settings.llm_timeout_seconds,
            transport=self._transport,
            headers=provider.headers,
        ) as client:
            for start in range(0, len(texts), self.settings.embedding_batch_size):
                batch = texts[start : start + self.settings.embedding_batch_size]
                response = client.post(
                    endpoint, json={"model": self.model_name, "input": batch}
                )
                response.raise_for_status()
                payload = response.json()
                items = sorted(
                    payload.get("data", []), key=lambda item: int(item["index"])
                )
                if len(items) != len(batch):
                    raise CorpusIndexError(
                        "The embedding endpoint returned an incomplete batch"
                    )
                vectors.extend([list(map(float, item["embedding"])) for item in items])
        dimensions = {len(vector) for vector in vectors}
        if not vectors or dimensions == {0} or len(dimensions) != 1:
            raise CorpusIndexError(
                "Embedding vectors must be non-empty and have one dimension"
            )
        return vectors


class OpenAICompatibleRelevanceProvider:
    """Cheap paper-level relevance judgment over the broad retrieval union."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._transport = transport

    @property
    def model_name(self) -> str:
        return model_endpoint(self.settings, "coverage").model

    def judge(
        self,
        *,
        question: str,
        candidates: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        if not candidates:
            return []
        if self.model_name == "unconfigured":
            raise CoverageCheckUnavailable(
                "Configure VRAG_COVERAGE_MODEL or VRAG_ANSWER_MODEL before checking coverage"
            )
        decisions: list[dict[str, object]] = []
        batch_size = adaptive_setting(self.settings, "coverage_batch_size")
        batch_count = max(1, (len(candidates) + batch_size - 1) // batch_size)
        batch_timeout = COVERAGE_MODEL_TOTAL_BUDGET_SECONDS / batch_count
        for start in range(0, len(candidates), batch_size):
            decisions.extend(
                self._judge_batch(
                    question,
                    candidates[start : start + batch_size],
                    timeout_seconds=batch_timeout,
                )
            )
        return decisions

    def _judge_batch(
        self,
        question: str,
        candidates: list[dict[str, object]],
        *,
        timeout_seconds: float,
    ) -> list[dict[str, object]]:
        aliases = [f"candidate-{index}" for index in range(1, len(candidates) + 1)]
        aliased = []
        for alias, candidate in zip(aliases, candidates, strict=True):
            evidence_items = list(candidate.get("evidence", []))
            per_evidence_chars = max(
                100,
                self.settings.coverage_evidence_chars // max(len(evidence_items), 1),
            )
            aliased.append(
                {
                    "candidate_key": alias,
                    "title": candidate["title"],
                    "retrieval_channels": [
                        channel["channel"] for channel in candidate.get("channels", [])
                    ],
                    "nominated_source_text": [
                        {
                            "kind": evidence["record_kind"],
                            "page": evidence.get("page_start"),
                            "text": str(evidence["text"])[:per_evidence_chars],
                        }
                        for evidence in evidence_items
                    ],
                }
            )
        schema = RelevanceDecisionBatch.model_json_schema()
        schema["$defs"]["RelevanceDecision"]["properties"]["candidate_key"]["enum"] = (
            aliases
        )
        prompt = (
            "Judge whether every candidate paper is substantively relevant to the research "
            "question using only its supplied title and nominated source text. A paper is relevant "
            "when its source text could materially help answer the question; shared vocabulary "
            "alone is not enough. Mark it irrelevant when the supplied material concerns a "
            "different subject or is too weak to establish relevance. Navigation summaries may "
            "nominate a paper but are not factual evidence. Return exactly one concise decision "
            "for every candidate_key and do not answer the research question.\n"
            + canonical_json({"question": question, "candidates": aliased})
        )
        try:
            provider = model_endpoint(self.settings, "coverage")
        except ProviderPolicyError as exc:
            raise CoverageCheckUnavailable(str(exc)) from exc
        try:
            bounded_settings = self.settings.model_copy(
                update={
                    "llm_timeout_seconds": min(
                        float(self.settings.llm_timeout_seconds),
                        timeout_seconds,
                    )
                }
            )
            completion = structured_chat_completion(
                settings=bounded_settings,
                endpoint=provider,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You are a conservative literature-retrieval relevance judge. "
                            "Use only supplied source material and never rely on outside knowledge."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                response_schema=schema,
                schema_name="paper_relevance_decisions",
                max_output_tokens=role_max_output_tokens(bounded_settings, "coverage"),
                transport=self._transport,
                timeout_seconds=bounded_settings.llm_timeout_seconds,
            )
            envelope = completion.envelope
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise CoverageCheckUnavailable(
                f"Coverage model is unreachable: {exc}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise CoverageCheckUnavailable(
                f"Coverage model returned HTTP {exc.response.status_code}"
            ) from exc
        try:
            content = envelope["choices"][0]["message"]["content"]
            if content is None or (isinstance(content, str) and not content.strip()):
                raise CoverageCheckInvalidResponse(
                    "Coverage model returned no final payload "
                    f"(finish_reason={envelope['choices'][0].get('finish_reason')}, "
                    f"usage={envelope.get('usage')})."
                )
            payload = json.loads(content) if isinstance(content, str) else content
            if completion.protocol == "ollama_native_chat":
                payload = normalize_ollama_optional_strings(payload)
            decisions = RelevanceDecisionBatch.model_validate(payload).decisions
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise CoverageCheckInvalidResponse(
                f"Coverage model returned an invalid decision batch: {exc}"
            ) from exc
        returned = [decision.candidate_key for decision in decisions]
        if len(returned) != len(aliases) or set(returned) != set(aliases):
            raise CoverageCheckInvalidResponse(
                "Coverage model must return exactly one decision for every candidate"
            )
        by_alias = {decision.candidate_key: decision for decision in decisions}
        return [
            {
                "paper_id": candidate["paper_id"],
                "relevant": by_alias[alias].relevant,
                "confidence": by_alias[alias].confidence,
                "reason": by_alias[alias].reason,
            }
            for alias, candidate in zip(aliases, candidates, strict=True)
        ]


def _tokens(value: str) -> set[str]:
    return set(TOKEN_RE.findall(value.casefold()))


def _manifest_with_hash(payload: dict[str, object]) -> dict[str, object]:
    return {
        **payload,
        "manifest_sha256": hashlib.sha256(
            canonical_json(payload).encode("utf-8")
        ).hexdigest(),
    }


class CorpusIndexBuilder:
    """Build a staged LanceDB corpus generation and activate it in SQLite."""

    def __init__(
        self,
        database: Database,
        settings: Settings,
        embeddings: EmbeddingProvider,
    ) -> None:
        self.database = database
        self.settings = settings
        self.embeddings = embeddings

    def build(self) -> dict[str, object]:
        generation_id = new_id("corpus_index_generation")
        created_at = utc_now()
        with self.database.connection() as connection, connection:
            EvidencePresentationService().sync_active(connection)
            config_version = ensure_default_config(connection, self.settings)
            chunks = [dict(row) for row in connection.execute(self._chunk_query())]
            summaries = [dict(row) for row in connection.execute(self._summary_query())]
            source_records = [
                dict(row) for row in connection.execute(self._source_query())
            ]
            evidence_records = [
                dict(row) for row in connection.execute(self._evidence_query())
            ]
            active_run_ids = sorted(
                row["active_run_id"]
                for row in connection.execute(
                    "SELECT active_run_id FROM papers WHERE status = 'active' ORDER BY paper_id"
                )
            )
        if not chunks or not summaries or not active_run_ids:
            raise CorpusIndexError(
                "At least one active parsed paper is required to build retrieval"
            )

        relative_uri = f"index/corpus/generations/{generation_id}"
        absolute_uri = self.settings.data_dir.resolve() / Path(relative_uri)
        staged_manifest = {
            "format": "verified-rag-corpus-index-v1",
            "backend": "lancedb",
            "active_run_ids": active_run_ids,
            "chunk_count": len(chunks),
            "summary_count": len(summaries),
            "source_record_count": len(source_records),
            "evidence_record_count": len(evidence_records),
        }
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                INSERT INTO corpus_index_generations (
                  corpus_index_generation_id, backend, index_uri, embedding_model,
                  embedding_dimension, config_version, status, manifest_json, created_at
                ) VALUES (?, 'lancedb', ?, ?, 1, ?, 'staged', ?, ?)
                """,
                (
                    generation_id,
                    relative_uri,
                    self.embeddings.model_name,
                    config_version,
                    canonical_json(staged_manifest),
                    created_at,
                ),
            )

        try:
            texts = [
                str(item["text"])
                for item in chunks + summaries + source_records + evidence_records
            ]
            vectors = self.embeddings.embed(texts)
            dimension = len(vectors[0])
            chunk_vectors = vectors[: len(chunks)]
            summary_vectors = vectors[len(chunks) : len(chunks) + len(summaries)]
            source_start = len(chunks) + len(summaries)
            source_vectors = vectors[source_start : source_start + len(source_records)]
            evidence_vectors = vectors[source_start + len(source_records) :]
            for item, vector in zip(chunks, chunk_vectors, strict=True):
                item["vector"] = vector
            for item, vector in zip(summaries, summary_vectors, strict=True):
                item["vector"] = vector
            for item, vector in zip(source_records, source_vectors, strict=True):
                item["vector"] = vector
            for item, vector in zip(evidence_records, evidence_vectors, strict=True):
                item["vector"] = vector

            db = lancedb.connect(str(absolute_uri))
            chunk_table = db.create_table("chunks", data=chunks, mode="overwrite")
            summary_table = db.create_table(
                "summaries", data=summaries, mode="overwrite"
            )
            source_table = (
                db.create_table("sources", data=source_records, mode="overwrite")
                if source_records
                else None
            )
            evidence_table = (
                db.create_table("evidence", data=evidence_records, mode="overwrite")
                if evidence_records
                else None
            )
            chunk_table.create_index("text", config=FTS(), replace=True)
            summary_table.create_index("text", config=FTS(), replace=True)
            if source_table is not None:
                source_table.create_index("text", config=FTS(), replace=True)
            if evidence_table is not None:
                evidence_table.create_index("text", config=FTS(), replace=True)
            if (
                chunk_table.count_rows() != len(chunks)
                or summary_table.count_rows() != len(summaries)
                or (
                    source_table is not None
                    and source_table.count_rows() != len(source_records)
                )
                or (
                    evidence_table is not None
                    and evidence_table.count_rows() != len(evidence_records)
                )
            ):
                raise CorpusIndexError(
                    "The staged corpus index failed its row-count check"
                )

            manifest = {
                **staged_manifest,
                "embedding_model": self.embeddings.model_name,
                "embedding_dimension": dimension,
                "record_ids_sha256": hashlib.sha256(
                    canonical_json(
                        sorted(
                            [
                                str(item["record_id"])
                                for item in chunks
                                + summaries
                                + source_records
                                + evidence_records
                            ]
                        )
                    ).encode("utf-8")
                ).hexdigest(),
            }
            activated_at = utc_now()
            with self.database.connection() as connection, connection:
                connection.execute(
                    "UPDATE corpus_index_generations SET status = 'abandoned' WHERE status = 'active'"
                )
                activated = connection.execute(
                    """
                    UPDATE corpus_index_generations
                    SET status = 'active', embedding_dimension = ?, manifest_json = ?,
                        activated_at = ?
                    WHERE corpus_index_generation_id = ? AND status = 'staged'
                    """,
                    (dimension, canonical_json(manifest), activated_at, generation_id),
                ).rowcount
                if activated != 1:
                    raise CorpusIndexError(
                        "The staged corpus index was invalidated before activation"
                    )
                connection.execute(
                    """
                    UPDATE retrieval_refresh_queue
                    SET status = 'completed', corpus_index_generation_id = ?,
                        error_message = NULL, updated_at = ?
                    WHERE status IN ('pending','running')
                    """,
                    (generation_id, activated_at),
                )
            return {
                "corpus_index_generation_id": generation_id,
                "backend": "lancedb",
                "index_uri": relative_uri,
                **manifest,
            }
        except Exception as exc:
            with self.database.connection() as connection, connection:
                connection.execute(
                    """
                    UPDATE corpus_index_generations
                    SET status = 'failed', error_message = ?
                    WHERE corpus_index_generation_id = ? AND status = 'staged'
                    """,
                    (str(exc), generation_id),
                )
                connection.execute(
                    """
                    UPDATE retrieval_refresh_queue
                    SET status = 'failed', error_message = ?, updated_at = ?
                    WHERE status IN ('pending','running')
                    """,
                    (str(exc), utc_now()),
                )
            if isinstance(exc, CorpusIndexError):
                raise
            raise CorpusIndexError(f"Corpus index build failed: {exc}") from exc

    @staticmethod
    def _chunk_query() -> str:
        return """
        SELECT dc.chunk_id AS record_id, 'chunk' AS record_kind,
               p.active_run_id AS run_id, p.paper_id, p.title,
               e.document_version_id, e.extraction_id, dc.chunk_id,
               NULL AS span_id, dc.section, dc.page_start, dc.page_end,
               (p.title || '\n' || coalesce(dc.section, '') || '\n' || dc.text_content) AS text
        FROM papers p
        JOIN extractions e ON e.paper_id = p.paper_id AND e.is_current = 1
        JOIN document_chunks dc ON dc.parse_id = e.parse_id
        WHERE p.status = 'active' AND p.active_run_id = e.run_id
        ORDER BY p.paper_id, dc.ordinal
        """

    @staticmethod
    def _summary_query() -> str:
        return """
        SELECT rr.retrieval_record_id AS record_id,
               rr.record_kind,
               rr.run_id, rr.paper_id AS paper_id, p.title,
               rr.document_version_id, rr.extraction_id, NULL AS chunk_id,
               rr.span_id, NULL AS section, NULL AS page_start, NULL AS page_end,
               rr.text_content AS text, rr.verification_status, rr.rank_weight,
               rr.metadata_json
        FROM retrieval_records rr
        JOIN papers p ON p.paper_id = rr.paper_id
        WHERE rr.status = 'active'
          AND rr.record_kind IN ('verified_summary','navigation_summary')
          AND p.status = 'active' AND p.active_run_id = rr.run_id
        UNION ALL
        SELECT ('summary:' || e.extraction_id) AS record_id,
               'navigation_summary' AS record_kind,
               p.active_run_id AS run_id, p.paper_id AS paper_id, p.title,
               e.document_version_id, e.extraction_id, NULL AS chunk_id,
               NULL AS span_id, NULL AS section, NULL AS page_start, NULL AS page_end,
               (p.title || '\n' || coalesce(p.abstract_text, '') || '\n' ||
                coalesce(e.navigation_summary, '')) AS text,
               'unverified' AS verification_status, 0.4 AS rank_weight,
               '{"legacy_fallback":true}' AS metadata_json
        FROM papers p
        JOIN extractions e ON e.paper_id = p.paper_id AND e.is_current = 1
        WHERE p.status = 'active' AND p.active_run_id = e.run_id
          AND NOT EXISTS (
            SELECT 1 FROM retrieval_records rr
            WHERE rr.paper_id = p.paper_id AND rr.status = 'active'
              AND rr.record_kind IN ('verified_summary','navigation_summary')
          )
        ORDER BY 4, 2
        """

    @staticmethod
    def _source_query() -> str:
        return """
        SELECT eo.evidence_object_id AS record_id,
               'evidence_object' AS record_kind,
               p.active_run_id AS run_id, p.paper_id, p.title,
               eo.document_version_id, eo.extraction_id,
               CASE WHEN eo.source_locator_kind = 'chunk'
                    THEN eo.source_locator_id ELSE NULL END AS chunk_id,
               NULL AS span_id, eo.object_kind AS section,
               eo.page_start, eo.page_end,
               (p.title || '\n' || eo.object_kind || '\n' ||
                eo.display_text) AS text,
               CASE WHEN eo.source_authority = 'human_correction'
                    THEN 'human_reviewed' ELSE 'source_faithful' END
                 AS verification_status,
               CASE eo.object_kind
                 WHEN 'prose' THEN 1.0
                 WHEN 'algorithm' THEN 1.0
                 WHEN 'table' THEN 0.95
                 WHEN 'formula' THEN 0.9
                 ELSE 0.8
               END AS rank_weight,
               json_object(
                 'source_authority', eo.source_authority,
                 'source_kind', eo.object_kind,
                 'evidence_object_id', eo.evidence_object_id,
                 'source_locator_kind', eo.source_locator_kind,
                 'source_locator_id', eo.source_locator_id,
                 'content_sha256', eo.content_sha256,
                 'page_start', eo.page_start,
                 'page_end', eo.page_end
               ) AS metadata_json
        FROM papers p
        JOIN current_evidence_objects eo
          ON eo.paper_id = p.paper_id AND eo.run_id = p.active_run_id
        JOIN evidence_navigation_metadata navigation
          ON navigation.evidence_object_id = eo.evidence_object_id
        WHERE p.status = 'active' AND p.active_run_id = eo.run_id
          AND eo.verification_state = 'accepted'
          AND navigation.answer_eligibility = 'answer_eligible'
        UNION ALL
        SELECT ('parser-table:' || pt.table_id) AS record_id,
               'parser_table' AS record_kind,
               p.active_run_id AS run_id, p.paper_id, p.title,
               e.document_version_id, e.extraction_id, NULL AS chunk_id,
               NULL AS span_id, pt.caption AS section,
               pt.page_start, pt.page_end,
               (p.title || '\n' || coalesce(pt.caption, '') || '\n' ||
                coalesce(pt.linearized_text, '')) AS text,
               'parser_grounded' AS verification_status,
               0.9 AS rank_weight,
               json_object(
                 'source_authority', 'immutable_i1_parse',
                 'source_kind', 'table',
                 'table_id', pt.table_id,
                 'page_start', pt.page_start,
                 'page_end', pt.page_end
               ) AS metadata_json
        FROM papers p
        JOIN extractions e ON e.paper_id = p.paper_id AND e.is_current = 1
        JOIN parsed_tables pt ON pt.parse_id = e.parse_id
        WHERE p.status = 'active' AND p.active_run_id = e.run_id
          AND pt.extraction_status = 'structured'
          AND length(trim(coalesce(pt.linearized_text, ''))) > 0
          AND NOT EXISTS (
            SELECT 1 FROM evidence_objects existing
            WHERE existing.extraction_id = e.extraction_id
          )
        ORDER BY 4, 2, 1
        """

    @staticmethod
    def _evidence_query() -> str:
        return """
        SELECT rr.retrieval_record_id AS record_id,
               rr.record_kind, rr.run_id, rr.paper_id, p.title,
               rr.document_version_id, rr.extraction_id,
               NULL AS chunk_id, rr.span_id,
               json_extract(rr.metadata_json, '$.section') AS section,
               json_extract(rr.metadata_json, '$.page_start') AS page_start,
               json_extract(rr.metadata_json, '$.page_end') AS page_end,
               rr.text_content AS text, rr.verification_status,
               rr.rank_weight, rr.metadata_json
        FROM retrieval_records rr
        JOIN papers p ON p.paper_id = rr.paper_id
        WHERE rr.status = 'active'
          AND rr.record_kind IN (
            'verified_claim','table_cell','study_attribute'
          )
          AND p.status = 'active' AND p.active_run_id = rr.run_id
        ORDER BY rr.paper_id, rr.record_kind, rr.source_id
        """


class CorpusRetrievalService:
    """Query active LanceDB generation through independent channels and fuse by paper."""

    def __init__(
        self,
        database: Database,
        settings: Settings,
        embeddings: EmbeddingProvider,
    ) -> None:
        self.database = database
        self.settings = settings
        self.embeddings = embeddings
        self.query_transformer = DeterministicQueryTransformer()

    def search(self, question: str, *, limit: int = 10) -> dict[str, object]:
        query = question.strip()
        if not query:
            raise ValueError("A retrieval question is required")
        generation, active_run_map = self._active_state()
        active_runs = set(active_run_map.values())
        active_paper_count = len(active_run_map)
        generation_manifest = self._json(generation["manifest_json"])
        generation_runs = set(generation_manifest.get("active_run_ids", []))
        if generation_runs != active_runs:
            raise CorpusIndexUnavailable(
                "The active corpus index is stale for the current active paper runs; "
                "rebuild it before searching"
            )
        if generation["embedding_model"] != self.embeddings.model_name:
            raise CorpusIndexUnavailable(
                "The active corpus index uses a different embedding model; rebuild it first"
            )
        db = lancedb.connect(
            str(self.settings.data_dir.resolve() / generation["index_uri"])
        )
        channel_limit = max(limit * 4, 20)
        transformations = self.query_transformer.transform(query)
        query_forms = [
            ("original", query),
            *[
                (transformation.transformation_id, transformation.query)
                for transformation in transformations
            ],
        ]
        vectors = self.embeddings.embed([text for _query_id, text in query_forms])
        chunk_table = db.open_table("chunks")
        summary_table = db.open_table("summaries")
        try:
            source_table = db.open_table("sources")
        except (KeyError, ValueError):
            source_table = None
        try:
            evidence_table = db.open_table("evidence")
        except (KeyError, ValueError):
            evidence_table = None
        channels: dict[str, list[dict[str, object]]] = {}
        for (query_id, query_text), vector in zip(query_forms, vectors, strict=True):
            prefix = "" if query_id == "original" else f"{query_id}::"
            channels[f"{prefix}chunk_lexical"] = self._lance_search(
                chunk_table, query_text, "fts", active_runs, channel_limit
            )
            channels[f"{prefix}chunk_dense"] = self._lance_search(
                chunk_table, vector, "vector", active_runs, channel_limit
            )
            channels[f"{prefix}summary_lexical"] = self._lance_search(
                summary_table, query_text, "fts", active_runs, channel_limit
            )
            channels[f"{prefix}summary_dense"] = self._lance_search(
                summary_table, vector, "vector", active_runs, channel_limit
            )
            channels[f"{prefix}structured_claim"] = self._structured_claim_search(
                query_text, channel_limit
            )
            if source_table is not None:
                channels[f"{prefix}source_lexical"] = self._lance_search(
                    source_table, query_text, "fts", active_runs, channel_limit
                )
                channels[f"{prefix}source_dense"] = self._lance_search(
                    source_table, vector, "vector", active_runs, channel_limit
                )
            if evidence_table is not None:
                channels[f"{prefix}verified_evidence_lexical"] = self._lance_search(
                    evidence_table, query_text, "fts", active_runs, channel_limit
                )
                channels[f"{prefix}verified_evidence_dense"] = self._lance_search(
                    evidence_table, vector, "vector", active_runs, channel_limit
                )
        candidates = self._fuse_by_paper(channels, limit)
        transformation_manifests = [
            transformation.as_manifest() for transformation in transformations
        ]
        query_form_nominations = {
            query_id: sorted(
                {
                    str(item["paper_id"])
                    for channel, items in channels.items()
                    if (
                        query_id == "original"
                        and "::" not in channel
                        or channel.startswith(f"{query_id}::")
                    )
                    for item in items
                }
            )
            for query_id, _query_text in query_forms
        }
        retrieval_manifest = _manifest_with_hash(
            {
                "format": "verified-rag-retrieval-manifest-v1",
                "policy_version": CORPUS_RETRIEVAL_POLICY_VERSION,
                "corpus_index_generation_id": generation["corpus_index_generation_id"],
                "corpus_index_manifest_sha256": hashlib.sha256(
                    canonical_json(generation_manifest).encode("utf-8")
                ).hexdigest(),
                "embedding_model": generation["embedding_model"],
                "question_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
                "query_transformation": {
                    "policy_version": self.query_transformer.policy_version,
                    "original_question_preserved": True,
                    "max_transformations": 3,
                    "transformations": transformation_manifests,
                    "paper_nominations_by_query": query_form_nominations,
                    "off_device_request_count": 0,
                },
                "requested_limit": limit,
                "channel_limit": channel_limit,
                "rrf_k": RRF_K,
                "active_runs": [
                    {"paper_id": paper_id, "run_id": run_id}
                    for paper_id, run_id in active_run_map.items()
                ],
                "channels": {
                    name: len(items) for name, items in sorted(channels.items())
                },
                "candidate_order": [
                    {
                        "paper_id": candidate["paper_id"],
                        "active_run_id": candidate["active_run_id"],
                        "channels": candidate["channels"],
                        "evidence": [
                            {
                                "record_id": evidence["record_id"],
                                "record_kind": evidence["record_kind"],
                                "evidence_role": evidence["evidence_role"],
                                "channel": evidence["channel"],
                            }
                            for evidence in candidate["evidence"]
                        ],
                    }
                    for candidate in candidates
                ],
            }
        )
        return {
            "strategy": "corpus_hybrid_rrf_v1",
            "policy_version": CORPUS_RETRIEVAL_POLICY_VERSION,
            "corpus_index_generation_id": generation["corpus_index_generation_id"],
            "embedding_model": generation["embedding_model"],
            "active_corpus_papers": active_paper_count,
            "generation_current": True,
            "channels": {name: len(items) for name, items in channels.items()},
            "query_transformation": {
                "policy_version": self.query_transformer.policy_version,
                "original_question": query,
                "transformations": transformation_manifests,
                "paper_nominations_by_query": query_form_nominations,
                "original_question_preserved_for_synthesis": True,
                "off_device_request_count": 0,
            },
            "candidates": candidates,
            "retrieval_manifest": retrieval_manifest,
        }

    def _active_state(self):
        with self.database.connection() as connection:
            generation = connection.execute(
                """
                SELECT * FROM corpus_index_generations
                WHERE status = 'active' ORDER BY activated_at DESC LIMIT 1
                """
            ).fetchone()
            active_rows = connection.execute(
                """
                SELECT paper_id, active_run_id FROM papers
                WHERE status = 'active' ORDER BY paper_id
                """
            ).fetchall()
        if generation is None:
            raise CorpusIndexUnavailable(
                "Build the Phase 2 corpus index before searching"
            )
        return dict(generation), {
            str(row["paper_id"]): str(row["active_run_id"]) for row in active_rows
        }

    @staticmethod
    def _lance_search(table, query, query_type, active_runs: set[str], limit: int):
        builder = table.search(
            query,
            query_type=query_type,
            **({"fts_columns": "text"} if query_type == "fts" else {}),
        ).limit(limit)
        return [
            item for item in builder.to_list() if str(item.get("run_id")) in active_runs
        ]

    def _structured_claim_search(self, question: str, limit: int):
        question_tokens = _tokens(question)
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT c.claim_id AS record_id, 'claim' AS record_kind,
                       p.active_run_id AS run_id, p.paper_id, p.title,
                       c.extraction_id, e.document_version_id, NULL AS chunk_id,
                       s.span_id, s.section, s.page_start, s.page_end,
                       c.claim_text AS text
                FROM papers p
                JOIN extractions e ON e.paper_id = p.paper_id AND e.is_current = 1
                JOIN claims c ON c.extraction_id = e.extraction_id
                JOIN claim_evidence ce ON ce.claim_id = c.claim_id
                JOIN evidence_spans s ON s.span_id = ce.span_id
                WHERE p.status = 'active' AND p.active_run_id = e.run_id
                  AND c.verification_status IN ('verified','qualified')
                ORDER BY p.paper_id, c.claim_id, s.span_id
                """
            ).fetchall()
        scored = []
        for row in rows:
            item = dict(row)
            overlap = len(question_tokens & _tokens(str(item["text"])))
            if overlap:
                item["_structured_score"] = overlap
                scored.append(item)
        scored.sort(
            key=lambda item: (-int(item["_structured_score"]), str(item["record_id"]))
        )
        return scored[:limit]

    @staticmethod
    def _fuse_by_paper(channels, limit: int):
        papers: dict[str, dict[str, object]] = {}
        for channel, items in channels.items():
            seen_papers: set[str] = set()
            for rank, item in enumerate(items, start=1):
                paper_id = str(item["paper_id"])
                if paper_id in seen_papers:
                    continue
                seen_papers.add(paper_id)
                candidate = papers.setdefault(
                    paper_id,
                    {
                        "paper_id": paper_id,
                        "active_run_id": str(item["run_id"]),
                        "title": item["title"],
                        "rrf_score": 0.0,
                        "channels": [],
                        "evidence": [],
                    },
                )
                weight = float(item.get("rank_weight") or 1.0)
                candidate["rrf_score"] = float(candidate["rrf_score"]) + weight / (
                    RRF_K + rank
                )
                candidate["channels"].append({"channel": channel, "rank": rank})
                if len(candidate["evidence"]) < 12:
                    verification_status = item.get("verification_status")
                    record_kind = str(item["record_kind"])
                    factual = record_kind in FACTUAL_RECORD_KINDS and (
                        verification_status
                        in {
                            "verified",
                            "qualified",
                            "source_faithful",
                            "human_reviewed",
                        }
                        or channel == "structured_claim"
                    )
                    candidate["evidence"].append(
                        {
                            "record_id": item["record_id"],
                            "record_kind": record_kind,
                            "text": item["text"],
                            "page_start": item.get("page_start"),
                            "span_id": item.get("span_id"),
                            "channel": channel,
                            "verification_status": verification_status,
                            "evidence_role": (
                                "factual" if factual else "nomination_only"
                            ),
                            "metadata": (
                                json.loads(item["metadata_json"])
                                if item.get("metadata_json")
                                else None
                            ),
                        }
                    )
        ranked = sorted(
            papers.values(),
            key=lambda item: (-float(item["rrf_score"]), str(item["paper_id"])),
        )
        for item in ranked:
            item["rrf_score"] = round(float(item["rrf_score"]), 8)
        return ranked[:limit]

    @staticmethod
    def _json(value: str) -> dict[str, object]:
        return json.loads(value)


class CorpusCoverageService:
    """Distinguish broad retrieval candidates from papers judged relevant."""

    def __init__(
        self,
        retrieval: CorpusRetrievalService,
        settings: Settings,
        relevance: RelevanceProvider,
    ) -> None:
        self.retrieval = retrieval
        self.settings = settings
        self.relevance = relevance

    def check(
        self,
        question: str,
        *,
        candidate_limit: int | None = None,
        selection_limit: int | None = None,
    ) -> dict[str, object]:
        broad_limit = candidate_limit or self.settings.coverage_candidate_limit
        budget = selection_limit or self.settings.coverage_synthesis_limit
        retrieval = self.retrieval.search(question, limit=broad_limit)
        candidates = list(retrieval["candidates"])
        decisions = self.relevance.judge(question=question, candidates=candidates)
        if len(decisions) != len(candidates):
            raise CoverageCheckInvalidResponse(
                "Coverage provider returned a different number of decisions than candidates"
            )
        decision_paper_ids = [str(decision["paper_id"]) for decision in decisions]
        if len(set(decision_paper_ids)) != len(decision_paper_ids):
            raise CoverageCheckInvalidResponse(
                "Coverage provider returned duplicate decisions for a candidate paper"
            )
        by_paper = {str(decision["paper_id"]): decision for decision in decisions}
        if set(by_paper) != {str(candidate["paper_id"]) for candidate in candidates}:
            raise CoverageCheckInvalidResponse(
                "Coverage provider decisions did not match the retrieved candidate papers"
            )
        judged = [
            {**candidate, "relevance": by_paper[str(candidate["paper_id"])]}
            for candidate in candidates
        ]
        relevant = [
            candidate for candidate in judged if candidate["relevance"]["relevant"]
        ]
        selected = relevant[:budget]
        unsynthesized = relevant[budget:]
        channel_names = sorted(
            {
                str(channel["channel"])
                for candidate in relevant
                for channel in candidate["channels"]
            }
        )
        if unsynthesized:
            coverage_status = "incomplete_selection_budget"
            synthesis_eligible = False
            abstention_reason = (
                "Relevant papers exceeded the synthesis selection budget; "
                "increase the budget before producing a corpus answer."
            )
        elif not relevant:
            coverage_status = "no_relevant_papers"
            synthesis_eligible = False
            abstention_reason = (
                "No retrieved active paper was judged substantively relevant."
            )
        else:
            coverage_status = "complete"
            synthesis_eligible = True
            abstention_reason = None
        coverage_manifest = _manifest_with_hash(
            {
                "format": "verified-rag-coverage-manifest-v1",
                "policy_version": CORPUS_COVERAGE_POLICY_VERSION,
                "retrieval_manifest_sha256": retrieval["retrieval_manifest"][
                    "manifest_sha256"
                ],
                "corpus_index_generation_id": retrieval["corpus_index_generation_id"],
                "relevance_model": self.relevance.model_name,
                "candidate_limit": broad_limit,
                "selection_limit": budget,
                "coverage_status": coverage_status,
                "synthesis_eligible": synthesis_eligible,
                "decisions": [
                    {
                        "paper_id": candidate["paper_id"],
                        **candidate["relevance"],
                    }
                    for candidate in judged
                ],
                "selected_paper_ids": [candidate["paper_id"] for candidate in selected],
                "relevant_but_unselected_paper_ids": [
                    candidate["paper_id"] for candidate in unsynthesized
                ],
            }
        )
        return {
            "strategy": "corpus_coverage_v1",
            "policy_version": CORPUS_COVERAGE_POLICY_VERSION,
            "relevance_model": self.relevance.model_name,
            "corpus_index_generation_id": retrieval["corpus_index_generation_id"],
            "generation_current": retrieval["generation_current"],
            "active_corpus_papers": retrieval["active_corpus_papers"],
            "retrieved_candidate_count": len(judged),
            "judged_relevant_count": len(relevant),
            "selection_budget": budget,
            "selected_count": len(selected),
            "relevant_but_unselected_count": len(unsynthesized),
            "coverage_status": coverage_status,
            "synthesis_eligible": synthesis_eligible,
            "abstention_reason": abstention_reason,
            "retrieval_channels": channel_names,
            "candidates": judged,
            "selected_candidates": selected,
            "relevant_but_unselected": unsynthesized,
            "retrieval_manifest": retrieval["retrieval_manifest"],
            "coverage_manifest": coverage_manifest,
        }
