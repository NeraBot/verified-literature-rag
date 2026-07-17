from __future__ import annotations

import json
import re
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.extraction import DOCUMENT_BOUNDARY
from verified_rag.ids import new_id
from verified_rag.lookup import LookupService


SINGLE_PAPER_RETRIEVAL_VERSION = "single_paper_lexical_v1"
STOPWORDS = {
    "about",
    "after",
    "also",
    "and",
    "are",
    "authors",
    "did",
    "does",
    "for",
    "from",
    "how",
    "into",
    "paper",
    "reported",
    "study",
    "that",
    "the",
    "their",
    "this",
    "was",
    "were",
    "what",
    "when",
    "where",
    "which",
    "with",
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CitationReference(StrictModel):
    claim_id: str = Field(min_length=1)
    span_id: str = Field(min_length=1)


class AnswerClaimDraft(StrictModel):
    statement: str = Field(min_length=1)
    citations: list[CitationReference] = Field(min_length=1)


class AnswerDraft(StrictModel):
    abstained: bool = False
    abstention_reason: str | None = None
    answer_claims: list[AnswerClaimDraft] = Field(default_factory=list)

    @model_validator(mode="after")
    def answer_or_abstention_is_explicit(self) -> "AnswerDraft":
        if self.abstained:
            if self.answer_claims:
                raise ValueError("an abstaining answer cannot contain factual answer claims")
            if not (self.abstention_reason or "").strip():
                raise ValueError("an abstaining answer requires a reason")
        elif not self.answer_claims:
            raise ValueError("a non-abstaining answer requires cited answer claims")
        return self


class AskRequest(StrictModel):
    paper: str = Field(min_length=1, max_length=500)
    question: str = Field(min_length=3, max_length=4000)


class AnswerProvider(Protocol):
    def answer(
        self,
        *,
        question: str,
        paper: dict[str, object],
        ledger: list[dict[str, object]],
    ) -> AnswerDraft: ...


class AnswerGenerationError(RuntimeError):
    code = "answer_generation_error"
    http_status = 502

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class AnswerUnavailable(AnswerGenerationError):
    code = "answer_model_unavailable"
    http_status = 503


class AnswerValidationError(AnswerGenerationError):
    code = "answer_validation_failed"


class OpenAICompatibleAnswerProvider:
    """Strict trial answerer over a pre-validated claim/evidence ledger."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ):
        self.settings = settings
        self.transport = transport

    def answer(
        self,
        *,
        question: str,
        paper: dict[str, object],
        ledger: list[dict[str, object]],
    ) -> AnswerDraft:
        model = (
            self.settings.answer_model
            if self.settings.answer_model != "unconfigured"
            else self.settings.extraction_model
        )
        if model == "unconfigured":
            raise AnswerValidationError(
                "VRAG_ANSWER_MODEL or VRAG_EXTRACTION_MODEL must configure a local answer model."
            )
        prompt = (
            "Answer the question using only the supplied verified claim/evidence ledger. "
            "Every factual statement must cite one or more exact claim_id/span_id pairs from "
            "the ledger. Preserve scope, conditions, and hedges. If the ledger is insufficient, "
            "abstain. Do not use the navigation summary as evidence.\n\n"
            + canonical_json({"question": question, "paper": paper, "ledger": ledger})
        )
        url = self.settings.llm_base_url.rstrip("/") + "/chat/completions"
        try:
            with httpx.Client(
                timeout=self.settings.llm_timeout_seconds,
                transport=self.transport,
            ) as client:
                response = client.post(
                    url,
                    json={
                        "model": model,
                        "temperature": 0,
                        "messages": [
                            {"role": "system", "content": DOCUMENT_BOUNDARY},
                            {"role": "user", "content": prompt},
                        ],
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": "single_paper_grounded_answer",
                                "strict": True,
                                "schema": AnswerDraft.model_json_schema(),
                            },
                        },
                    },
                )
                response.raise_for_status()
                envelope = response.json()
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise AnswerUnavailable(f"Answer model is unreachable: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code >= 500:
                raise AnswerUnavailable(
                    f"Answer model returned HTTP {exc.response.status_code}"
                ) from exc
            raise AnswerValidationError(
                f"Answer request was rejected: HTTP {exc.response.status_code}"
            ) from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise AnswerValidationError(f"Answer response was not valid JSON: {exc}") from exc
        try:
            content = envelope["choices"][0]["message"]["content"]
            if isinstance(content, str):
                content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
                content = json.loads(content)
            return AnswerDraft.model_validate(content)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AnswerValidationError(f"Answer output failed its contract: {exc}") from exc


def _stem(token: str) -> str:
    if len(token) > 5 and token.endswith("ing"):
        return token[:-3]
    if len(token) > 4 and token.endswith("ed"):
        return token[:-2]
    if len(token) > 4 and token.endswith("es"):
        return token[:-2]
    if len(token) > 3 and token.endswith("s"):
        return token[:-1]
    return token


def lexical_tokens(value: str) -> set[str]:
    return {
        _stem(token)
        for token in re.findall(r"[a-z0-9]+", value.casefold())
        if len(token) > 2 and token not in STOPWORDS
    }


class SinglePaperRetriever:
    def retrieve(
        self,
        lookup: dict[str, object],
        question: str,
        *,
        limit: int = 5,
    ) -> list[dict[str, object]]:
        query_tokens = lexical_tokens(question)
        if not query_tokens:
            return []
        scored: list[tuple[float, dict[str, object]]] = []
        for claim in lookup["claims"]:
            claim_tokens = lexical_tokens(str(claim["claim_text"]))
            structured_text = " ".join(
                str(claim.get(field) or "")
                for field in (
                    "claim_kind",
                    "population",
                    "intervention_or_system",
                    "outcome",
                    "metric",
                    "unit",
                    "conditions",
                    "hedges",
                )
            )
            structured_tokens = lexical_tokens(structured_text)
            evidence_tokens = set().union(
                *(
                    lexical_tokens(str(span["quote_text"]))
                    for span in claim["evidence"]
                )
            )
            claim_overlap = query_tokens & claim_tokens
            structured_overlap = query_tokens & structured_tokens
            evidence_overlap = query_tokens & evidence_tokens
            if not (claim_overlap or structured_overlap or evidence_overlap):
                continue
            score = (
                3 * len(claim_overlap)
                + 2 * len(structured_overlap)
                + len(evidence_overlap)
                + len(claim_overlap | structured_overlap | evidence_overlap)
                / len(query_tokens)
            )
            ledger_item = {
                "claim_id": claim["claim_id"],
                "claim_kind": claim["claim_kind"],
                "claim_text": claim["claim_text"],
                "conditions": claim["conditions"],
                "hedges": claim["hedges"],
                "verification_status": claim["verification_status"],
                "score": round(score, 6),
                "evidence": [
                    {
                        "span_id": span["span_id"],
                        "quote_text": span["quote_text"],
                        "page_start": span["page_start"],
                        "page_end": span["page_end"],
                        "source_kind": span["source_kind"],
                        "table_cell": span["table_cell"],
                    }
                    for span in claim["evidence"]
                ],
            }
            scored.append((score, ledger_item))
        scored.sort(key=lambda item: (-item[0], str(item[1]["claim_id"])))
        return [item for _, item in scored[:limit]]


class AskService:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        provider: AnswerProvider | None = None,
        retriever: SinglePaperRetriever | None = None,
    ):
        self.database = database
        self.settings = settings
        self.provider = provider or OpenAICompatibleAnswerProvider(settings)
        self.retriever = retriever or SinglePaperRetriever()
        self.lookup = LookupService(database)

    def ask(self, *, paper: str, question: str) -> dict[str, object]:
        resolved = self.lookup.lookup(paper)
        ledger = self.retriever.retrieve(resolved, question)
        retrieval = {
            "strategy": SINGLE_PAPER_RETRIEVAL_VERSION,
            "corpus_boundary": "one_active_paper",
            "question_tokens": sorted(lexical_tokens(question)),
            "candidates": [
                {
                    "claim_id": item["claim_id"],
                    "score": item["score"],
                    "span_ids": [span["span_id"] for span in item["evidence"]],
                }
                for item in ledger
            ],
        }
        run_id, query_run_id = self._start_query(
            resolved=resolved,
            question=question,
            retrieval=retrieval,
        )
        try:
            if ledger:
                draft = self.provider.answer(
                    question=question,
                    paper={
                        "paper_id": resolved["paper"]["paper_id"],
                        "title": resolved["paper"]["title"],
                        "authors": resolved["paper"]["authors"],
                    },
                    ledger=ledger,
                )
            else:
                draft = AnswerDraft(
                    abstained=True,
                    abstention_reason=(
                        "No active verified claim in the selected paper matched the question."
                    ),
                )
            answer_claims = self._validate_and_assemble(draft, ledger)
            answer_text = (
                draft.abstention_reason
                if draft.abstained
                else " ".join(item["statement"] for item in answer_claims)
            )
            self._complete_query(
                run_id=run_id,
                query_run_id=query_run_id,
                answer_text=answer_text or "",
                answer_claims=answer_claims,
                draft=draft,
                retrieval=retrieval,
            )
        except Exception as exc:
            self._fail_query(run_id, query_run_id, exc)
            raise
        return {
            "query_run_id": query_run_id,
            "pipeline_run_id": run_id,
            "paper": {
                "paper_id": resolved["paper"]["paper_id"],
                "title": resolved["paper"]["title"],
            },
            "question": question,
            "answer_text": answer_text,
            "answer_claims": answer_claims,
            "abstained": draft.abstained,
            "abstention_reason": draft.abstention_reason,
            "reviewer_status": "unreviewed_trial",
            "retrieval": retrieval,
        }

    def _start_query(
        self,
        *,
        resolved: dict[str, object],
        question: str,
        retrieval: dict[str, object],
    ) -> tuple[str, str]:
        now = utc_now()
        run_id = new_id("run")
        query_run_id = new_id("query")
        paper = resolved["paper"]
        extraction = resolved["extraction"]
        with self.database.connection() as connection, connection:
            config_version = connection.execute(
                "SELECT active_config_version FROM configuration_state WHERE singleton = 1"
            ).fetchone()[0]
            active_corpus_size = connection.execute(
                "SELECT count(*) FROM papers WHERE status = 'active'"
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO pipeline_runs (
                  run_id, paper_id, document_version_id, run_kind, status,
                  current_step, config_version, started_at, updated_at
                ) VALUES (?, ?, ?, 'query', 'running', 'Q_fast_answer', ?, ?, ?)
                """,
                (
                    run_id,
                    paper["paper_id"],
                    extraction["document_version_id"],
                    config_version,
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO pipeline_steps (
                  run_id, step_name, status, attempt, started_at
                ) VALUES (?, 'Q_fast_answer', 'running', 1, ?)
                """,
                (run_id, now),
            )
            connection.execute(
                """
                INSERT INTO query_runs (
                  query_run_id, pipeline_run_id, question, route, status,
                  config_version, coverage_json, created_at, paper_id,
                  document_version_id, extraction_id, retrieval_json
                ) VALUES (?, ?, ?, 'lookup', 'running', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    query_run_id,
                    run_id,
                    question,
                    config_version,
                    canonical_json(
                        {
                            "active_corpus_size": active_corpus_size,
                            "selected_paper_count": 1,
                            "corpus_boundary": "one_active_paper",
                        }
                    ),
                    now,
                    paper["paper_id"],
                    extraction["document_version_id"],
                    extraction["extraction_id"],
                    canonical_json(retrieval),
                ),
            )
        return run_id, query_run_id

    @staticmethod
    def _validate_and_assemble(
        draft: AnswerDraft, ledger: list[dict[str, object]]
    ) -> list[dict[str, object]]:
        allowed = {
            (item["claim_id"], span["span_id"])
            for item in ledger
            for span in item["evidence"]
        }
        answer_claims: list[dict[str, object]] = []
        for index, item in enumerate(draft.answer_claims, start=1):
            citations = [citation.model_dump() for citation in item.citations]
            invalid = [
                citation
                for citation in citations
                if (citation["claim_id"], citation["span_id"]) not in allowed
            ]
            if invalid:
                raise AnswerValidationError(
                    "Answer model cited a claim/span pair outside the retrieved verified ledger."
                )
            answer_claims.append(
                {
                    "answer_claim_key": f"answer-{index}",
                    "statement": item.statement.strip(),
                    "citations": citations,
                }
            )
        return answer_claims

    def _complete_query(
        self,
        *,
        run_id: str,
        query_run_id: str,
        answer_text: str,
        answer_claims: list[dict[str, object]],
        draft: AnswerDraft,
        retrieval: dict[str, object],
    ) -> None:
        now = utc_now()
        with self.database.connection() as connection, connection:
            for item in answer_claims:
                for citation in item["citations"]:
                    connection.execute(
                        """
                        INSERT INTO answer_claims (
                          query_run_id, answer_claim_key, claim_id, span_id,
                          reviewer_verdict, statement_text
                        ) VALUES (?, ?, ?, ?, NULL, ?)
                        """,
                        (
                            query_run_id,
                            item["answer_claim_key"],
                            citation["claim_id"],
                            citation["span_id"],
                            item["statement"],
                        ),
                    )
            connection.execute(
                """
                UPDATE query_runs
                SET status = 'completed', answer_text = ?, reviewer_status = 'unreviewed_trial',
                    retrieval_json = ?, abstained = ?, abstention_reason = ?
                WHERE query_run_id = ? AND status = 'running'
                """,
                (
                    answer_text,
                    canonical_json(retrieval),
                    int(draft.abstained),
                    draft.abstention_reason,
                    query_run_id,
                ),
            )
            connection.execute(
                """
                UPDATE pipeline_steps
                SET status = 'completed', progress_current = 1, progress_total = 1,
                    artifact_manifest_json = ?, finished_at = ?
                WHERE run_id = ? AND step_name = 'Q_fast_answer' AND attempt = 1
                """,
                (
                    canonical_json(
                        {
                            "retrieved_claim_count": len(retrieval["candidates"]),
                            "answer_claim_count": len(answer_claims),
                            "abstained": draft.abstained,
                        }
                    ),
                    now,
                    run_id,
                ),
            )
            connection.execute(
                """
                UPDATE pipeline_runs
                SET status = 'completed', current_step = NULL, updated_at = ?, finished_at = ?
                WHERE run_id = ? AND status = 'running'
                """,
                (now, now, run_id),
            )

    def _fail_query(self, run_id: str, query_run_id: str, exc: Exception) -> None:
        now = utc_now()
        message = f"{type(exc).__name__}: {exc}"
        code = getattr(exc, "code", "query_failed")
        with self.database.connection() as connection, connection:
            connection.execute(
                "UPDATE query_runs SET status = 'failed' WHERE query_run_id = ?",
                (query_run_id,),
            )
            connection.execute(
                """
                UPDATE pipeline_steps
                SET status = 'failed', error_message = ?, finished_at = ?
                WHERE run_id = ? AND step_name = 'Q_fast_answer' AND attempt = 1
                """,
                (message, now, run_id),
            )
            connection.execute(
                """
                UPDATE pipeline_runs
                SET status = 'failed', error_code = ?, error_message = ?,
                    updated_at = ?, finished_at = ?
                WHERE run_id = ?
                """,
                (code, message, now, now, run_id),
            )

    def query_detail(self, query_run_id: str) -> dict[str, object]:
        with self.database.connection() as connection:
            query = connection.execute(
                "SELECT * FROM query_runs WHERE query_run_id = ?", (query_run_id,)
            ).fetchone()
            if query is None:
                raise KeyError(query_run_id)
            rows = connection.execute(
                """
                SELECT answer_claim_key, statement_text, claim_id, span_id, reviewer_verdict
                FROM answer_claims WHERE query_run_id = ?
                ORDER BY answer_claim_key, claim_id, span_id
                """,
                (query_run_id,),
            ).fetchall()
        grouped: dict[str, dict[str, object]] = {}
        for row in rows:
            item = grouped.setdefault(
                row["answer_claim_key"],
                {
                    "answer_claim_key": row["answer_claim_key"],
                    "statement": row["statement_text"],
                    "citations": [],
                },
            )
            item["citations"].append(
                {
                    "claim_id": row["claim_id"],
                    "span_id": row["span_id"],
                    "reviewer_verdict": row["reviewer_verdict"],
                }
            )
        result = dict(query)
        for field in ("coverage_json", "retrieval_json"):
            result[field.removesuffix("_json")] = (
                json.loads(result.pop(field)) if result[field] else None
            )
        result["abstained"] = bool(result["abstained"])
        result["answer_claims"] = list(grouped.values())
        return result
