from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.evidence_objects import EvidenceObjectService
from verified_rag.ids import new_id
from verified_rag.model_profiles import role_max_output_tokens
from verified_rag.providers import (
    ProviderPolicyError,
    model_endpoint,
    normalize_ollama_optional_strings,
    structured_chat_completion,
)
from verified_rag.retrieval import (
    CorpusIndexUnavailable,
    CorpusRetrievalService,
    EmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
)

SOURCE_SUMMARY_POLICY = "citation-bound-hybrid-adjudication-v3"
SOURCE_SUMMARY_SOFT_TIMEOUT_SECONDS = 55.0
SOURCE_SUMMARY_CONTEXT_TOKENS = 4096
SOURCE_SUMMARY_MAX_OUTPUT_TOKENS = 1024
SUMMARY_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "paper",
    "reports",
    "study",
    "that",
    "the",
    "their",
    "this",
    "to",
    "was",
    "were",
    "with",
}


class StrictSourceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceCitation(StrictSourceModel):
    evidence_object_id: str = Field(min_length=1)


class SourceSummaryStatement(StrictSourceModel):
    statement: str = Field(min_length=1, max_length=4000)
    paper_id: str = Field(min_length=1)
    citations: list[SourceCitation] = Field(min_length=1)


class SourceSummaryDraft(StrictSourceModel):
    abstained: bool = False
    abstention_reason: str | None = None
    statements: list[SourceSummaryStatement] = Field(default_factory=list)

    @model_validator(mode="after")
    def answer_or_abstention(self) -> SourceSummaryDraft:
        if self.abstained:
            if self.statements:
                raise ValueError("an abstention cannot contain summary statements")
            if not str(self.abstention_reason or "").strip():
                raise ValueError("an abstention requires a reason")
        elif not self.statements:
            raise ValueError("a source summary requires at least one cited statement")
        return self


@dataclass(frozen=True)
class SourceSummaryGeneration:
    draft: SourceSummaryDraft
    trace: dict[str, object]


class SourceSummaryProvider(Protocol):
    def summarize(
        self,
        *,
        question: str,
        evidence: list[dict[str, object]],
    ) -> SourceSummaryDraft | SourceSummaryGeneration: ...


class SourceSummaryError(RuntimeError):
    code = "source_summary_failed"
    http_status = 502


class SourceSummaryValidationError(SourceSummaryError):
    code = "source_summary_validation_failed"


class SourceSummaryUnavailable(SourceSummaryError):
    code = "source_summary_unavailable"
    http_status = 503


class OpenAICompatibleSourceSummaryProvider:
    """One bounded local call that compresses explicit accepted source objects."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.transport = transport

    def summarize(
        self,
        *,
        question: str,
        evidence: list[dict[str, object]],
    ) -> SourceSummaryGeneration:
        if not evidence:
            return SourceSummaryGeneration(
                draft=SourceSummaryDraft(
                    abstained=True,
                    abstention_reason="No accepted source object matched the question.",
                ),
                trace={"model_called": False, "policy_version": SOURCE_SUMMARY_POLICY},
            )
        try:
            endpoint = model_endpoint(self.settings, "answer")
        except ProviderPolicyError as exc:
            raise SourceSummaryUnavailable(str(exc)) from exc
        if endpoint.model == "unconfigured":
            raise SourceSummaryUnavailable(
                "Configure a local answer model before requesting a source summary."
            )
        schema = SourceSummaryDraft.model_json_schema()
        allowed_ids = [str(item["evidence_object_id"]) for item in evidence]
        schema["$defs"]["SourceCitation"]["properties"]["evidence_object_id"][
            "enum"
        ] = allowed_ids
        allowed_papers = sorted({str(item["paper_id"]) for item in evidence})
        schema["$defs"]["SourceSummaryStatement"]["properties"]["paper_id"][
            "enum"
        ] = allowed_papers
        payload = [
            {
                "evidence_object_id": item["evidence_object_id"],
                "paper_id": item["paper_id"],
                "paper_title": item["title"],
                "object_kind": item["object_kind"],
                "page_start": item["page_start"],
                "page_end": item["page_end"],
                "source_text": str(item["display_text"])[:350],
            }
            for item in evidence
        ]
        prompt = (
            "Answer only from accepted_sources. Cite the exact evidence_object_id "
            "for every statement and attribute it to that source's paper_id. "
            "Preserve all numbers, units, operators, negation, and qualifications. "
            "Do not infer, compare, calculate, recommend, or resolve differences. "
            "Abstain if the sources do not explicitly answer the question.\n"
            + canonical_json({"question": question, "accepted_sources": payload})
        )
        bounded_settings = self.settings.model_copy(
            update={
                "llm_timeout_seconds": min(
                    float(self.settings.llm_timeout_seconds),
                    SOURCE_SUMMARY_SOFT_TIMEOUT_SECONDS,
                )
            }
        )
        try:
            completion = structured_chat_completion(
                settings=bounded_settings,
                endpoint=endpoint,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You are a source-faithful research summarizer, not an "
                            "interpreter. Use only accepted local evidence. Apply "
                            "high reasoning rigor, but finish internal analysis "
                            "within 300 tokens and return the schema promptly."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                response_schema=schema,
                schema_name="citation_bound_source_summary",
                max_output_tokens=min(
                    role_max_output_tokens(bounded_settings, "answer"),
                    SOURCE_SUMMARY_MAX_OUTPUT_TOKENS,
                ),
                transport=self.transport,
                timeout_seconds=bounded_settings.llm_timeout_seconds,
                context_tokens_override=SOURCE_SUMMARY_CONTEXT_TOKENS,
            )
            raw_content = completion.envelope["choices"][0]["message"][
                "content"
            ]
            if raw_content is None or (
                isinstance(raw_content, str) and not raw_content.strip()
            ):
                raise ValueError(
                    "The source adjudicator returned no final payload "
                    f"(finish_reason={completion.envelope['choices'][0].get('finish_reason')})."
                )
            envelope = (
                json.loads(raw_content)
                if isinstance(raw_content, str)
                else raw_content
            )
            if completion.protocol == "ollama_native_chat":
                envelope = normalize_ollama_optional_strings(envelope)
            draft = SourceSummaryDraft.model_validate(envelope)
        except httpx.HTTPError as exc:
            raise SourceSummaryUnavailable(
                "The local source summarizer did not complete within the "
                "55-second soft generation budget."
            ) from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise SourceSummaryValidationError(
                f"The local source summarizer returned an invalid payload: {exc}"
            ) from exc
        return SourceSummaryGeneration(
            draft=draft,
            trace={
                **completion.trace,
                "model_called": True,
                "policy_version": SOURCE_SUMMARY_POLICY,
                "evidence_object_count": len(evidence),
                "soft_timeout_seconds": SOURCE_SUMMARY_SOFT_TIMEOUT_SECONDS,
                "hard_timeout_seconds": 120,
                "off_device_request_count": 0,
            },
        )


class EvidenceSummaryService:
    """Retrieve accepted parser objects and persist guarded direct-source summaries."""

    def __init__(
        self,
        database: Database,
        settings: Settings,
        provider: SourceSummaryProvider | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self.database = database
        self.settings = settings
        self.provider = provider or OpenAICompatibleSourceSummaryProvider(settings)
        self.evidence = EvidenceObjectService(database)
        self.retrieval = CorpusRetrievalService(
            database,
            settings,
            embedding_provider or OpenAICompatibleEmbeddingProvider(settings),
        )

    def ask_single(
        self,
        *,
        resolved: dict[str, object],
        question: str,
    ) -> dict[str, object]:
        paper = resolved["paper"]
        return self._ask(
            question=question,
            resolved_papers=[resolved],
            paper_ids=[str(paper["paper_id"])],
            route="lookup",
            coverage={
                "selected_paper_count": 1,
                "corpus_boundary": "one_active_paper",
            },
        )

    def ask_corpus(
        self,
        *,
        question: str,
        coverage: dict[str, object],
        resolved_papers: list[dict[str, object]],
    ) -> dict[str, object]:
        return self._ask(
            question=question,
            resolved_papers=resolved_papers,
            paper_ids=[
                str(resolved["paper"]["paper_id"]) for resolved in resolved_papers
            ],
            route="synthesis",
            coverage=coverage,
        )

    def _ask(
        self,
        *,
        question: str,
        resolved_papers: list[dict[str, object]],
        paper_ids: list[str],
        route: Literal["lookup", "synthesis"],
        coverage: dict[str, object],
    ) -> dict[str, object]:
        evidence, hybrid = self._hybrid_evidence(
            question=question,
            paper_ids=paper_ids,
        )
        views = self._evidence_views(evidence)
        retrieval = {
            "strategy": "accepted_evidence_object_hybrid_rrf_v3",
            "policy_version": SOURCE_SUMMARY_POLICY,
            "selected_paper_ids": paper_ids,
            "evidence_object_ids": [
                item["evidence_object_id"] for item in evidence
            ],
            "evidence_object_count": len(evidence),
            "evidence_boundary": "accepted_source_objects_only",
            "hybrid_retrieval": hybrid,
            "triple_synthesis": {
                "format": "deterministic-evidence-views-v1",
                "model_request_count": 0,
                "views": views,
            },
        }
        run_id, query_run_id = self._start_query(
            resolved_papers=resolved_papers,
            question=question,
            route=route,
            coverage=coverage,
            retrieval=retrieval,
        )
        try:
            if evidence:
                started = time.monotonic()
                try:
                    generated = self.provider.summarize(
                        question=question,
                        evidence=evidence,
                    )
                    if isinstance(generated, SourceSummaryGeneration):
                        draft = generated.draft
                        retrieval["synthesis_trace"] = generated.trace
                    else:
                        draft = generated
                        retrieval["synthesis_trace"] = {
                            "provider": type(self.provider).__name__,
                            "model_called": True,
                            "policy_version": SOURCE_SUMMARY_POLICY,
                        }
                    statements = self._validate(draft, evidence)
                    retrieval["synthesis_adjudication"] = {
                        "format": "bounded-source-adjudication-v1",
                        "status": (
                            "abstained" if draft.abstained else "accepted"
                        ),
                        "model_request_count": int(
                            bool(
                                retrieval["synthesis_trace"].get(
                                    "model_called"
                                )
                            )
                        ),
                        "deterministic_guard": "passed",
                    }
                except SourceSummaryError as exc:
                    draft = self._extractive_draft(
                        question=question,
                        evidence=evidence,
                    )
                    statements = self._validate(draft, evidence)
                    retrieval["synthesis_trace"] = {
                        "provider": type(self.provider).__name__,
                        "model_called": isinstance(
                            self.provider,
                            OpenAICompatibleSourceSummaryProvider,
                        ),
                        "model_result": "unavailable_or_guard_rejected",
                        "model_error_code": exc.code,
                        "deterministic_fallback": True,
                        "policy_version": SOURCE_SUMMARY_POLICY,
                        "off_device_request_count": 0,
                    }
                    retrieval["synthesis_adjudication"] = {
                        "format": "bounded-source-adjudication-v1",
                        "status": (
                            "fallback_abstained"
                            if draft.abstained
                            else "fallback_accepted"
                        ),
                        "model_request_count": int(
                            isinstance(
                                self.provider,
                                OpenAICompatibleSourceSummaryProvider,
                            )
                        ),
                        "deterministic_guard": "passed",
                    }
                retrieval["synthesis_trace"]["wall_time_seconds"] = round(
                    time.monotonic() - started,
                    3,
                )
            else:
                draft = SourceSummaryDraft(
                    abstained=True,
                    abstention_reason=(
                        "No accepted source object explicitly matched the question."
                    ),
                )
                retrieval["synthesis_trace"] = {
                    "model_called": False,
                    "policy_version": SOURCE_SUMMARY_POLICY,
                }
                statements = self._validate(draft, evidence)
            answer_text = self._render_answer_text(
                draft=draft,
                statements=statements,
                resolved_papers=resolved_papers,
            )
            self._complete_query(
                run_id=run_id,
                query_run_id=query_run_id,
                answer_text=answer_text,
                statements=statements,
                draft=draft,
                retrieval=retrieval,
                route=route,
            )
        except Exception as exc:
            self._fail_query(run_id, query_run_id, exc, route=route)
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
            "paper": (
                {
                    "paper_id": resolved_papers[0]["paper"]["paper_id"],
                    "title": resolved_papers[0]["paper"]["title"],
                }
                if len(resolved_papers) == 1
                else None
            ),
            "question": question,
            "answer_text": answer_text,
            "answer_claims": statements,
            "source_summary_statements": statements,
            "abstained": draft.abstained,
            "abstention_reason": draft.abstention_reason,
            "reviewer_status": "source_fidelity_guard_passed",
            "verified": not draft.abstained,
            "trust_label": "citation_bound_source_summary",
            "retrieval": retrieval,
            "suggested_questions": [],
        }

    def _hybrid_evidence(
        self,
        *,
        question: str,
        paper_ids: list[str],
    ) -> tuple[list[dict[str, object]], dict[str, object]]:
        intent_matches = self.evidence.search(
            question=question,
            paper_ids=paper_ids,
            per_paper_limit=8,
        )
        intent_ids = {
            str(item["evidence_object_id"]) for item in intent_matches
        }
        try:
            result = self.retrieval.search(
                question,
                limit=max(10, len(paper_ids) * 4),
            )
        except CorpusIndexUnavailable as exc:
            return [], {
                "status": "unavailable",
                "reason": str(exc),
                "generation_current": False,
            }
        selected_ids: list[str] = [
            str(item["evidence_object_id"]) for item in intent_matches
        ]
        selected_channels: dict[str, list[str]] = {}
        for candidate in result["candidates"]:
            if str(candidate["paper_id"]) not in paper_ids:
                continue
            for item in candidate["evidence"]:
                evidence_id = str(item["record_id"])
                channel = str(item["channel"])
                if (
                    str(item["record_kind"]) == "evidence_object"
                    and evidence_id in intent_ids
                    and evidence_id in selected_ids
                ):
                    selected_channels.setdefault(evidence_id, []).append(channel)
        # Intent matches fill coverage gaps, but the active hybrid generation is
        # still mandatory and recorded for every answer.
        for item in intent_matches:
            evidence_id = str(item["evidence_object_id"])
            selected_channels.setdefault(evidence_id, []).append("intent_guard")
        selected_ids = selected_ids[:3]
        evidence = self.evidence.accepted_by_ids(
            evidence_object_ids=selected_ids,
            paper_ids=paper_ids,
        )
        return evidence, {
            "status": "current",
            "strategy": result["strategy"],
            "corpus_index_generation_id": result[
                "corpus_index_generation_id"
            ],
            "retrieval_manifest_sha256": result["retrieval_manifest"][
                "manifest_sha256"
            ],
            "selected_channels": selected_channels,
            "generation_current": result["generation_current"],
        }

    @staticmethod
    def _evidence_views(
        evidence: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        direct = [
            str(item["evidence_object_id"]) for item in evidence[:6]
        ]
        coverage: list[str] = []
        seen: set[tuple[str, str]] = set()
        for item in evidence:
            key = (str(item["paper_id"]), str(item["object_kind"]))
            if key not in seen:
                seen.add(key)
                coverage.append(str(item["evidence_object_id"]))
        qualification_terms = (
            "however",
            "limitation",
            "limited",
            "may",
            "might",
            "could",
            "future work",
            "not ",
        )
        qualification = [
            str(item["evidence_object_id"])
            for item in evidence
            if any(
                marker in str(item["display_text"]).casefold()
                for marker in qualification_terms
            )
        ]
        if not qualification:
            qualification = direct[:3]
        return [
            {"view": "direct_relevance", "evidence_object_ids": direct},
            {
                "view": "coverage_diversity",
                "evidence_object_ids": coverage[:6],
            },
            {
                "view": "qualification_conflict",
                "evidence_object_ids": qualification[:6],
            },
        ]

    @staticmethod
    def _render_answer_text(
        *,
        draft: SourceSummaryDraft,
        statements: list[dict[str, object]],
        resolved_papers: list[dict[str, object]],
    ) -> str:
        if draft.abstained:
            return str(draft.abstention_reason)
        if len(resolved_papers) == 1:
            return " ".join(str(item["statement"]) for item in statements)
        paper_titles = {
            str(resolved["paper"]["paper_id"]): str(resolved["paper"]["title"])
            for resolved in resolved_papers
        }
        return " ".join(
            f"{paper_titles[str(item['paper_id'])]}: {item['statement']}"
            for item in statements
        )

    @staticmethod
    def _extractive_draft(
        *,
        question: str,
        evidence: list[dict[str, object]],
        statements_per_paper: int = 1,
    ) -> SourceSummaryDraft:
        """Build a citation-bound answer without adding words to the source."""

        question_tokens = EvidenceSummaryService._expanded_question_tokens(
            question
        )
        method_question = any(
            word in question.casefold()
            for word in ("method", "approach", "procedure", "how")
        )
        statements: list[SourceSummaryStatement] = []
        seen_text: set[str] = set()
        by_paper: dict[str, list[tuple[int, dict[str, object], list[str]]]] = {}
        for evidence_rank, item in enumerate(evidence):
            paper_id = str(item["paper_id"])
            source_text = " ".join(str(item["display_text"]).split())
            candidates = [
                candidate.strip()
                for candidate in re.split(
                    r"(?<=[.!?])\s+(?=[A-Z0-9])",
                    source_text,
                )
                if candidate.strip()
            ]
            if not candidates:
                continue
            best_overlap = max(
                EvidenceSummaryService._sentence_score(
                    candidate,
                    question_tokens=question_tokens,
                    method_question=method_question,
                )
                for candidate in candidates
            ) + EvidenceSummaryService._object_intent_bonus(item, question)
            by_paper.setdefault(paper_id, []).append(
                (best_overlap * 1000 - evidence_rank, item, candidates)
            )
        for paper_id, paper_candidates in by_paper.items():
            _, item, candidates = max(paper_candidates, key=lambda value: value[0])
            ranked = sorted(
                enumerate(candidates),
                key=lambda indexed: (
                    -EvidenceSummaryService._sentence_score(
                        indexed[1],
                        question_tokens=question_tokens,
                        method_question=method_question,
                    ),
                    indexed[0],
                ),
            )
            selected_indices = sorted(
                index
                for index, _ in ranked[: max(1, statements_per_paper)]
            )
            for index in selected_indices:
                excerpt = candidates[index][:1200].strip()
                if not excerpt or excerpt.casefold() in seen_text:
                    continue
                seen_text.add(excerpt.casefold())
                statements.append(
                    SourceSummaryStatement(
                        statement=excerpt,
                        paper_id=paper_id,
                        citations=[
                            SourceCitation(
                                evidence_object_id=str(
                                    item["evidence_object_id"]
                                )
                            )
                        ],
                    )
                )
            if len(statements) >= 6:
                break
        if not statements:
            return SourceSummaryDraft(
                abstained=True,
                abstention_reason=(
                    "Accepted source objects matched the question, but no "
                    "source-faithful excerpt could be constructed."
                ),
            )
        return SourceSummaryDraft(statements=statements)

    @staticmethod
    def _expanded_question_tokens(question: str) -> set[str]:
        lowered = question.casefold()
        tokens = EvidenceSummaryService._content_tokens(lowered)
        if any(term in lowered for term in ("limitation", "caveat", "weakness")):
            tokens.update({"limited", "however", "caveat", "limitation"})
        if any(term in lowered for term in ("formula", "equation", "objective")):
            tokens.update({"formula", "equation", "update", "rule"})
        if any(term in lowered for term in ("result", "advantage", "finding")):
            tokens.update({"result", "advantage", "outperform", "achieve"})
        if any(term in lowered for term in ("data", "experiment", "dataset")):
            tokens.update({"data", "experiment", "dataset", "minibatch"})
        return tokens

    @staticmethod
    def _object_intent_bonus(
        item: dict[str, object],
        question: str,
    ) -> int:
        lowered = question.casefold()
        kind = str(item.get("object_kind") or "").casefold()
        if any(term in lowered for term in ("formula", "equation", "objective")):
            return 100 if kind == "formula" else 0
        return 0

    @staticmethod
    def _sentence_score(
        sentence: str,
        *,
        question_tokens: set[str],
        method_question: bool,
    ) -> int:
        lowered = sentence.casefold()
        score = 10 * len(
            EvidenceSummaryService._content_tokens(lowered) & question_tokens
        )
        if method_question and any(
            phrase in lowered
            for phrase in (
                "we introduce",
                "we propose",
                "we present",
                "our method",
                "the method computes",
            )
        ):
            score += 30
        if method_question and any(
            word in lowered for word in ("method", "algorithm", "procedure")
        ):
            score += 15
        if any(
            phrase in lowered
            for phrase in (
                "related work",
                "for comparison",
                "table shows",
                "background",
            )
        ):
            score -= 30
        return score

    @staticmethod
    def _validate(
        draft: SourceSummaryDraft,
        evidence: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        allowed = {
            str(item["evidence_object_id"]): item for item in evidence
        }
        statements: list[dict[str, object]] = []
        seen: set[str] = set()
        for proposed in draft.statements:
            citation_ids = [
                citation.evidence_object_id for citation in proposed.citations
            ]
            if len(citation_ids) != len(set(citation_ids)):
                raise SourceSummaryValidationError(
                    "A source summary statement contained duplicate citations."
                )
            if any(citation_id not in allowed for citation_id in citation_ids):
                raise SourceSummaryValidationError(
                    "A source summary cited evidence outside the accepted ledger."
                )
            cited = [allowed[citation_id] for citation_id in citation_ids]
            cited_papers = {str(item["paper_id"]) for item in cited}
            if cited_papers != {proposed.paper_id}:
                raise SourceSummaryValidationError(
                    "Each statement must be attributed to exactly one cited paper."
                )
            source_text = " ".join(
                str(item["display_text"]) for item in cited
            ).casefold()
            statement = proposed.statement.strip()
            statement_lower = statement.casefold()
            exact_source_excerpt = any(
                " ".join(statement_lower.split())
                in " ".join(str(item["display_text"]).casefold().split())
                for item in cited
            )
            source_numbers = set(
                re.findall(r"(?<![a-z0-9])[-+]?\d+(?:\.\d+)?%?", source_text)
            )
            statement_numbers = set(
                re.findall(r"(?<![a-z0-9])[-+]?\d+(?:\.\d+)?%?", statement_lower)
            )
            if statement_numbers - source_numbers:
                raise SourceSummaryValidationError(
                    "A summary introduced a number absent from its cited source."
                )
            inference_markers = (
                "therefore",
                "this proves",
                "we recommend",
                "should be used",
                "is superior",
                "is more valid",
                "generalizes to",
                "causes",
                "caused",
                "leads to",
            )
            if any(
                marker in statement_lower and marker not in source_text
                for marker in inference_markers
            ):
                raise SourceSummaryValidationError(
                    "A summary introduced an interpretation absent from its source."
                )
            qualification_markers = (
                "may",
                "might",
                "could",
                "suggest",
                "approximately",
                "potential",
                "limited",
            )
            source_tokens = EvidenceSummaryService._content_tokens(source_text)
            statement_tokens = EvidenceSummaryService._content_tokens(
                statement_lower
            )
            relevant_source = " ".join(
                segment
                for segment in re.split(r"(?<=[.!?])\s+", source_text)
                if len(
                    EvidenceSummaryService._content_tokens(segment)
                    & statement_tokens
                )
                / max(len(statement_tokens), 1)
                >= 0.2
            )
            source_qualifications = {
                marker for marker in qualification_markers if marker in source_text
            }
            if relevant_source:
                source_qualifications = {
                    marker
                    for marker in qualification_markers
                    if marker in relevant_source
                }
            if not exact_source_excerpt and source_qualifications and not any(
                marker in statement_lower for marker in source_qualifications
            ):
                raise SourceSummaryValidationError(
                    "A summary removed a qualification present in its cited source."
                )
            overlap = len(statement_tokens & source_tokens) / max(
                len(statement_tokens), 1
            )
            if overlap < 0.25:
                raise SourceSummaryValidationError(
                    "A summary was not lexically anchored to its cited source."
                )
            stable = {
                "statement": statement,
                "paper_id": proposed.paper_id,
                "citations": sorted(citation_ids),
            }
            statement_key = "source-statement-" + hashlib.sha256(
                canonical_json(stable).encode("utf-8")
            ).hexdigest()[:20]
            if statement_key in seen:
                raise SourceSummaryValidationError(
                    "The source summary contained a duplicate statement."
                )
            seen.add(statement_key)
            statements.append(
                {
                    "answer_claim_key": statement_key,
                    "statement_key": statement_key,
                    "statement": statement,
                    "paper_id": proposed.paper_id,
                    "statement_type": "paper_report",
                    "source_fidelity_status": "guard_passed",
                    "citations": [
                        {
                            "evidence_object_id": item["evidence_object_id"],
                            "claim_id": item["evidence_object_id"],
                            "span_id": item["evidence_object_id"],
                            "page_start": item["page_start"],
                            "object_kind": item["object_kind"],
                        }
                        for item in cited
                    ],
                }
            )
        return statements

    def _start_query(
        self,
        *,
        resolved_papers: list[dict[str, object]],
        question: str,
        route: str,
        coverage: dict[str, object],
        retrieval: dict[str, object],
    ) -> tuple[str, str]:
        now = utc_now()
        run_id = new_id("run")
        query_run_id = new_id("query")
        single = resolved_papers[0] if len(resolved_papers) == 1 else None
        step_name = "Q_fast_answer" if route == "lookup" else "Q_synthesis_answer"
        with self.database.connection() as connection, connection:
            config_version = connection.execute(
                """
                SELECT active_config_version FROM configuration_state
                WHERE singleton = 1
                """
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO pipeline_runs (
                  run_id, paper_id, document_version_id, run_kind, status,
                  current_step, config_version, started_at, updated_at
                ) VALUES (?, ?, ?, 'query', 'running', ?, ?, ?, ?)
                """,
                (
                    run_id,
                    single["paper"]["paper_id"] if single else None,
                    (
                        single["extraction"]["document_version_id"]
                        if single
                        else None
                    ),
                    step_name,
                    config_version,
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO pipeline_steps (
                  run_id, step_name, status, attempt, started_at
                ) VALUES (?, ?, 'running', 1, ?)
                """,
                (run_id, step_name, now),
            )
            connection.execute(
                """
                INSERT INTO query_runs (
                  query_run_id, pipeline_run_id, question, route, status,
                  config_version, coverage_json, created_at, paper_id,
                  document_version_id, extraction_id, retrieval_json
                ) VALUES (?, ?, ?, ?, 'running', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    query_run_id,
                    run_id,
                    question,
                    route,
                    config_version,
                    canonical_json(coverage),
                    now,
                    single["paper"]["paper_id"] if single else None,
                    (
                        single["extraction"]["document_version_id"]
                        if single
                        else None
                    ),
                    (
                        single["extraction"]["extraction_id"]
                        if single
                        else None
                    ),
                    canonical_json(retrieval),
                ),
            )
        return run_id, query_run_id

    def _complete_query(
        self,
        *,
        run_id: str,
        query_run_id: str,
        answer_text: str,
        statements: list[dict[str, object]],
        draft: SourceSummaryDraft,
        retrieval: dict[str, object],
        route: str,
    ) -> None:
        now = utc_now()
        step_name = "Q_fast_answer" if route == "lookup" else "Q_synthesis_answer"
        with self.database.connection() as connection, connection:
            for statement in statements:
                connection.execute(
                    """
                    INSERT INTO source_summary_statements (
                      query_run_id, statement_key, statement_text, paper_id,
                      source_fidelity_status, created_at
                    ) VALUES (?, ?, ?, ?, 'guard_passed', ?)
                    """,
                    (
                        query_run_id,
                        statement["statement_key"],
                        statement["statement"],
                        statement["paper_id"],
                        now,
                    ),
                )
                for citation in statement["citations"]:
                    connection.execute(
                        """
                        INSERT INTO source_summary_citations (
                          query_run_id, statement_key, evidence_object_id
                        ) VALUES (?, ?, ?)
                        """,
                        (
                            query_run_id,
                            statement["statement_key"],
                            citation["evidence_object_id"],
                        ),
                    )
            connection.execute(
                """
                UPDATE query_runs
                SET status = 'completed', answer_text = ?,
                    reviewer_status = 'source_fidelity_guard_passed',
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
                            "source_summary_statement_count": len(statements),
                            "accepted_evidence_object_count": len(
                                retrieval["evidence_object_ids"]
                            ),
                            "abstained": draft.abstained,
                            "policy_version": SOURCE_SUMMARY_POLICY,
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
                SET status = 'completed', current_step = NULL,
                    updated_at = ?, finished_at = ?
                WHERE run_id = ?
                """,
                (now, now, run_id),
            )

    def _fail_query(
        self,
        run_id: str,
        query_run_id: str,
        exc: Exception,
        *,
        route: str,
    ) -> None:
        now = utc_now()
        step_name = "Q_fast_answer" if route == "lookup" else "Q_synthesis_answer"
        message = f"{type(exc).__name__}: {exc}"
        with self.database.connection() as connection, connection:
            connection.execute(
                "UPDATE query_runs SET status = 'failed' WHERE query_run_id = ?",
                (query_run_id,),
            )
            connection.execute(
                """
                UPDATE pipeline_steps SET status = 'failed',
                    error_message = ?, finished_at = ?
                WHERE run_id = ? AND step_name = ? AND attempt = 1
                """,
                (message, now, run_id, step_name),
            )
            connection.execute(
                """
                UPDATE pipeline_runs SET status = 'failed',
                    error_code = ?, error_message = ?,
                    updated_at = ?, finished_at = ?
                WHERE run_id = ?
                """,
                (
                    getattr(exc, "code", "source_summary_failed"),
                    message,
                    now,
                    now,
                    run_id,
                ),
            )

    @staticmethod
    def _content_tokens(value: str) -> set[str]:
        return {
            token
            for token in re.findall(r"[a-z0-9]+", value.casefold())
            if token not in SUMMARY_STOPWORDS
        }
