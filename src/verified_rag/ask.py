from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.extraction import DOCUMENT_BOUNDARY
from verified_rag.ids import new_id
from verified_rag.providers import ProviderPolicyError, model_endpoint
from verified_rag.lookup import LookupService


SINGLE_PAPER_RETRIEVAL_VERSION = "single_paper_plain_language_v2"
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
    "many",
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

PLAIN_LANGUAGE_ALIASES = {
    "approach": "method",
    "methodology": "method",
    "procedure": "method",
    "technique": "method",
    "finding": "result",
    "findings": "result",
    "outcome": "result",
    "performance": "result",
    "accuracy": "result",
    "score": "result",
    "metric": "result",
    "data": "dataset",
    "sample": "dataset",
    "participants": "dataset",
    "participant": "dataset",
    "population": "dataset",
    "corpus": "dataset",
    "weakness": "limitation",
    "weaknesses": "limitation",
    "drawback": "limitation",
    "drawbacks": "limitation",
    "caveat": "limitation",
    "caveats": "limitation",
    "challenge": "problem",
    "motivation": "problem",
}

PLAIN_LANGUAGE_INTENTS = (
    (r"\b(approach|method|methodology|procedure|technique)\b", "method"),
    (r"\bhow\b.*\b(work|works|worked|do|does|did|built|constructed)\b", "method"),
    (r"\b(result|results|finding|findings|outcome|accuracy|performance)\b", "result"),
    (r"\b(data|dataset|sample|participants?|population|corpus)\b", "dataset"),
    (r"\b(limitations?|weaknesses?|drawbacks?|caveats?)\b", "limitation"),
    (r"\b(problem|challenge|motivation)\b", "problem"),
)

QUESTION_BY_KIND = {
    "problem": "What problem does the paper address?",
    "method": "What approach did the paper use?",
    "dataset": "What data did the paper use?",
    "key_result": "What were the main results?",
    "limitation": "What limitations did the paper report?",
}

TOPIC_BY_KIND = {
    "problem": "research problem",
    "method": "approach and methods",
    "dataset": "data and sample",
    "key_result": "results and performance",
    "limitation": "limitations",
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
                raise ValueError(
                    "an abstaining answer cannot contain factual answer claims"
                )
            if not (self.abstention_reason or "").strip():
                raise ValueError("an abstaining answer requires a reason")
        elif not self.answer_claims:
            raise ValueError("a non-abstaining answer requires cited answer claims")
        return self


class ModelCitationReference(StrictModel):
    citation_key: str = Field(min_length=1)


class ModelAnswerClaimDraft(StrictModel):
    statement: str = Field(min_length=1)
    citations: list[ModelCitationReference] = Field(min_length=1)


class ModelAnswerDraft(StrictModel):
    abstained: bool = False
    abstention_reason: str | None = None
    answer_claims: list[ModelAnswerClaimDraft] = Field(default_factory=list)

    @model_validator(mode="after")
    def answer_or_abstention_is_explicit(self) -> "ModelAnswerDraft":
        if self.abstained:
            if self.answer_claims:
                raise ValueError(
                    "an abstaining answer cannot contain factual answer claims"
                )
            if not (self.abstention_reason or "").strip():
                raise ValueError("an abstaining answer requires a reason")
        elif not self.answer_claims:
            raise ValueError("a non-abstaining answer requires cited answer claims")
        return self


class AskRequest(StrictModel):
    paper: str = Field(min_length=1, max_length=500)
    question: str = Field(min_length=3, max_length=4000)


class CorpusAskRequest(StrictModel):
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
        try:
            endpoint = model_endpoint(self.settings, "answer")
        except ProviderPolicyError as exc:
            raise AnswerValidationError(str(exc)) from exc
        if endpoint.model == "unconfigured":
            raise AnswerValidationError(
                "VRAG_ANSWER_MODEL or VRAG_EXTRACTION_MODEL must configure an answer model."
            )
        citation_pairs: dict[str, tuple[str, str]] = {}
        model_ledger: list[dict[str, object]] = []
        for item in ledger:
            model_item = {
                key: value for key, value in item.items() if key != "claim_id"
            }
            model_evidence: list[dict[str, object]] = []
            for span in item["evidence"]:
                citation_key = f"citation-{len(citation_pairs) + 1}"
                citation_pairs[citation_key] = (
                    str(item["claim_id"]),
                    str(span["span_id"]),
                )
                model_evidence.append(
                    {
                        **{
                            key: value
                            for key, value in span.items()
                            if key != "span_id"
                        },
                        "citation_key": citation_key,
                    }
                )
            model_item["evidence"] = model_evidence
            model_ledger.append(model_item)
        response_schema = ModelAnswerDraft.model_json_schema()
        response_schema["$defs"]["ModelCitationReference"]["properties"][
            "citation_key"
        ]["enum"] = sorted(citation_pairs)
        prompt = (
            "Answer the question using only the supplied verified claim/evidence ledger. "
            "Every factual statement must cite one or more citation_key values exactly as "
            "supplied in the ledger. Preserve scope, conditions, and hedges. If the ledger is "
            "insufficient, abstain. Do not use the navigation summary as evidence.\n\n"
            + canonical_json(
                {"question": question, "paper": paper, "ledger": model_ledger}
            )
        )
        url = endpoint.base_url + "/chat/completions"
        try:
            with httpx.Client(
                timeout=self.settings.llm_timeout_seconds,
                transport=self.transport,
                headers=endpoint.headers,
            ) as client:
                response = client.post(
                    url,
                    json={
                        "model": endpoint.model,
                        "temperature": 0,
                        "max_tokens": self.settings.answer_max_output_tokens,
                        "messages": [
                            {"role": "system", "content": DOCUMENT_BOUNDARY},
                            {"role": "user", "content": prompt},
                        ],
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": "single_paper_grounded_answer",
                                "strict": True,
                                "schema": response_schema,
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
            raise AnswerValidationError(
                f"Answer response was not valid JSON: {exc}"
            ) from exc
        try:
            content = envelope["choices"][0]["message"]["content"]
            if isinstance(content, str):
                content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
                content = json.loads(content)
            model_draft = ModelAnswerDraft.model_validate(content)
            return AnswerDraft(
                abstained=model_draft.abstained,
                abstention_reason=model_draft.abstention_reason,
                answer_claims=[
                    AnswerClaimDraft(
                        statement=item.statement,
                        citations=[
                            CitationReference(
                                claim_id=citation_pairs[citation.citation_key][0],
                                span_id=citation_pairs[citation.citation_key][1],
                            )
                            for citation in item.citations
                        ],
                    )
                    for item in model_draft.answer_claims
                ],
            )
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AnswerValidationError(
                f"Answer output failed its contract: {exc}"
            ) from exc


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
    tokens = {
        PLAIN_LANGUAGE_ALIASES.get(
            token, PLAIN_LANGUAGE_ALIASES.get(_stem(token), _stem(token))
        )
        for token in re.findall(r"[a-z0-9]+", value.casefold())
        if len(token) > 2 and token not in STOPWORDS
    }
    lowered = value.casefold()
    tokens.update(
        intent
        for pattern, intent in PLAIN_LANGUAGE_INTENTS
        if re.search(pattern, lowered)
    )
    return tokens


def _fuzzy_matches(query_tokens: set[str], candidate_tokens: set[str]) -> set[str]:
    matches: set[str] = set()
    for query_token in query_tokens:
        if len(query_token) < 5 or query_token in candidate_tokens:
            continue
        if any(
            len(candidate) >= 5
            and SequenceMatcher(None, query_token, candidate, autojunk=False).ratio()
            >= 0.82
            for candidate in candidate_tokens
        ):
            matches.add(query_token)
    return matches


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
                *(lexical_tokens(str(span["quote_text"])) for span in claim["evidence"])
            )
            claim_overlap = query_tokens & claim_tokens
            structured_overlap = query_tokens & structured_tokens
            evidence_overlap = query_tokens & evidence_tokens
            fuzzy_overlap = _fuzzy_matches(
                query_tokens, claim_tokens | structured_tokens | evidence_tokens
            )
            if not (
                claim_overlap or structured_overlap or evidence_overlap or fuzzy_overlap
            ):
                continue
            score = (
                3 * len(claim_overlap)
                + 2 * len(structured_overlap)
                + len(evidence_overlap)
                + 0.75 * len(fuzzy_overlap)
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
                "match_reasons": {
                    "claim": sorted(claim_overlap),
                    "structured": sorted(structured_overlap),
                    "evidence": sorted(evidence_overlap),
                    "fuzzy": sorted(fuzzy_overlap),
                },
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

    @staticmethod
    def question_guide(resolved: dict[str, object]) -> dict[str, object]:
        coverage = resolved.get("coverage") or {}
        active_kinds = list(coverage.get("active_claim_kinds") or [])
        excluded_kinds = list(coverage.get("excluded_claim_kinds") or [])
        return {
            "available_topics": [TOPIC_BY_KIND[kind] for kind in active_kinds],
            "pending_review_topics": [TOPIC_BY_KIND[kind] for kind in excluded_kinds],
            "suggested_questions": [QUESTION_BY_KIND[kind] for kind in active_kinds],
        }

    def ask(self, *, paper: str, question: str) -> dict[str, object]:
        resolved = self.lookup.lookup(paper)
        ledger = self.retriever.retrieve(resolved, question)
        guide = self.question_guide(resolved)
        retrieval = {
            "strategy": SINGLE_PAPER_RETRIEVAL_VERSION,
            "corpus_boundary": "one_active_paper",
            "question_tokens": sorted(lexical_tokens(question)),
            "candidates": [
                {
                    "claim_id": item["claim_id"],
                    "score": item["score"],
                    "span_ids": [span["span_id"] for span in item["evidence"]],
                    "match_reasons": item["match_reasons"],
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
                try:
                    draft = self.provider.answer(
                        question=question,
                        paper={
                            "paper_id": resolved["paper"]["paper_id"],
                            "title": resolved["paper"]["title"],
                            "authors": resolved["paper"]["authors"],
                        },
                        ledger=ledger,
                    )
                except AnswerValidationError:
                    retrieval["answer_resolution"] = "invalid_model_output_abstained"
                    draft = AnswerDraft(
                        abstained=True,
                        abstention_reason=self._unsafe_model_message(guide),
                    )
            else:
                draft = AnswerDraft(
                    abstained=True,
                    abstention_reason=self._no_match_message(guide),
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
            **guide,
        }

    def ask_corpus(
        self,
        *,
        question: str,
        coverage: dict[str, object],
    ) -> dict[str, object]:
        selected = list(coverage.get("selected_candidates") or [])
        resolved_papers: list[dict[str, object]] = []
        ledger: list[dict[str, object]] = []
        retrieval_candidates: list[dict[str, object]] = []
        for candidate in selected:
            paper_id = str(candidate["paper_id"])
            resolved = self.lookup.lookup(paper_id)
            resolved_papers.append(resolved)
            paper = resolved["paper"]
            paper_ledger = self.retriever.retrieve(resolved, question, limit=3)
            for item in paper_ledger:
                item = {
                    **item,
                    "paper_id": paper["paper_id"],
                    "paper_title": paper["title"],
                }
                ledger.append(item)
                retrieval_candidates.append(
                    {
                        "paper_id": paper["paper_id"],
                        "claim_id": item["claim_id"],
                        "score": item["score"],
                        "span_ids": [span["span_id"] for span in item["evidence"]],
                        "match_reasons": item["match_reasons"],
                    }
                )
        ledger.sort(
            key=lambda item: (
                -float(item["score"]),
                str(item["paper_id"]),
                str(item["claim_id"]),
            )
        )
        retrieval = {
            "strategy": "corpus_selected_claim_ledger_v1",
            "corpus_boundary": "coverage_selected_active_papers",
            "corpus_index_generation_id": coverage.get("corpus_index_generation_id"),
            "question_tokens": sorted(lexical_tokens(question)),
            "selected_paper_ids": [
                str(resolved["paper"]["paper_id"]) for resolved in resolved_papers
            ],
            "candidates": retrieval_candidates,
        }
        run_id, query_run_id = self._start_corpus_query(
            question=question,
            coverage=coverage,
            retrieval=retrieval,
        )
        try:
            if ledger:
                try:
                    draft = self.provider.answer(
                        question=question,
                        paper={
                            "scope": "selected_active_papers",
                            "papers": [
                                {
                                    "paper_id": resolved["paper"]["paper_id"],
                                    "title": resolved["paper"]["title"],
                                    "authors": resolved["paper"]["authors"],
                                }
                                for resolved in resolved_papers
                            ],
                        },
                        ledger=ledger,
                    )
                except AnswerValidationError:
                    retrieval["answer_resolution"] = "invalid_model_output_abstained"
                    draft = AnswerDraft(
                        abstained=True,
                        abstention_reason=(
                            "I found potentially relevant verified evidence across the "
                            "selected papers, but the local answer model did not produce "
                            "a safely cited synthesis. Nothing was guessed."
                        ),
                    )
            else:
                draft = AnswerDraft(
                    abstained=True,
                    abstention_reason=(
                        "I could not match the question to verified claims in the papers "
                        "selected by the corpus search."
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
                step_name="Q_synthesis_answer",
            )
        except Exception as exc:
            self._fail_query(
                run_id,
                query_run_id,
                exc,
                step_name="Q_synthesis_answer",
            )
            raise
        return {
            "query_run_id": query_run_id,
            "pipeline_run_id": run_id,
            "papers": [
                {
                    "paper_id": resolved["paper"]["paper_id"],
                    "title": resolved["paper"]["title"],
                }
                for resolved in resolved_papers
            ],
            "question": question,
            "answer_text": answer_text,
            "answer_claims": answer_claims,
            "abstained": draft.abstained,
            "abstention_reason": draft.abstention_reason,
            "reviewer_status": "unreviewed_trial",
            "coverage": coverage,
            "retrieval": retrieval,
            "suggested_questions": [
                "What approaches do these papers use?",
                "What findings are shared across these papers?",
                "How do the papers differ?",
            ],
        }

    @staticmethod
    def _no_match_message(guide: dict[str, object]) -> str:
        topics = list(guide.get("available_topics") or [])
        pending = list(guide.get("pending_review_topics") or [])
        if topics:
            message = (
                "I could not match that question to verified evidence. This paper currently "
                f"has answerable evidence about {', '.join(topics)}."
            )
        else:
            message = "I could not find active verified evidence for that question."
        if pending:
            message += f" Evidence about {', '.join(pending)} is pending review."
        return message

    @classmethod
    def _unsafe_model_message(cls, guide: dict[str, object]) -> str:
        return (
            "I found potentially relevant evidence, but the local answer model did not "
            "produce a safely cited answer. Nothing was guessed. "
            + cls._no_match_message(guide)
        )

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

    def _start_corpus_query(
        self,
        *,
        question: str,
        coverage: dict[str, object],
        retrieval: dict[str, object],
    ) -> tuple[str, str]:
        now = utc_now()
        run_id = new_id("run")
        query_run_id = new_id("query")
        with self.database.connection() as connection, connection:
            config_version = connection.execute(
                "SELECT active_config_version FROM configuration_state WHERE singleton = 1"
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO pipeline_runs (
                  run_id, paper_id, document_version_id, run_kind, status,
                  current_step, config_version, started_at, updated_at
                ) VALUES (?, NULL, NULL, 'query', 'running',
                  'Q_synthesis_answer', ?, ?, ?)
                """,
                (run_id, config_version, now, now),
            )
            connection.execute(
                """
                INSERT INTO pipeline_steps (
                  run_id, step_name, status, attempt, started_at
                ) VALUES (?, 'Q_synthesis_answer', 'running', 1, ?)
                """,
                (run_id, now),
            )
            connection.execute(
                """
                INSERT INTO query_runs (
                  query_run_id, pipeline_run_id, question, route, status,
                  config_version, coverage_json, created_at, paper_id,
                  document_version_id, extraction_id, retrieval_json
                ) VALUES (?, ?, ?, 'synthesis', 'running', ?, ?, ?,
                  NULL, NULL, NULL, ?)
                """,
                (
                    query_run_id,
                    run_id,
                    question,
                    config_version,
                    canonical_json(coverage),
                    now,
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
        step_name: str = "Q_fast_answer",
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
                WHERE run_id = ? AND step_name = ? AND attempt = 1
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
                    step_name,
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

    def _fail_query(
        self,
        run_id: str,
        query_run_id: str,
        exc: Exception,
        *,
        step_name: str = "Q_fast_answer",
    ) -> None:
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
                WHERE run_id = ? AND step_name = ? AND attempt = 1
                """,
                (message, now, run_id, step_name),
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
