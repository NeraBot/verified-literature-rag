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
from verified_rag.query_transformation import DeterministicQueryTransformer
from verified_rag.retrieval import (
    CorpusIndexUnavailable,
    CorpusRetrievalService,
    EmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
)

SOURCE_SUMMARY_POLICY = "contextual-atomic-ledger-v4"
SOURCE_SUMMARY_SOFT_TIMEOUT_SECONDS = 54.0
SOURCE_SUMMARY_MIN_CONTEXT_TOKENS = 4096
SOURCE_SUMMARY_MAX_CONTEXT_TOKENS = 8192
SOURCE_SUMMARY_MAX_OUTPUT_TOKENS = 2048
CONTEXTUAL_ALPHA_BLOCKED_MODELS = {
    "qwen3.5:4b-q4_K_M",
    "qwen3.5:9b-q4_K_M",
    "qwen3.5:27b-q4_K_M",
}
SUMMARY_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "did",
    "do",
    "does",
    "for",
    "from",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "paper",
    "papers",
    "reports",
    "study",
    "that",
    "the",
    "their",
    "these",
    "this",
    "those",
    "to",
    "use",
    "used",
    "was",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "why",
    "with",
}


class StrictSourceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceCitation(StrictSourceModel):
    evidence_object_id: str = Field(min_length=1)
    supporting_quote: str | None = Field(default=None, min_length=1, max_length=2000)


class SourceSummaryStatement(StrictSourceModel):
    statement: str = Field(min_length=1, max_length=1200)
    paper_id: str = Field(min_length=1)
    summary_mode: Literal["contextual_paraphrase", "source_excerpt"] = (
        "source_excerpt"
    )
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
        views: list[dict[str, object]],
    ) -> SourceSummaryDraft | SourceSummaryGeneration: ...


class SourceSummaryError(RuntimeError):
    code = "source_summary_failed"
    http_status = 502

    def __init__(self, message: str, *, request_attempted: bool = False) -> None:
        super().__init__(message)
        self.request_attempted = request_attempted


class SourceSummaryValidationError(SourceSummaryError):
    code = "source_summary_validation_failed"


class SourceSummaryUnavailable(SourceSummaryError):
    code = "source_summary_unavailable"
    http_status = 503


class OpenAICompatibleSourceSummaryProvider:
    """One bounded local call that contextualizes accepted source objects."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        allow_uncertified_model: bool = False,
    ) -> None:
        self.settings = settings
        self.transport = transport
        self.allow_uncertified_model = allow_uncertified_model

    def summarize(
        self,
        *,
        question: str,
        evidence: list[dict[str, object]],
        views: list[dict[str, object]],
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
        if (
            endpoint.model in CONTEXTUAL_ALPHA_BLOCKED_MODELS
            and not self.allow_uncertified_model
        ):
            raise SourceSummaryUnavailable(
                f"{endpoint.model} did not pass the 120-second contextual "
                "atomic-ledger alpha gate; using deterministic cited excerpts."
            )
        schema = SourceSummaryDraft.model_json_schema()
        allowed_ids = [str(item["evidence_object_id"]) for item in evidence]
        schema["$defs"]["SourceCitation"]["properties"]["evidence_object_id"][
            "enum"
        ] = allowed_ids
        allowed_papers = sorted({str(item["paper_id"]) for item in evidence})
        schema["$defs"]["SourceSummaryStatement"]["properties"]["paper_id"]["enum"] = (
            allowed_papers
        )
        payload = [
            {
                "evidence_object_id": item["evidence_object_id"],
                "paper_id": item["paper_id"],
                "paper_title": item["title"],
                "object_kind": item["object_kind"],
                "page_start": item["page_start"],
                "page_end": item["page_end"],
                "source_text": str(item["display_text"])[:600],
            }
            for item in evidence
        ]
        prompt = (
            "Create a concise contextual summary using only accepted_sources. "
            "The deterministic evidence_views identify direct relevance, coverage "
            "diversity, and qualifications or conflicts; use all three perspectives "
            "when deciding what the answer must cover. Return atomic claims: each "
            "statement must express one source-supported fact in clear contextual "
            "language, set summary_mode to contextual_paraphrase, attribute it to "
            "exactly one paper_id, and cite one or more evidence_object_ids from "
            "that same paper. Every citation must include supporting_quote copied "
            "verbatim as one contiguous excerpt from that citation's source_text. "
            "The contextual statement may paraphrase the supporting quote, but it "
            "must preserve all numbers, units, operators, direction, negation, "
            "uncertainty, limitations, and qualifications. Never introduce a "
            "mechanism, conclusion, comparison, recommendation, or causal claim "
            "that is absent from the supporting quotes. For multi-paper questions, "
            "return separately attributed atomic claims rather than inventing a "
            "cross-paper conclusion. Keep the answer focused and normally return "
            "one to three claims for one paper or one claim per relevant paper. "
            "Abstain if the sources do not explicitly answer the question.\n"
            + canonical_json(
                {
                    "question": question,
                    "deterministic_evidence_views": views,
                    "accepted_sources": payload,
                }
            )
        )
        context_tokens = self._context_tokens(
            system_prompt=(
                "You are a source-faithful research contextualizer, not an "
                "interpreter. Use only accepted local evidence. Apply high "
                "reasoning rigor, but finish internal analysis within 400 tokens "
                "so the required atomic-claim schema is returned within budget."
            ),
            user_prompt=prompt,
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
                            "You are a source-faithful research contextualizer, not "
                            "an interpreter. Use only accepted local evidence. "
                            "Apply high reasoning rigor, but finish internal analysis "
                            "within 400 tokens so the required atomic-claim schema "
                            "is returned within budget."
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
                context_tokens_override=context_tokens,
            )
            raw_content = completion.envelope["choices"][0]["message"]["content"]
            if raw_content is None or (
                isinstance(raw_content, str) and not raw_content.strip()
            ):
                raise ValueError(
                    "The source adjudicator returned no final payload "
                    f"(finish_reason={completion.envelope['choices'][0].get('finish_reason')})."
                )
            envelope = (
                json.loads(raw_content) if isinstance(raw_content, str) else raw_content
            )
            if completion.protocol == "ollama_native_chat":
                envelope = normalize_ollama_optional_strings(envelope)
            draft = SourceSummaryDraft.model_validate(envelope)
        except httpx.HTTPError as exc:
            raise SourceSummaryUnavailable(
                "The local source summarizer did not complete within the "
                "55-second soft generation budget.",
                request_attempted=True,
            ) from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise SourceSummaryValidationError(
                f"The local source summarizer returned an invalid payload: {exc}",
                request_attempted=True,
            ) from exc
        return SourceSummaryGeneration(
            draft=draft,
            trace={
                "provider_protocol": completion.protocol,
                "request_controls": completion.request_controls,
                "usage": completion.envelope.get("usage", {}),
                "model_called": True,
                "policy_version": SOURCE_SUMMARY_POLICY,
                "evidence_object_count": len(evidence),
                "evidence_view_count": len(views),
                "summary_mode": "contextual_atomic_claims",
                "context_tokens": context_tokens,
                "soft_timeout_seconds": SOURCE_SUMMARY_SOFT_TIMEOUT_SECONDS,
                "hard_timeout_seconds": 120,
                "off_device_request_count": 0,
            },
        )

    @staticmethod
    def _context_tokens(*, system_prompt: str, user_prompt: str) -> int:
        """Allocate context to the actual evidence rather than the profile maximum."""

        estimated_prompt_tokens = (len(system_prompt) + len(user_prompt) + 3) // 4
        required = (
            estimated_prompt_tokens
            + SOURCE_SUMMARY_MAX_OUTPUT_TOKENS
            + 512
        )
        rounded = ((required + 1023) // 1024) * 1024
        return max(
            SOURCE_SUMMARY_MIN_CONTEXT_TOKENS,
            min(SOURCE_SUMMARY_MAX_CONTEXT_TOKENS, rounded),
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
            "evidence_object_ids": [item["evidence_object_id"] for item in evidence],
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
                model_request_attempted = False
                try:
                    generated = self.provider.summarize(
                        question=question,
                        evidence=evidence,
                        views=views,
                    )
                    if isinstance(generated, SourceSummaryGeneration):
                        draft = generated.draft
                        retrieval["synthesis_trace"] = generated.trace
                        model_request_attempted = bool(
                            generated.trace.get("model_called")
                        )
                    else:
                        draft = generated
                        model_request_attempted = True
                        retrieval["synthesis_trace"] = {
                            "provider": type(self.provider).__name__,
                            "model_called": True,
                            "policy_version": SOURCE_SUMMARY_POLICY,
                        }
                    statements = self._validate(draft, evidence)
                    retrieval["synthesis_adjudication"] = {
                        "format": "deterministic-atomic-claim-ledger-v1",
                        "status": ("abstained" if draft.abstained else "accepted"),
                        "model_request_count": int(
                            bool(retrieval["synthesis_trace"].get("model_called"))
                        ),
                        "deterministic_guard": "atomic_ledger_passed",
                        "contextual_claim_count": sum(
                            item["summary_mode"] == "contextual_paraphrase"
                            for item in statements
                        ),
                    }
                except SourceSummaryError as exc:
                    request_attempted = exc.request_attempted or model_request_attempted
                    draft = self._extractive_draft(
                        question=question,
                        evidence=evidence,
                        statements_per_paper=(
                            2
                            if len(paper_ids) == 1
                            and (
                                self._is_method_question(question.casefold())
                                or any(
                                    term in question.casefold()
                                    for term in (
                                        "formula",
                                        "formulas",
                                        "equation",
                                        "equations",
                                    )
                                )
                            )
                            else 1
                        ),
                    )
                    statements = self._validate(draft, evidence)
                    retrieval["synthesis_trace"] = {
                        "provider": type(self.provider).__name__,
                        "model_called": request_attempted,
                        "model_request_attempted": request_attempted,
                        "model_result": "unavailable_or_guard_rejected",
                        "model_error_code": exc.code,
                        "model_error_message": str(exc),
                        "deterministic_fallback": True,
                        "policy_version": SOURCE_SUMMARY_POLICY,
                        "off_device_request_count": 0,
                    }
                    retrieval["synthesis_adjudication"] = {
                        "format": "deterministic-atomic-claim-ledger-v1",
                        "status": (
                            "fallback_abstained"
                            if draft.abstained
                            else "fallback_accepted"
                        ),
                        "model_request_count": int(request_attempted),
                        "deterministic_guard": "atomic_ledger_passed",
                        "contextual_claim_count": 0,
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
        contextual = any(
            item["summary_mode"] == "contextual_paraphrase"
            for item in statements
        )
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
            "trust_label": (
                "contextual_atomic_ledger_summary"
                if contextual
                else "citation_bound_source_summary"
            ),
            "summary_mode": (
                "contextual_atomic_claims"
                if contextual
                else "extractive_fallback"
            ),
            "retrieval": retrieval,
            "suggested_questions": [],
        }

    def _hybrid_evidence(
        self,
        *,
        question: str,
        paper_ids: list[str],
    ) -> tuple[list[dict[str, object]], dict[str, object]]:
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
        transformations = list(
            (result.get("query_transformation") or {}).get("transformations") or []
        )
        query_forms = [("original", question)]
        query_forms.extend(
            (str(item["transformation_id"]), str(item["query"]))
            for item in transformations
        )
        score_buckets: dict[str, dict[str, dict[str, float]]] = {
            paper_id: {} for paper_id in paper_ids
        }
        intent_rankings: dict[str, list[list[str]]] = {
            paper_id: [] for paper_id in paper_ids
        }
        selected_channels: dict[str, list[str]] = {}
        for query_id, query_text in query_forms:
            intent_matches = self.evidence.search(
                question=query_text,
                paper_ids=paper_ids,
                per_paper_limit=12,
            )
            query_weight = 1.0 if query_id == "original" else 0.9
            ranks_by_paper = {paper_id: 0 for paper_id in paper_ids}
            query_ids_by_paper = {paper_id: [] for paper_id in paper_ids}
            for item in intent_matches:
                evidence_id = str(item["evidence_object_id"])
                paper_id = str(item["paper_id"])
                query_ids_by_paper[paper_id].append(evidence_id)
                ranks_by_paper[paper_id] += 1
                buckets = score_buckets[paper_id].setdefault(evidence_id, {})
                buckets["intent"] = max(
                    buckets.get("intent", 0.0),
                    query_weight / (60 + ranks_by_paper[paper_id]),
                )
                selected_channels.setdefault(evidence_id, []).append(
                    (
                        "intent_guard"
                        if query_id == "original"
                        else f"{query_id}::intent_guard"
                    )
                )
            for paper_id, evidence_ids in query_ids_by_paper.items():
                if evidence_ids:
                    intent_rankings[paper_id].append(evidence_ids)
        strict_object_query = any(
            term in question.casefold()
            for term in (
                "formula",
                "formulas",
                "equation",
                "equations",
                "table",
                "tables",
                "abstract",
            )
        )
        for candidate in result["candidates"]:
            candidate_paper_id = str(candidate["paper_id"])
            if candidate_paper_id not in paper_ids:
                continue
            for rank, item in enumerate(candidate["evidence"], start=1):
                evidence_id = str(item["record_id"])
                channel = str(item["channel"])
                if str(item["record_kind"]) != "evidence_object":
                    continue
                selected_channels.setdefault(evidence_id, []).append(channel)
                query_weight = 0.9 if "::" in channel else 1.0
                base_channel = channel.split("::", 1)[-1]
                if "lexical" in base_channel:
                    bucket = "lexical"
                elif "dense" in base_channel:
                    bucket = "dense"
                else:
                    bucket = base_channel
                buckets = score_buckets[candidate_paper_id].setdefault(evidence_id, {})
                buckets[bucket] = max(
                    buckets.get(bucket, 0.0),
                    query_weight / (60 + rank),
                )

        # Select evidence fairly across papers after fusing original,
        # transformed, lexical, and dense nominations by evidence object.
        max_per_paper = 8 if len(paper_ids) == 1 else 2
        max_total = 8 if len(paper_ids) == 1 else min(8, len(paper_ids) * 2)
        ranked_by_paper: dict[str, list[str]] = {}
        for paper_id, paper_scores in score_buckets.items():
            fused = [
                evidence_id
                for evidence_id, _score in sorted(
                    (
                        (evidence_id, sum(buckets.values()))
                        for evidence_id, buckets in paper_scores.items()
                    ),
                    key=lambda pair: (-pair[1], pair[0]),
                )
            ]
            intent_priority: list[str] = []
            for rank in range(4):
                for ranking in intent_rankings[paper_id]:
                    if rank < len(ranking) and ranking[rank] not in intent_priority:
                        intent_priority.append(ranking[rank])
            dense = [
                evidence_id
                for evidence_id, buckets in paper_scores.items()
                if "dense" in buckets
            ]
            dense.sort(
                key=lambda evidence_id: (
                    -paper_scores[evidence_id]["dense"],
                    evidence_id,
                )
            )
            lexical = [
                evidence_id
                for evidence_id, buckets in paper_scores.items()
                if "lexical" in buckets
            ]
            lexical.sort(
                key=lambda evidence_id: (
                    -paper_scores[evidence_id]["lexical"],
                    evidence_id,
                )
            )
            if len(paper_ids) == 1:
                ordered = [*intent_priority, *dense, *lexical, *fused]
            else:
                ordered = [
                    *(intent_priority[:2]),
                    *(dense[:1]),
                    *(lexical[:1]),
                    *intent_priority[2:],
                    *fused,
                ]
            ranked_by_paper[paper_id] = list(dict.fromkeys(ordered))
        candidate_ids: list[str] = []
        for rank in range(24):
            for paper_id in paper_ids:
                candidates = ranked_by_paper.get(paper_id, [])
                if rank < len(candidates):
                    candidate_ids.append(candidates[rank])
        candidate_evidence = self.evidence.accepted_by_ids(
            evidence_object_ids=candidate_ids,
            paper_ids=paper_ids,
        )
        evidence_by_id = {
            str(item["evidence_object_id"]): item for item in candidate_evidence
        }
        if strict_object_query:
            evidence_by_id = {
                evidence_id: item
                for evidence_id, item in evidence_by_id.items()
                if self._matches_strict_object_query(item, question)
            }
        selected_ids: list[str] = []
        for rank in range(max_per_paper):
            for paper_id in paper_ids:
                candidates = [
                    evidence_id
                    for evidence_id in ranked_by_paper.get(paper_id, [])
                    if evidence_id in evidence_by_id
                ]
                if rank < len(candidates):
                    selected_ids.append(candidates[rank])
                    if len(selected_ids) >= max_total:
                        break
            if len(selected_ids) >= max_total:
                break
        evidence = [evidence_by_id[evidence_id] for evidence_id in selected_ids]
        return evidence, {
            "status": "current",
            "strategy": result["strategy"],
            "corpus_index_generation_id": result["corpus_index_generation_id"],
            "retrieval_manifest_sha256": result["retrieval_manifest"][
                "manifest_sha256"
            ],
            "selected_channels": {
                evidence_id: selected_channels.get(evidence_id, [])
                for evidence_id in selected_ids
            },
            "query_transformation": result.get("query_transformation"),
            "generation_current": result["generation_current"],
        }

    @staticmethod
    def _matches_strict_object_query(
        item: dict[str, object],
        question: str,
    ) -> bool:
        lowered = question.casefold()
        kind = str(item.get("object_kind") or "").casefold()
        text = str(item.get("display_text") or "")
        if "abstract" in lowered:
            payload = item.get("canonical_payload")
            return "abstract" in json.dumps(payload or {}).casefold()
        if any(term in lowered for term in ("table", "tables")):
            return kind == "table"
        if any(
            term in lowered
            for term in (
                "formula",
                "formulas",
                "equation",
                "equations",
                "objective",
                "objectives",
            )
        ):
            if kind == "formula":
                return True
            return bool(
                re.search(
                    r"(?:=|\u2208|\u2264|\u2265|"
                    r"\b(?:log|softmax|argmin|max|min)\s*\()",
                    text,
                    flags=re.IGNORECASE,
                )
            )
        return True

    @staticmethod
    def _evidence_views(
        evidence: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        direct = [str(item["evidence_object_id"]) for item in evidence[:6]]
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

        question_tokens = EvidenceSummaryService._expanded_question_tokens(question)
        lowered_question = question.casefold()
        method_question = EvidenceSummaryService._is_method_question(lowered_question)
        transformations = DeterministicQueryTransformer().transform(question)
        specificity_source = next(
            (
                transformation.query
                for transformation in transformations
                if transformation.transformation_type == "intent_typo_correction"
            ),
            question,
        )
        specificity_tokens = EvidenceSummaryService._content_tokens(
            specificity_source
        ) - {
            "answer",
            "approach",
            "approaches",
            "across",
            "benchmark",
            "benchmarks",
            "compare",
            "comparison",
            "corpus",
            "data",
            "dataset",
            "datasets",
            "describe",
            "difference",
            "differences",
            "each",
            "explain",
            "finding",
            "findings",
            "formula",
            "formulas",
            "main",
            "method",
            "methods",
            "report",
            "reported",
            "result",
            "results",
            "sample",
            "samples",
            "summarize",
        }
        evidence_tokens: set[str] = set()
        for item in evidence:
            evidence_tokens.update(
                EvidenceSummaryService._content_tokens(
                    str(item.get("display_text") or "")
                )
            )
            evidence_tokens.update(
                EvidenceSummaryService._content_tokens(
                    str(item.get("title") or "")
                )
            )
        if specificity_tokens and not specificity_tokens & evidence_tokens:
            return SourceSummaryDraft(
                abstained=True,
                abstention_reason=(
                    "No accepted source object explicitly matched the question."
                ),
            )
        statements: list[SourceSummaryStatement] = []
        seen_text: set[str] = set()
        by_paper: dict[
            str,
            list[tuple[int, int, int, dict[str, object], str]],
        ] = {}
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
            object_bonus = EvidenceSummaryService._object_intent_bonus(item, question)
            for sentence_rank, candidate in enumerate(candidates):
                score = EvidenceSummaryService._sentence_score(
                    candidate,
                    question_tokens=question_tokens,
                    method_question=method_question,
                ) + EvidenceSummaryService._sentence_intent_bonus(candidate, question)
                by_paper.setdefault(paper_id, []).append(
                    (
                        score + object_bonus,
                        evidence_rank,
                        sentence_rank,
                        item,
                        candidate,
                    )
                )
        for paper_id, paper_candidates in by_paper.items():
            ranked = sorted(
                paper_candidates,
                key=lambda value: (
                    -value[0],
                    value[1],
                    value[2],
                    str(value[3]["evidence_object_id"]),
                ),
            )
            selected_count = 0
            for _score, _evidence_rank, _sentence_rank, item, candidate in ranked:
                excerpt = candidate[:1200].strip()
                if not excerpt or excerpt.casefold() in seen_text:
                    continue
                seen_text.add(excerpt.casefold())
                statements.append(
                    SourceSummaryStatement(
                        statement=excerpt,
                        paper_id=paper_id,
                        summary_mode="source_excerpt",
                        citations=[
                            SourceCitation(
                                evidence_object_id=str(item["evidence_object_id"]),
                                supporting_quote=excerpt,
                            )
                        ],
                    )
                )
                selected_count += 1
                if selected_count >= max(1, statements_per_paper):
                    break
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
        for transformation in DeterministicQueryTransformer().transform(question):
            tokens.update(
                EvidenceSummaryService._content_tokens(transformation.query.casefold())
            )
        if any(term in lowered for term in ("limitation", "caveat", "weakness")):
            tokens.update({"limited", "however", "caveat", "limitation"})
        if any(
            term in lowered
            for term in (
                "formula",
                "formulas",
                "equation",
                "equations",
                "objective",
                "objectives",
            )
        ):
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
        if any(
            term in lowered
            for term in (
                "formula",
                "formulas",
                "equation",
                "equations",
                "objective",
                "objectives",
            )
        ):
            return 100 if kind == "formula" else 0
        if any(term in lowered for term in ("table", "tables")):
            return 100 if kind == "table" else 0
        if EvidenceSummaryService._is_method_question(lowered):
            return int(
                10
                * EvidenceObjectService._centrality_score(
                    item,
                    method_question=True,
                )
            )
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
            score += 60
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
    def _sentence_intent_bonus(sentence: str, question: str) -> int:
        lowered = sentence.casefold()
        lowered_question = " ".join(
            [
                question.casefold(),
                *[
                    transformation.query.casefold()
                    for transformation in DeterministicQueryTransformer().transform(
                        question
                    )
                ],
            ]
        )
        score = 0
        method_question = EvidenceSummaryService._is_method_question(lowered_question)
        if method_question and any(
            marker in lowered
            for marker in (
                " using ",
                " uses ",
                " by ",
                "pre-training objective",
                "training objective",
                "algorithm",
                "trained on",
                "pre-train for",
                "pretrain for",
                "computes",
            )
        ):
            score += 30
        if any(
            term in lowered_question
            for term in ("result", "results", "finding", "performance", "outcome")
        ):
            if re.search(r"\d", sentence) and any(
                marker in lowered
                for marker in (
                    "score",
                    "accuracy",
                    "f1",
                    "improvement",
                    "outperform",
                    "state-of-the-art",
                    "result",
                )
            ):
                score += 35
            if any(
                marker in lowered
                for marker in (
                    "we achieve",
                    "we achieved",
                    "we obtain",
                    "we obtained",
                    "our results",
                    "our model",
                    "our method",
                )
            ):
                score += 35
            if lowered.startswith(("recent evidence", "previous work", "prior work")):
                score -= 40
            if lowered.startswith(("in this section", "table ")):
                score -= 25
        if any(
            term in lowered_question for term in ("dataset", "data", "corpus", "sample")
        ):
            if any(
                marker in lowered
                for marker in (
                    "we use",
                    "we used",
                    "data set",
                    "data sets",
                    "dataset",
                    "corpus",
                    "training data",
                    "pre-training data",
                )
            ):
                score += 30
            if any(
                term in lowered_question for term in ("pretrain", "pre-train")
            ) and any(
                marker in lowered
                for marker in ("pre-training data", "pre-training corpus")
            ):
                score += 35
            if re.search(r"\bcorpus\s+we\s+use\b", lowered):
                score += 20
            if re.search(
                r"\b(?:data\s+sets?|datasets?)\s+we\s+"
                r"(?:used|use|employed)\b",
                lowered,
            ):
                score += 50
            if re.search(
                r"\b(?:this|the)\s+dataset\b",
                lowered,
            ) and not re.search(
                r"\b[A-Z][A-Za-z0-9-]+\s+dataset\b",
                sentence,
            ):
                score -= 35
            if re.search(
                r"\b[A-Z][A-Za-z0-9-]+\s+dataset\b",
                sentence,
            ):
                score += 25
        if any(
            term in lowered_question
            for term in (
                "formula",
                "formulas",
                "equation",
                "equations",
                "objective",
                "objectives",
            )
        ):
            if re.search(
                r"(?:=|\u2208|\u2264|\u2265|"
                r"\b(?:log|softmax|argmin|argmax|max|min)\s*\()",
                sentence,
                flags=re.IGNORECASE,
            ):
                score += 45
            if re.search(
                r"\b(?:log|softmax|argmin|argmax)\s*\(",
                sentence,
                flags=re.IGNORECASE,
            ):
                score += 35
            if any(marker in lowered for marker in ("formula", "equation", "objective")):
                score += 25
        if any(
            term in lowered_question
            for term in ("limitation", "limitations", "weakness", "caveat")
        ) and any(
            marker in lowered
            for marker in (
                "limitation",
                "limited",
                "however",
                "cannot",
                "does not",
                "future work",
                "non-convex",
            )
        ):
            score += 30
        if any(
            term in lowered_question
            for term in ("limitation", "limitations", "weakness", "caveat")
        ):
            if any(
                marker in lowered
                for marker in (
                    "non-convex",
                    "local minima",
                    "optimization problem",
                    "cannot faithfully",
                    "curse of",
                    "may be violated",
                    "sensitive to",
                )
            ):
                score += 45
            if "space limitation" in lowered:
                score -= 45
        return score

    @staticmethod
    def _is_method_question(question: str) -> bool:
        return bool(
            any(
                term in question
                for term in ("method", "approach", "procedure", "algorithm")
            )
            or (
                re.search(
                    r"\bhow\s+(?:do|does|did|can|could|is|are|was|were)\b",
                    question,
                )
                and not re.search(r"\bhow\s+(?:many|much|often|long)\b", question)
            )
        )

    @staticmethod
    def _validate(
        draft: SourceSummaryDraft,
        evidence: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        allowed = {str(item["evidence_object_id"]): item for item in evidence}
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
            statement = proposed.statement.strip()
            statement_lower = statement.casefold()
            if "\n" in statement or len(
                [
                    segment
                    for segment in re.split(
                        r"(?<=[.!?])\s+(?=[A-Z0-9])",
                        statement,
                    )
                    if segment.strip()
                ]
            ) > 1:
                raise SourceSummaryValidationError(
                    "A contextual ledger claim must be one atomic sentence."
                )

            validated_citations: list[dict[str, object]] = []
            supporting_quotes: list[str] = []
            for citation, item in zip(proposed.citations, cited, strict=True):
                quote = str(citation.supporting_quote or "").strip()
                if not quote and proposed.summary_mode == "source_excerpt":
                    quote = statement
                if not quote:
                    raise SourceSummaryValidationError(
                        "A contextual claim requires a verbatim supporting quote "
                        "for every citation."
                    )
                normalized_quote = " ".join(quote.casefold().split())
                normalized_source = " ".join(
                    str(item["display_text"]).casefold().split()
                )
                if normalized_quote not in normalized_source:
                    raise SourceSummaryValidationError(
                        "A supporting quote was not an exact contiguous excerpt "
                        "of its cited evidence object."
                    )
                supporting_quotes.append(quote)
                validated_citations.append(
                    {
                        "evidence_object_id": item["evidence_object_id"],
                        "claim_id": item["evidence_object_id"],
                        "span_id": item["evidence_object_id"],
                        "page_start": item["page_start"],
                        "object_kind": item["object_kind"],
                        "supporting_quote": quote,
                    }
                )
            source_text = " ".join(supporting_quotes).casefold()
            exact_source_excerpt = any(
                " ".join(statement_lower.split())
                in " ".join(quote.casefold().split())
                for quote in supporting_quotes
            )
            if proposed.summary_mode == "source_excerpt" and not exact_source_excerpt:
                raise SourceSummaryValidationError(
                    "An extractive ledger claim must be copied from its supporting "
                    "quote."
                )
            effective_mode = (
                "source_excerpt"
                if exact_source_excerpt
                else proposed.summary_mode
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
            operator_pattern = re.compile(
                r"(?<![<>=!])(?:<=|>=|!=|==|≤|≥|≠|≈|=|<|>|±)"
            )
            source_operators = set(operator_pattern.findall(source_text))
            statement_operators = set(operator_pattern.findall(statement_lower))
            if statement_operators - source_operators:
                raise SourceSummaryValidationError(
                    "A summary introduced or changed an operator absent from its "
                    "supporting quote."
                )
            if (
                not exact_source_excerpt
                and source_operators
                and source_operators != statement_operators
            ):
                raise SourceSummaryValidationError(
                    "A summary removed or changed a critical operator present in "
                    "its supporting quote."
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
                "suggests",
                "suggested",
                "approximately",
                "potential",
                "limited",
                "limitation",
                "uncertain",
                "unclear",
            )
            source_tokens = EvidenceSummaryService._content_tokens(source_text)
            statement_tokens = EvidenceSummaryService._content_tokens(statement_lower)
            source_qualifications = {
                marker for marker in qualification_markers if marker in source_text
            }
            if (
                not exact_source_excerpt
                and source_qualifications
                and not any(
                    marker in statement_lower for marker in source_qualifications
                )
            ):
                raise SourceSummaryValidationError(
                    "A summary removed a qualification present in its cited source."
                )
            negation_markers = (
                "cannot",
                "can't",
                "does not",
                "do not",
                "did not",
                "is not",
                "are not",
                "was not",
                "were not",
                "without",
                "never",
                "no ",
                "not ",
            )
            source_negations = {
                marker for marker in negation_markers if marker in source_text
            }
            statement_negations = {
                marker for marker in negation_markers if marker in statement_lower
            }
            if (
                not exact_source_excerpt
                and source_negations
                and not statement_negations
            ):
                raise SourceSummaryValidationError(
                    "A summary removed negation present in its supporting quote."
                )
            if statement_negations and not source_negations:
                raise SourceSummaryValidationError(
                    "A summary introduced negation absent from its supporting quote."
                )
            direction_groups = (
                {
                    "increase",
                    "increased",
                    "increases",
                    "improve",
                    "improved",
                    "improves",
                    "higher",
                    "outperform",
                    "outperformed",
                },
                {
                    "decrease",
                    "decreased",
                    "decreases",
                    "reduce",
                    "reduced",
                    "reduces",
                    "lower",
                    "worse",
                },
            )
            for direction in direction_groups:
                if (
                    not exact_source_excerpt
                    and direction & source_tokens
                    and not direction & statement_tokens
                ):
                    raise SourceSummaryValidationError(
                        "A summary removed the direction of a reported result."
                    )
                if direction & statement_tokens and not direction & source_tokens:
                    raise SourceSummaryValidationError(
                        "A summary introduced a result direction absent from its "
                        "supporting quote."
                    )
            overlap = len(statement_tokens & source_tokens) / max(
                len(statement_tokens), 1
            )
            if overlap < 0.2:
                raise SourceSummaryValidationError(
                    "A summary was not lexically anchored to its cited source."
                )
            stable = {
                "statement": statement,
                "paper_id": proposed.paper_id,
                "summary_mode": effective_mode,
                "citations": sorted(
                    (
                        str(item["evidence_object_id"]),
                        str(item["supporting_quote"]),
                    )
                    for item in validated_citations
                ),
            }
            statement_key = (
                "source-statement-"
                + hashlib.sha256(canonical_json(stable).encode("utf-8")).hexdigest()[
                    :20
                ]
            )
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
                    "summary_mode": effective_mode,
                    "ledger_status": "atomic_claim_guard_passed",
                    "source_fidelity_status": "guard_passed",
                    "citations": validated_citations,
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
                    (single["extraction"]["document_version_id"] if single else None),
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
                    (single["extraction"]["document_version_id"] if single else None),
                    (single["extraction"]["extraction_id"] if single else None),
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
                      source_fidelity_status, summary_mode, created_at
                    ) VALUES (?, ?, ?, ?, 'guard_passed', ?, ?)
                    """,
                    (
                        query_run_id,
                        statement["statement_key"],
                        statement["statement"],
                        statement["paper_id"],
                        statement["summary_mode"],
                        now,
                    ),
                )
                for citation in statement["citations"]:
                    connection.execute(
                        """
                        INSERT INTO source_summary_citations (
                          query_run_id, statement_key, evidence_object_id,
                          supporting_quote
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (
                            query_run_id,
                            statement["statement_key"],
                            citation["evidence_object_id"],
                            citation["supporting_quote"],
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
