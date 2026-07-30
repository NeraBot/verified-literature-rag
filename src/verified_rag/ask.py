from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.extraction import DOCUMENT_BOUNDARY
from verified_rag.ids import new_id
from verified_rag.lookup import LookupService
from verified_rag.model_profiles import role_max_output_tokens
from verified_rag.providers import (
    ProviderPolicyError,
    model_endpoint,
    normalize_ollama_optional_strings,
    structured_chat_completion,
)
from verified_rag.retrieval import EmbeddingProvider
from verified_rag.source_summary import (
    EvidenceSummaryService,
    SourceSummaryProvider,
)

SINGLE_PAPER_RETRIEVAL_VERSION = "single_paper_plain_language_v2"
CORPUS_EVIDENCE_LEDGER_VERSION = "corpus-evidence-ledger-v1"
CORPUS_SYNTHESIS_POLICY_VERSION = "corpus-schema-synthesis-v1"
TRIPLE_SYNTHESIS_POLICY_VERSION = "triple-synthesis-ledger-adjudication-v1"
SYNTHESIS_CANDIDATE_ROLES = ("direct", "skeptical", "coverage")
SynthesisStatementType = Literal[
    "paper_finding",
    "cross_paper_agreement",
    "cross_paper_difference",
]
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
    statement_type: SynthesisStatementType = "paper_finding"
    qualification: str | None = None
    relationship_id: str | None = None

    @model_validator(mode="after")
    def relationship_is_explicit(self) -> AnswerClaimDraft:
        if self.statement_type == "paper_finding" and self.relationship_id is not None:
            raise ValueError("a paper finding cannot carry a cross-paper relationship")
        if self.statement_type != "paper_finding" and not self.relationship_id:
            raise ValueError("a cross-paper statement requires a relationship")
        return self


class AnswerDraft(StrictModel):
    abstained: bool = False
    abstention_reason: str | None = None
    answer_claims: list[AnswerClaimDraft] = Field(default_factory=list)

    @model_validator(mode="after")
    def answer_or_abstention_is_explicit(self) -> AnswerDraft:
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
    statement_type: SynthesisStatementType = "paper_finding"
    qualification: str | None = None
    relationship_key: str | None = None

    @model_validator(mode="after")
    def relationship_is_explicit(self) -> ModelAnswerClaimDraft:
        if self.statement_type == "paper_finding" and self.relationship_key is not None:
            raise ValueError("a paper finding cannot carry a cross-paper relationship")
        if self.statement_type != "paper_finding" and not self.relationship_key:
            raise ValueError("a cross-paper statement requires a relationship")
        return self


class ModelAnswerDraft(StrictModel):
    abstained: bool = False
    abstention_reason: str | None = None
    answer_claims: list[ModelAnswerClaimDraft] = Field(default_factory=list)

    @model_validator(mode="after")
    def answer_or_abstention_is_explicit(self) -> ModelAnswerDraft:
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


class ModelSynthesisAdjudication(StrictModel):
    decision: Literal["select", "merge", "abstain"]
    primary_candidate_number: Literal["1", "2", "3"]
    secondary_candidate_number: Literal["1", "2", "3", "none"] = "none"
    tertiary_candidate_number: Literal["1", "2", "3", "none"] = "none"
    rationale: str = Field(min_length=1, max_length=4000)
    abstained: bool = False
    abstention_reason: str | None = None
    answer_claims: list[ModelAnswerClaimDraft] = Field(default_factory=list)

    @model_validator(mode="after")
    def decision_is_consistent(self) -> ModelSynthesisAdjudication:
        numbers = self.candidate_numbers
        if len(numbers) != len(set(numbers)):
            raise ValueError("candidate numbers must be unique")
        if self.decision == "select" and len(numbers) != 1:
            raise ValueError("select requires exactly one candidate")
        if self.decision == "merge" and len(numbers) < 2:
            raise ValueError("merge requires at least two candidates")
        if self.decision == "abstain" and not self.abstained:
            raise ValueError("an abstention decision requires an abstaining final answer")
        if self.decision != "abstain" and self.abstained:
            raise ValueError("a non-abstention decision requires a factual final answer")
        ModelAnswerDraft(
            abstained=self.abstained,
            abstention_reason=self.abstention_reason,
            answer_claims=self.answer_claims,
        )
        return self

    @property
    def candidate_numbers(self) -> list[int]:
        return [
            int(number)
            for number in (
                self.primary_candidate_number,
                self.secondary_candidate_number,
                self.tertiary_candidate_number,
            )
            if number != "none"
        ]

    @property
    def final_answer(self) -> ModelAnswerDraft:
        return ModelAnswerDraft(
            abstained=self.abstained,
            abstention_reason=self.abstention_reason,
            answer_claims=self.answer_claims,
        )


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
    ) -> AnswerDraft | AnswerGenerationResult: ...


@dataclass(frozen=True)
class AnswerGenerationResult:
    draft: AnswerDraft
    trace: dict[str, object]

    @property
    def answer_claims(self) -> list[AnswerClaimDraft]:
        return self.draft.answer_claims

    @property
    def abstained(self) -> bool:
        return self.draft.abstained

    @property
    def abstention_reason(self) -> str | None:
        return self.draft.abstention_reason


@dataclass(frozen=True)
class AnswerAdjudicationResult:
    draft: AnswerDraft
    decision: Literal["select", "merge", "abstain"]
    candidate_numbers: tuple[int, ...]
    rationale: str
    trace: dict[str, object]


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

    def _structured_completion(
        self,
        *,
        endpoint: object,
        messages: list[dict[str, str]],
        response_schema: dict[str, object],
        schema_name: str,
        max_output_tokens: int,
    ) -> tuple[dict[str, object], str, dict[str, object]]:
        result = structured_chat_completion(
            settings=self.settings,
            endpoint=endpoint,
            messages=messages,
            response_schema=response_schema,
            schema_name=schema_name,
            max_output_tokens=max_output_tokens,
            transport=self.transport,
        )
        return result.envelope, result.protocol, result.request_controls

    def answer(
        self,
        *,
        question: str,
        paper: dict[str, object],
        ledger: list[dict[str, object]],
    ) -> AnswerGenerationResult:
        return self.answer_candidate(
            question=question,
            paper=paper,
            ledger=ledger,
            perspective="direct",
        )

    def answer_candidate(
        self,
        *,
        question: str,
        paper: dict[str, object],
        ledger: list[dict[str, object]],
        perspective: Literal["direct", "skeptical", "coverage"],
    ) -> AnswerGenerationResult:
        try:
            endpoint = model_endpoint(self.settings, "answer")
        except ProviderPolicyError as exc:
            raise AnswerValidationError(str(exc)) from exc
        if endpoint.model == "unconfigured":
            raise AnswerValidationError(
                "VRAG_ANSWER_MODEL or VRAG_EXTRACTION_MODEL must configure an answer model."
            )
        citation_pairs: dict[str, tuple[str, str]] = {}
        relationship_pairs: dict[str, str] = {}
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
        model_relationships: list[dict[str, object]] = []
        for relationship in paper.get("relationship_candidates") or []:
            relationship_key = f"relationship-{len(relationship_pairs) + 1}"
            relationship_pairs[relationship_key] = str(
                relationship["relationship_id"]
            )
            model_relationships.append(
                {
                    **{
                        key: value
                        for key, value in relationship.items()
                        if key != "relationship_id"
                    },
                    "relationship_key": relationship_key,
                }
            )
        response_schema = ModelAnswerDraft.model_json_schema()
        response_schema["$defs"]["ModelCitationReference"]["properties"][
            "citation_key"
        ]["enum"] = sorted(citation_pairs)
        perspective_instruction = {
            "direct": (
                "Produce the clearest minimal answer supported by the ledger. "
                "Do not include background material."
            ),
            "skeptical": (
                "Act as a skeptical synthesizer. Prefer abstention over an inference, "
                "preserve every limitation, and surface unresolved differences."
            ),
            "coverage": (
                "Act as a coverage-focused synthesizer. Account for every supported "
                "selected paper while avoiding unsupported generalization."
            ),
        }[perspective]
        prompt = (
            "Answer the question using only the supplied verified claim/evidence ledger. "
            "Every factual statement must cite one or more citation_key values exactly as "
            "supplied in the ledger. Preserve scope, conditions, and hedges. If the ledger is "
            "insufficient, abstain. Do not use the navigation summary as evidence. Do not "
            "calculate new statistics, infer causality, or resolve an unresolved comparison. "
            "A cross_paper_agreement statement may use only an exact_statement_agreement "
            "relationship. A cross_paper_difference statement may use only an "
            "unresolved_numeric_tension relationship and may state only that the supplied "
            "values differ. Qualified cited claims require a concise qualification field. "
            "When the response schema requires an optional string field, use an empty "
            "string when no value applies. "
            + perspective_instruction
            + "\n\n"
            + canonical_json(
                {
                    "question": question,
                    "paper": paper,
                    "ledger": model_ledger,
                    "relationship_candidates": model_relationships,
                }
            )
        )
        try:
            envelope, protocol, request_controls = self._structured_completion(
                endpoint=endpoint,
                messages=[
                    {"role": "system", "content": DOCUMENT_BOUNDARY},
                    {"role": "user", "content": prompt},
                ],
                response_schema=response_schema,
                schema_name=(
                    "corpus_grounded_answer"
                    if paper.get("scope") == "selected_active_papers"
                    else "single_paper_grounded_answer"
                ),
                max_output_tokens=role_max_output_tokens(
                    self.settings, "answer"
                ),
            )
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
            raw_content = envelope["choices"][0]["message"]["content"]
            content = raw_content
            if isinstance(content, str):
                content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
                content = json.loads(content)
            if protocol == "ollama_native_chat":
                content = normalize_ollama_optional_strings(content)
            model_draft = ModelAnswerDraft.model_validate(content)
            draft = AnswerDraft(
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
                        statement_type=item.statement_type,
                        qualification=item.qualification,
                        relationship_id=(
                            relationship_pairs[item.relationship_key]
                            if item.relationship_key
                            else None
                        ),
                    )
                    for item in model_draft.answer_claims
                ],
            )
            trace = _canonical_manifest(
                {
                    "format": "verified-rag-synthesis-trace-v1",
                    "policy_version": (
                        CORPUS_SYNTHESIS_POLICY_VERSION
                        if paper.get("scope") == "selected_active_papers"
                        else "single-paper-schema-answer-v1"
                    ),
                    "provider": endpoint.public_provenance(),
                    "provider_protocol": protocol,
                    "temperature": 0,
                    "max_output_tokens": role_max_output_tokens(
                        self.settings, "answer"
                    ),
                    "request_controls": request_controls,
                    "candidate_perspective": perspective,
                    "prompt": prompt,
                    "prompt_sha256": hashlib.sha256(
                        prompt.encode("utf-8")
                    ).hexdigest(),
                    "response_schema": response_schema,
                    "response_schema_sha256": hashlib.sha256(
                        canonical_json(response_schema).encode("utf-8")
                    ).hexdigest(),
                    "raw_output": raw_content,
                    "parsed_output": content,
                    "usage": envelope.get("usage"),
                }
            )
            return AnswerGenerationResult(draft=draft, trace=trace)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AnswerValidationError(
                f"Answer output failed its contract: {exc}"
            ) from exc

    def adjudicate(
        self,
        *,
        question: str,
        paper: dict[str, object],
        ledger: list[dict[str, object]],
        candidates: list[tuple[int, AnswerDraft]],
    ) -> AnswerAdjudicationResult:
        try:
            endpoint = model_endpoint(self.settings, "answer")
        except ProviderPolicyError as exc:
            raise AnswerValidationError(str(exc)) from exc
        if endpoint.model == "unconfigured":
            raise AnswerValidationError(
                "VRAG_ANSWER_MODEL or VRAG_EXTRACTION_MODEL must configure an "
                "answer model."
            )

        citation_pairs: dict[str, tuple[str, str]] = {}
        inverse_citations: dict[tuple[str, str], str] = {}
        model_ledger: list[dict[str, object]] = []
        for item in ledger:
            model_item = {
                key: value for key, value in item.items() if key != "claim_id"
            }
            model_evidence: list[dict[str, object]] = []
            for span in item["evidence"]:
                citation_key = f"citation-{len(citation_pairs) + 1}"
                pair = (str(item["claim_id"]), str(span["span_id"]))
                citation_pairs[citation_key] = pair
                inverse_citations[pair] = citation_key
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

        relationship_pairs: dict[str, str] = {}
        inverse_relationships: dict[str, str] = {}
        model_relationships: list[dict[str, object]] = []
        for relationship in paper.get("relationship_candidates") or []:
            relationship_key = f"relationship-{len(relationship_pairs) + 1}"
            relationship_id = str(relationship["relationship_id"])
            relationship_pairs[relationship_key] = relationship_id
            inverse_relationships[relationship_id] = relationship_key
            model_relationships.append(
                {
                    **{
                        key: value
                        for key, value in relationship.items()
                        if key != "relationship_id"
                    },
                    "relationship_key": relationship_key,
                }
            )

        model_candidates: list[dict[str, object]] = []
        for candidate_number, draft in candidates:
            model_candidates.append(
                {
                    "candidate_number": candidate_number,
                    "answer": {
                        "abstained": draft.abstained,
                        "abstention_reason": draft.abstention_reason,
                        "answer_claims": [
                            {
                                "statement": item.statement,
                                "citations": [
                                    {
                                        "citation_key": inverse_citations[
                                            (
                                                citation.claim_id,
                                                citation.span_id,
                                            )
                                        ]
                                    }
                                    for citation in item.citations
                                ],
                                "statement_type": item.statement_type,
                                "qualification": item.qualification,
                                "relationship_key": (
                                    inverse_relationships[item.relationship_id]
                                    if item.relationship_id
                                    else None
                                ),
                            }
                            for item in draft.answer_claims
                        ],
                    },
                }
            )

        response_schema = ModelSynthesisAdjudication.model_json_schema()
        response_schema["$defs"]["ModelCitationReference"]["properties"][
            "citation_key"
        ]["enum"] = sorted(citation_pairs)
        prompt = (
            "Adjudicate three independently generated candidate answers using only "
            "the supplied verified evidence ledger. Recheck every statement and "
            "citation against the ledger. Prefer the answer with complete supported "
            "coverage and preserved qualifications. Select an unchanged candidate "
            "when one is fully supported; merge only supported candidate content; "
            "correct only by removing or restating content directly supported by the "
            "ledger; abstain when no safe answer remains. Do not introduce outside "
            "facts, new calculations, causal force, or relationships absent from the "
            "ledger. Candidate-number fields are strings: \"1\", \"2\", or "
            "\"3\". Put the first relied-on candidate in "
            "primary_candidate_number; "
            "use secondary_candidate_number and tertiary_candidate_number only for a "
            "merge, otherwise return them as \"none\". The answer fields in the response "
            "are the final adjudicated answer. Return a concise rationale that "
            "describes the evidence decision, not hidden chain-of-thought.\n\n"
            "When the response schema requires an optional string field, use an "
            "empty string when no value applies.\n\n"
            + canonical_json(
                {
                    "question": question,
                    "paper": paper,
                    "ledger": model_ledger,
                    "relationship_candidates": model_relationships,
                    "candidates": model_candidates,
                }
            )
        )
        try:
            envelope, protocol, request_controls = self._structured_completion(
                endpoint=endpoint,
                messages=[
                    {"role": "system", "content": DOCUMENT_BOUNDARY},
                    {"role": "user", "content": prompt},
                ],
                response_schema=response_schema,
                schema_name="ledger_grounded_synthesis_adjudication",
                max_output_tokens=role_max_output_tokens(
                    self.settings, "adjudication"
                ),
            )
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise AnswerUnavailable(
                f"Synthesis adjudicator is unreachable: {exc}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code >= 500:
                raise AnswerUnavailable(
                    "Synthesis adjudicator returned HTTP "
                    f"{exc.response.status_code}"
                ) from exc
            raise AnswerValidationError(
                "Synthesis adjudication was rejected: HTTP "
                f"{exc.response.status_code}"
            ) from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise AnswerValidationError(
                f"Synthesis adjudication response was not valid JSON: {exc}"
            ) from exc

        try:
            raw_content = envelope["choices"][0]["message"]["content"]
            content = raw_content
            if isinstance(content, str):
                content = re.sub(
                    r"^```(?:json)?\s*|\s*```$", "", content.strip()
                )
                content = json.loads(content)
            if protocol == "ollama_native_chat":
                content = normalize_ollama_optional_strings(content)
            model_result = ModelSynthesisAdjudication.model_validate(content)
            model_draft = model_result.final_answer
            draft = AnswerDraft(
                abstained=model_draft.abstained,
                abstention_reason=model_draft.abstention_reason,
                answer_claims=[
                    AnswerClaimDraft(
                        statement=item.statement,
                        citations=[
                            CitationReference(
                                claim_id=citation_pairs[
                                    citation.citation_key
                                ][0],
                                span_id=citation_pairs[
                                    citation.citation_key
                                ][1],
                            )
                            for citation in item.citations
                        ],
                        statement_type=item.statement_type,
                        qualification=item.qualification,
                        relationship_id=(
                            relationship_pairs[item.relationship_key]
                            if item.relationship_key
                            else None
                        ),
                    )
                    for item in model_draft.answer_claims
                ],
            )
            trace = _canonical_manifest(
                {
                    "format": "verified-rag-synthesis-adjudication-trace-v1",
                    "policy_version": TRIPLE_SYNTHESIS_POLICY_VERSION,
                    "provider": endpoint.public_provenance(),
                    "provider_protocol": protocol,
                    "temperature": 0,
                    "max_output_tokens": role_max_output_tokens(
                        self.settings, "adjudication"
                    ),
                    "request_controls": request_controls,
                    "candidate_numbers": model_result.candidate_numbers,
                    "decision": model_result.decision,
                    "rationale": model_result.rationale,
                    "prompt": prompt,
                    "prompt_sha256": hashlib.sha256(
                        prompt.encode("utf-8")
                    ).hexdigest(),
                    "response_schema": response_schema,
                    "response_schema_sha256": hashlib.sha256(
                        canonical_json(response_schema).encode("utf-8")
                    ).hexdigest(),
                    "raw_output": raw_content,
                    "parsed_output": content,
                    "usage": envelope.get("usage"),
                }
            )
            return AnswerAdjudicationResult(
                draft=draft,
                decision=model_result.decision,
                candidate_numbers=tuple(model_result.candidate_numbers),
                rationale=model_result.rationale,
                trace=trace,
            )
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AnswerValidationError(
                f"Synthesis adjudication output failed its contract: {exc}"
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
                "lineage_id": claim["lineage_id"],
                "claim_kind": claim["claim_kind"],
                "claim_text": claim["claim_text"],
                "population": claim["population"],
                "intervention_or_system": claim["intervention_or_system"],
                "outcome": claim["outcome"],
                "metric": claim["metric"],
                "value": claim["value"],
                "unit": claim["unit"],
                "conditions": claim["conditions"],
                "hedges": claim["hedges"],
                "verification_status": claim["verification_status"],
                "verified_at": claim["verified_at"],
                "verification": claim["verification"],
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
                        "section": span["section"],
                        "bbox": span["bbox"],
                        "source_kind": span["source_kind"],
                        "source_locator_kind": span["source_locator_kind"],
                        "source_locator_id": span["source_locator_id"],
                        "table_cell": span["table_cell"],
                    }
                    for span in claim["evidence"]
                ],
            }
            scored.append((score, ledger_item))
        scored.sort(key=lambda item: (-item[0], str(item[1]["claim_id"])))
        return [item for _, item in scored[:limit]]


def _canonical_manifest(payload: dict[str, object]) -> dict[str, object]:
    return {
        **payload,
        "manifest_sha256": hashlib.sha256(
            canonical_json(payload).encode("utf-8")
        ).hexdigest(),
    }


class CorpusEvidenceLedgerBuilder:
    """Build a deterministic, source-resolvable ledger over selected papers."""

    def __init__(
        self,
        settings: Settings,
        retriever: SinglePaperRetriever,
    ) -> None:
        self.settings = settings
        self.retriever = retriever

    def build(
        self,
        *,
        question: str,
        coverage: dict[str, object],
        resolved_papers: list[dict[str, object]],
    ) -> dict[str, object]:
        coverage_eligible = coverage.get("synthesis_eligible") is True
        if not coverage_eligible:
            return _canonical_manifest(
                {
                    "format": "verified-rag-corpus-evidence-ledger-v1",
                    "policy_version": CORPUS_EVIDENCE_LEDGER_VERSION,
                    "status": "coverage_blocked",
                    "synthesis_eligible": False,
                    "abstention_reason": coverage.get("abstention_reason"),
                    "question_sha256": hashlib.sha256(
                        question.strip().encode("utf-8")
                    ).hexdigest(),
                    "coverage_manifest_sha256": (
                        (coverage.get("coverage_manifest") or {}).get(
                            "manifest_sha256"
                        )
                    ),
                    "corpus_index_generation_id": coverage.get(
                        "corpus_index_generation_id"
                    ),
                    "budgets": self._budgets(),
                    "selected_paper_ids": [],
                    "unsupported_paper_ids": [],
                    "papers": [],
                    "relationship_candidates": [],
                    "synthesis_claims": [],
                }
            )

        paper_candidates: list[dict[str, object]] = []
        for resolved in resolved_papers:
            paper = resolved["paper"]
            all_claims = self.retriever.retrieve(
                resolved,
                question,
                limit=10_000,
            )
            capped_claims = all_claims[
                : self.settings.corpus_ledger_per_paper_limit
            ]
            claims = [
                {
                    **claim,
                    "ledger_item_id": f"claim:{claim['claim_id']}",
                    "record_type": "verified_claim",
                    "evidence_role": "factual",
                    "paper_id": paper["paper_id"],
                    "paper_title": paper["title"],
                    "active_run_id": paper["active_run_id"],
                }
                for claim in capped_claims
            ]
            attributes = self._attribute_items(
                question,
                resolved,
                paper,
            )
            table_cells = self._table_cell_items(claims)
            paper_candidates.append(
                {
                    "paper_id": paper["paper_id"],
                    "title": paper["title"],
                    "active_run_id": paper["active_run_id"],
                    "document_version_id": resolved["extraction"][
                        "document_version_id"
                    ],
                    "extraction_id": resolved["extraction"]["extraction_id"],
                    "matched_claim_count": len(all_claims),
                    "per_paper_omitted_claim_count": max(
                        0,
                        len(all_claims)
                        - self.settings.corpus_ledger_per_paper_limit,
                    ),
                    "per_paper_omitted_claim_ids": [
                        str(claim["claim_id"])
                        for claim in all_claims[
                            self.settings.corpus_ledger_per_paper_limit :
                        ]
                    ],
                    "claims": claims,
                    "study_attributes": attributes,
                    "table_cells": table_cells,
                }
            )

        supported = [paper for paper in paper_candidates if paper["claims"]]
        unsupported = [
            str(paper["paper_id"])
            for paper in paper_candidates
            if not paper["claims"]
        ]
        selected_claims, total_omitted = self._fair_claim_budget(supported)
        selected_claim_ids = {
            str(claim["claim_id"]) for claim in selected_claims
        }
        for paper in paper_candidates:
            paper["claims"] = [
                claim
                for claim in paper["claims"]
                if str(claim["claim_id"]) in selected_claim_ids
            ]
            paper["table_cells"] = [
                item
                for item in paper["table_cells"]
                if any(
                    str(claim_id) in selected_claim_ids
                    for claim_id in item["parent_claim_ids"]
                )
            ]
            paper["total_budget_omitted_claim_count"] = sum(
                str(claim["paper_id"]) == str(paper["paper_id"])
                for claim in total_omitted
            )
            if paper["claims"]:
                paper["status"] = "selected_with_verified_evidence"
            elif paper["matched_claim_count"]:
                paper["status"] = "verified_evidence_budget_blocked"
            else:
                paper["status"] = "relevant_but_unsupported"

        if unsupported:
            status = "incomplete_verified_evidence"
            synthesis_eligible = False
            abstention_reason = (
                "At least one coverage-selected paper had no question-matching "
                "verified claim, so partial cross-paper synthesis was blocked."
            )
        elif len(supported) > self.settings.corpus_ledger_total_limit:
            status = "insufficient_total_budget"
            synthesis_eligible = False
            abstention_reason = (
                "The total ledger budget cannot retain at least one verified "
                "claim for every selected paper."
            )
        elif not selected_claims:
            status = "no_verified_evidence"
            synthesis_eligible = False
            abstention_reason = (
                "The selected papers had no question-matching verified claims."
            )
        else:
            status = "complete"
            synthesis_eligible = True
            abstention_reason = None

        selected_claims.sort(
            key=lambda item: (
                -float(item["score"]),
                str(item["paper_id"]),
                str(item["claim_id"]),
            )
        )
        relationship_candidates = self._relationship_candidates(selected_claims)
        return _canonical_manifest(
            {
                "format": "verified-rag-corpus-evidence-ledger-v1",
                "policy_version": CORPUS_EVIDENCE_LEDGER_VERSION,
                "status": status,
                "synthesis_eligible": synthesis_eligible,
                "abstention_reason": abstention_reason,
                "question_sha256": hashlib.sha256(
                    question.strip().encode("utf-8")
                ).hexdigest(),
                "coverage_manifest_sha256": (
                    (coverage.get("coverage_manifest") or {}).get(
                        "manifest_sha256"
                    )
                ),
                "corpus_index_generation_id": coverage.get(
                    "corpus_index_generation_id"
                ),
                "budgets": self._budgets(),
                "selected_paper_ids": [
                    str(paper["paper_id"]) for paper in paper_candidates
                ],
                "unsupported_paper_ids": unsupported,
                "total_budget_omitted_claim_ids": [
                    str(claim["claim_id"]) for claim in total_omitted
                ],
                "papers": paper_candidates,
                "relationship_candidates": relationship_candidates,
                "synthesis_claims": selected_claims,
            }
        )

    def _budgets(self) -> dict[str, int]:
        return {
            "per_paper_claim_limit": self.settings.corpus_ledger_per_paper_limit,
            "total_claim_limit": self.settings.corpus_ledger_total_limit,
        }

    def _fair_claim_budget(
        self,
        supported: list[dict[str, object]],
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        total_limit = self.settings.corpus_ledger_total_limit
        if len(supported) > total_limit:
            return [], [
                claim for paper in supported for claim in paper["claims"]
            ]
        selected: list[dict[str, object]] = [
            paper["claims"][0] for paper in supported
        ]
        remaining = [
            claim for paper in supported for claim in paper["claims"][1:]
        ]
        remaining.sort(
            key=lambda item: (
                -float(item["score"]),
                str(item["paper_id"]),
                str(item["claim_id"]),
            )
        )
        slots = max(0, total_limit - len(selected))
        selected.extend(remaining[:slots])
        return selected, remaining[slots:]

    @staticmethod
    def _attribute_items(
        question: str,
        resolved: dict[str, object],
        paper: dict[str, object],
    ) -> list[dict[str, object]]:
        question_tokens = lexical_tokens(question)
        items: list[dict[str, object]] = []
        for attribute in resolved.get("study_attributes") or []:
            source_text = " ".join(
                (
                    str(attribute["name"]),
                    canonical_json(attribute["value"]),
                    str(attribute["quote_text"]),
                )
            )
            overlap = sorted(question_tokens & lexical_tokens(source_text))
            if not overlap:
                continue
            items.append(
                {
                    "ledger_item_id": f"attribute:{attribute['attribute_id']}",
                    "record_type": "study_attribute",
                    "evidence_role": "factual",
                    "attribute_id": attribute["attribute_id"],
                    "name": attribute["name"],
                    "value": attribute["value"],
                    "verification_status": attribute["verification_status"],
                    "paper_id": paper["paper_id"],
                    "paper_title": paper["title"],
                    "active_run_id": paper["active_run_id"],
                    "match_tokens": overlap,
                    "evidence": [
                        {
                            "span_id": attribute["span_id"],
                            "quote_text": attribute["quote_text"],
                            "page_start": attribute["page_start"],
                            "page_end": attribute["page_end"],
                            "bbox": json.loads(attribute["bbox_json"]),
                        }
                    ],
                }
            )
        items.sort(key=lambda item: str(item["attribute_id"]))
        return items

    @staticmethod
    def _table_cell_items(
        claims: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        items: dict[str, dict[str, object]] = {}
        for claim in claims:
            for span in claim["evidence"]:
                if not span.get("table_cell"):
                    continue
                span_id = str(span["span_id"])
                items.setdefault(
                    span_id,
                    {
                        "ledger_item_id": f"table-cell:{span_id}",
                        "record_type": "table_cell",
                        "evidence_role": "factual",
                        "paper_id": claim["paper_id"],
                        "paper_title": claim["paper_title"],
                        "active_run_id": claim["active_run_id"],
                        "parent_claim_ids": [],
                        "table_cell": span["table_cell"],
                        "verification_status": claim["verification_status"],
                        "evidence": [
                            {
                                key: value
                                for key, value in span.items()
                                if key != "table_cell"
                            }
                        ],
                    },
                )
                items[span_id]["parent_claim_ids"].append(claim["claim_id"])
        for item in items.values():
            item["parent_claim_ids"] = sorted(set(item["parent_claim_ids"]))
        return [items[key] for key in sorted(items)]

    @staticmethod
    def _relationship_candidates(
        claims: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        groups: dict[tuple[str, str, str, str], list[dict[str, object]]] = {}
        for claim in claims:
            signature = (
                str(claim["claim_kind"]),
                str(claim.get("metric") or "").casefold(),
                str(claim.get("unit") or "").casefold(),
                str(claim.get("outcome") or "").casefold(),
            )
            groups.setdefault(signature, []).append(claim)
        relationships: list[dict[str, object]] = []
        for signature, items in sorted(groups.items()):
            paper_ids = sorted({str(item["paper_id"]) for item in items})
            if len(paper_ids) < 2:
                continue
            normalized_assertions = {
                canonical_json(
                    {
                        "claim_text": " ".join(
                            str(item["claim_text"]).casefold().split()
                        ),
                        "conditions": item.get("conditions"),
                        "hedges": item.get("hedges"),
                        "value": item.get("value"),
                        "unit": item.get("unit"),
                        "verification_status": item.get("verification_status"),
                    }
                )
                for item in items
            }
            values = {
                canonical_json(item["value"])
                for item in items
                if item.get("value") is not None
            }
            if len(normalized_assertions) == 1:
                relationship_type = "exact_statement_agreement"
                basis = (
                    "Normalized verified claim statements and qualifications "
                    "are identical."
                )
            elif len(values) > 1 and signature[1]:
                relationship_type = "unresolved_numeric_tension"
                basis = (
                    "Verified claims share a metric signature but report "
                    "different structured values."
                )
            else:
                relationship_type = "unresolved_comparison"
                basis = (
                    "Verified claims share a comparison signature; agreement "
                    "or contradiction has not been inferred."
                )
            claim_ids = sorted(str(item["claim_id"]) for item in items)
            identity = {
                "relationship_type": relationship_type,
                "signature": list(signature),
                "paper_ids": paper_ids,
                "claim_ids": claim_ids,
            }
            relationships.append(
                {
                    "relationship_id": "relationship-"
                    + hashlib.sha256(
                        canonical_json(identity).encode("utf-8")
                    ).hexdigest()[:20],
                    **identity,
                    "resolution_status": "candidate_only",
                    "basis": basis,
                }
            )
        return relationships


class AskService:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        provider: AnswerProvider | None = None,
        retriever: SinglePaperRetriever | None = None,
        source_summary_provider: SourceSummaryProvider | None = None,
        embedding_provider: EmbeddingProvider | None = None,
    ):
        self.database = database
        self.settings = settings
        self.provider = provider or OpenAICompatibleAnswerProvider(settings)
        self.retriever = retriever or SinglePaperRetriever()
        self.corpus_ledger = CorpusEvidenceLedgerBuilder(
            settings,
            self.retriever,
        )
        self.lookup = LookupService(database)
        self.source_summary = EvidenceSummaryService(
            database,
            settings,
            source_summary_provider,
            embedding_provider,
        )

    @staticmethod
    def question_guide(resolved: dict[str, object]) -> dict[str, object]:
        extraction = resolved.get("extraction") or {}
        if extraction.get("extraction_mode") == "parser_grounded":
            return {
                "available_topics": [
                    "methods",
                    "reported results",
                    "data",
                    "limitations",
                    "tables and formulas",
                ],
                "pending_review_topics": [],
                "suggested_questions": [
                    "What method does this paper report?",
                    "What results does this paper report?",
                    "What limitations do the authors state?",
                ],
            }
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
        if (
            resolved.get("extraction")
            and resolved["extraction"].get("extraction_mode")
            == "parser_grounded"
        ):
            return self.source_summary.ask_single(
                resolved=resolved,
                question=question,
            )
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
                    generated = self.provider.answer(
                        question=question,
                        paper={
                            "paper_id": resolved["paper"]["paper_id"],
                            "title": resolved["paper"]["title"],
                            "authors": resolved["paper"]["authors"],
                        },
                        ledger=ledger,
                    )
                    draft, trace = self._unwrap_generation(
                        generated,
                        self.provider,
                    )
                    retrieval["synthesis_trace"] = trace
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
            retrieval.setdefault(
                "synthesis_trace",
                self._non_model_trace(
                    "generation_not_completed",
                    type(self.provider).__name__,
                ),
            )
            answer_claims = self._validate_and_assemble(draft, ledger)
            retrieval["final_answer_manifest"] = self._final_answer_manifest(
                draft=draft,
                answer_claims=answer_claims,
                ledger_manifest_sha256=None,
            )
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
        coverage_eligible = coverage.get("synthesis_eligible") is True
        selected = (
            list(coverage.get("selected_candidates") or [])
            if coverage_eligible
            else []
        )
        resolved_papers: list[dict[str, object]] = []
        for candidate in selected:
            paper_id = str(candidate["paper_id"])
            resolved_papers.append(self.lookup.lookup(paper_id))
        if resolved_papers and all(
            resolved.get("extraction")
            and resolved["extraction"].get("extraction_mode")
            == "parser_grounded"
            for resolved in resolved_papers
        ):
            return self.source_summary.ask_corpus(
                question=question,
                coverage=coverage,
                resolved_papers=resolved_papers,
            )
        evidence_ledger = self.corpus_ledger.build(
            question=question,
            coverage=coverage,
            resolved_papers=resolved_papers,
        )
        synthesis_eligible = evidence_ledger["synthesis_eligible"] is True
        ledger = list(evidence_ledger["synthesis_claims"])
        retrieval_candidates = [
            {
                "paper_id": item["paper_id"],
                "claim_id": item["claim_id"],
                "score": item["score"],
                "span_ids": [span["span_id"] for span in item["evidence"]],
                "match_reasons": item["match_reasons"],
            }
            for item in ledger
        ]
        retrieval = {
            "strategy": CORPUS_EVIDENCE_LEDGER_VERSION,
            "corpus_boundary": "coverage_selected_active_papers",
            "corpus_index_generation_id": coverage.get("corpus_index_generation_id"),
            "coverage_manifest_sha256": (
                (coverage.get("coverage_manifest") or {}).get("manifest_sha256")
            ),
            "retrieval_manifest_sha256": (
                (coverage.get("retrieval_manifest") or {}).get("manifest_sha256")
            ),
            "coverage_status": coverage.get("coverage_status"),
            "ledger_status": evidence_ledger["status"],
            "ledger_manifest_sha256": evidence_ledger["manifest_sha256"],
            "synthesis_eligible": synthesis_eligible,
            "question_tokens": sorted(lexical_tokens(question)),
            "selected_paper_ids": [
                str(resolved["paper"]["paper_id"]) for resolved in resolved_papers
            ],
            "candidates": retrieval_candidates,
            "evidence_ledger": evidence_ledger,
        }
        run_id, query_run_id = self._start_corpus_query(
            question=question,
            coverage=coverage,
            retrieval=retrieval,
        )
        paper_scope = {
            "scope": "selected_active_papers",
            "ledger_manifest_sha256": evidence_ledger["manifest_sha256"],
            "papers": [
                {
                    "paper_id": resolved["paper"]["paper_id"],
                    "title": resolved["paper"]["title"],
                    "authors": resolved["paper"]["authors"],
                }
                for resolved in resolved_papers
            ],
            "relationship_candidates": evidence_ledger[
                "relationship_candidates"
            ],
        }
        try:
            if ledger:
                (
                    draft,
                    candidate_manifest,
                    adjudication_manifest,
                    compatibility_trace,
                ) = self._triple_synthesize(
                    question=question,
                    paper=paper_scope,
                    ledger=ledger,
                    relationships=list(
                        evidence_ledger["relationship_candidates"]
                    ),
                )
                retrieval["triple_synthesis"] = candidate_manifest
                retrieval["synthesis_adjudication"] = adjudication_manifest
                retrieval["synthesis_trace"] = compatibility_trace
                retrieval["answer_resolution"] = str(
                    adjudication_manifest["status"]
                )
            elif not synthesis_eligible:
                draft = AnswerDraft(
                    abstained=True,
                    abstention_reason=(
                        str(evidence_ledger.get("abstention_reason"))
                        if evidence_ledger.get("abstention_reason")
                        else (
                            "Corpus synthesis was blocked because its verified "
                            "evidence ledger was not complete."
                        )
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
            retrieval.setdefault(
                "synthesis_trace",
                self._non_model_trace(
                    "generation_not_completed",
                    type(self.provider).__name__,
                ),
            )
            answer_claims = self._validate_and_assemble(
                draft,
                ledger,
                relationships=list(evidence_ledger["relationship_candidates"]),
            )
            retrieval["final_answer_manifest"] = self._final_answer_manifest(
                draft=draft,
                answer_claims=answer_claims,
                ledger_manifest_sha256=str(
                    evidence_ledger["manifest_sha256"]
                ),
            )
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
        automatic_review: dict[str, object] | None = None
        automatic_review_error: str | None = None
        try:
            from verified_rag.answer_review import AnswerReviewService

            automatic_review = AnswerReviewService(self.database).review(
                query_run_id
            )
        except Exception as exc:  # noqa: BLE001 - automatic review must fail closed
            automatic_review_error = type(exc).__name__
            with self.database.connection() as connection, connection:
                connection.execute(
                    "UPDATE query_runs SET reviewer_status = "
                    "'answer_review_failed' WHERE query_run_id = ?",
                    (query_run_id,),
                )
        reviewer_status = (
            f"answer_review_{automatic_review['status']}"
            if automatic_review is not None
            else (
                "answer_review_failed"
                if automatic_review_error is not None
                else "unreviewed_trial"
            )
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
            "question": question,
            "answer_text": answer_text,
            "answer_claims": answer_claims,
            "abstained": draft.abstained,
            "abstention_reason": draft.abstention_reason,
            "reviewer_status": reviewer_status,
            "automatic_review": automatic_review,
            "automatic_review_error": automatic_review_error,
            "verified": (
                automatic_review is not None
                and automatic_review["status"] == "passed"
            ),
            "coverage": coverage,
            "retrieval": retrieval,
            "suggested_questions": [
                "What approaches do these papers use?",
                "What findings are shared across these papers?",
                "How do the papers differ?",
            ],
        }

    def _triple_synthesize(
        self,
        *,
        question: str,
        paper: dict[str, object],
        ledger: list[dict[str, object]],
        relationships: list[dict[str, object]],
    ) -> tuple[
        AnswerDraft,
        dict[str, object],
        dict[str, object],
        dict[str, object],
    ]:
        accepted: list[tuple[int, AnswerDraft]] = []
        candidate_records: list[dict[str, object]] = []
        candidate_method = getattr(self.provider, "answer_candidate", None)
        for candidate_number, perspective in enumerate(
            SYNTHESIS_CANDIDATE_ROLES, start=1
        ):
            try:
                if callable(candidate_method):
                    generated = candidate_method(
                        question=question,
                        paper=paper,
                        ledger=ledger,
                        perspective=perspective,
                    )
                else:
                    generated = self.provider.answer(
                        question=question,
                        paper=paper,
                        ledger=ledger,
                    )
                candidate, trace = self._unwrap_generation(
                    generated,
                    self.provider,
                )
                assembled = self._validate_and_assemble(
                    candidate,
                    ledger,
                    relationships=relationships,
                )
                final_manifest = self._final_answer_manifest(
                    draft=candidate,
                    answer_claims=assembled,
                    ledger_manifest_sha256=str(
                        paper["ledger_manifest_sha256"]
                    ),
                )
                accepted.append((candidate_number, candidate))
                candidate_records.append(
                    _canonical_manifest(
                        {
                            "candidate_number": candidate_number,
                            "perspective": perspective,
                            "status": "accepted",
                            "trace": trace,
                            "final_answer_manifest": final_manifest,
                        }
                    )
                )
            except AnswerGenerationError as exc:
                candidate_records.append(
                    _canonical_manifest(
                        {
                            "candidate_number": candidate_number,
                            "perspective": perspective,
                            "status": "rejected",
                            "error_code": exc.code,
                            "error_type": type(exc).__name__,
                        }
                    )
                )

        candidate_manifest = _canonical_manifest(
            {
                "format": "verified-rag-triple-synthesis-v1",
                "policy_version": TRIPLE_SYNTHESIS_POLICY_VERSION,
                "execution": "sequential_single_resident_model",
                "candidate_count": len(SYNTHESIS_CANDIDATE_ROLES),
                "accepted_candidate_count": len(accepted),
                "ledger_manifest_sha256": paper["ledger_manifest_sha256"],
                "candidates": candidate_records,
            }
        )

        adjudicator = getattr(self.provider, "adjudicate", None)
        if accepted and callable(adjudicator):
            try:
                adjudicated = adjudicator(
                    question=question,
                    paper=paper,
                    ledger=ledger,
                    candidates=accepted,
                )
                accepted_numbers = {
                    candidate_number for candidate_number, _draft in accepted
                }
                if not set(adjudicated.candidate_numbers).issubset(
                    accepted_numbers
                ):
                    raise AnswerValidationError(
                        "The adjudicator referenced a rejected candidate."
                    )
                final_claims = self._validate_and_assemble(
                    adjudicated.draft,
                    ledger,
                    relationships=relationships,
                )
                final_manifest = self._final_answer_manifest(
                    draft=adjudicated.draft,
                    answer_claims=final_claims,
                    ledger_manifest_sha256=str(
                        paper["ledger_manifest_sha256"]
                    ),
                )
                if adjudicated.decision == "select":
                    selected = dict(accepted)[
                        adjudicated.candidate_numbers[0]
                    ]
                    if (
                        canonical_json(selected.model_dump(mode="json"))
                        != canonical_json(
                            adjudicated.draft.model_dump(mode="json")
                        )
                    ):
                        raise AnswerValidationError(
                            "A select adjudication altered the selected candidate."
                        )
                adjudication_manifest = _canonical_manifest(
                    {
                        "format": "verified-rag-synthesis-adjudication-v1",
                        "policy_version": TRIPLE_SYNTHESIS_POLICY_VERSION,
                        "status": "adjudication_passed",
                        "decision": adjudicated.decision,
                        "candidate_numbers": list(
                            adjudicated.candidate_numbers
                        ),
                        "rationale": adjudicated.rationale,
                        "candidate_manifest_sha256": candidate_manifest[
                            "manifest_sha256"
                        ],
                        "ledger_manifest_sha256": paper[
                            "ledger_manifest_sha256"
                        ],
                        "final_answer_manifest_sha256": final_manifest[
                            "manifest_sha256"
                        ],
                        "trace": adjudicated.trace,
                    }
                )
                return (
                    adjudicated.draft,
                    candidate_manifest,
                    adjudication_manifest,
                    adjudicated.trace,
                )
            except AnswerGenerationError:
                pass

        (
            fallback_draft,
            fallback_decision,
            fallback_numbers,
            fallback_reason,
            fallback_trace,
        ) = self._deterministic_adjudication(accepted)
        fallback_claims = self._validate_and_assemble(
            fallback_draft,
            ledger,
            relationships=relationships,
        )
        fallback_final = self._final_answer_manifest(
            draft=fallback_draft,
            answer_claims=fallback_claims,
            ledger_manifest_sha256=str(paper["ledger_manifest_sha256"]),
        )
        adjudication_manifest = _canonical_manifest(
            {
                "format": "verified-rag-synthesis-adjudication-v1",
                "policy_version": TRIPLE_SYNTHESIS_POLICY_VERSION,
                "status": (
                    "deterministic_consensus_passed"
                    if fallback_decision == "select"
                    else "safe_abstention"
                ),
                "decision": fallback_decision,
                "candidate_numbers": fallback_numbers,
                "rationale": fallback_reason,
                "candidate_manifest_sha256": candidate_manifest[
                    "manifest_sha256"
                ],
                "ledger_manifest_sha256": paper["ledger_manifest_sha256"],
                "final_answer_manifest_sha256": fallback_final[
                    "manifest_sha256"
                ],
                "trace": fallback_trace,
            }
        )
        compatibility_trace = (
            next(
                (
                    record["trace"]
                    for record in candidate_records
                    if record["candidate_number"] in fallback_numbers
                    and record["status"] == "accepted"
                ),
                fallback_trace,
            )
            if fallback_decision == "select"
            else fallback_trace
        )
        return (
            fallback_draft,
            candidate_manifest,
            adjudication_manifest,
            compatibility_trace,
        )

    @staticmethod
    def _deterministic_adjudication(
        accepted: list[tuple[int, AnswerDraft]],
    ) -> tuple[
        AnswerDraft,
        Literal["select", "abstain"],
        list[int],
        str,
        dict[str, object],
    ]:
        by_payload: dict[str, list[tuple[int, AnswerDraft]]] = {}
        for candidate_number, draft in accepted:
            key = canonical_json(draft.model_dump(mode="json"))
            by_payload.setdefault(key, []).append((candidate_number, draft))
        consensus = sorted(
            by_payload.values(),
            key=lambda group: (-len(group), group[0][0]),
        )
        if consensus and len(consensus[0]) >= 2:
            numbers = [number for number, _draft in consensus[0]]
            trace = AskService._non_model_trace(
                "two_of_three_exact_consensus",
                "DeterministicLedgerAdjudicator",
            )
            return (
                consensus[0][0][1],
                "select",
                [numbers[0]],
                (
                    "At least two independently generated candidates were "
                    "byte-identical after schema normalization and passed the "
                    "ledger guard."
                ),
                trace,
            )
        draft = AnswerDraft(
            abstained=True,
            abstention_reason=(
                "The independent local synthesis passes did not reach a safely "
                "adjudicated answer. The system abstained rather than selecting an "
                "unsupported or unresolved candidate."
            ),
        )
        trace = AskService._non_model_trace(
            "no_safe_candidate_consensus",
            "DeterministicLedgerAdjudicator",
        )
        return (
            draft,
            "abstain",
            [number for number, _draft in accepted] or [1],
            (
                "No two accepted candidates were identical and the model "
                "adjudicator did not return a valid ledger-grounded result."
            ),
            trace,
        )

    @staticmethod
    def _unwrap_generation(
        generated: AnswerDraft | AnswerGenerationResult,
        provider: AnswerProvider,
    ) -> tuple[AnswerDraft, dict[str, object]]:
        if isinstance(generated, AnswerGenerationResult):
            return generated.draft, generated.trace
        return generated, AskService._non_model_trace(
            "provider_did_not_emit_trace",
            type(provider).__name__,
        )

    @staticmethod
    def _non_model_trace(
        status: str,
        provider_type: str,
    ) -> dict[str, object]:
        return _canonical_manifest(
            {
                "format": "verified-rag-synthesis-trace-v1",
                "policy_version": CORPUS_SYNTHESIS_POLICY_VERSION,
                "status": status,
                "provider_type": provider_type,
                "model_invoked": False,
            }
        )

    @staticmethod
    def _final_answer_manifest(
        *,
        draft: AnswerDraft,
        answer_claims: list[dict[str, object]],
        ledger_manifest_sha256: str | None,
    ) -> dict[str, object]:
        return _canonical_manifest(
            {
                "format": "verified-rag-final-answer-manifest-v1",
                "policy_version": CORPUS_SYNTHESIS_POLICY_VERSION,
                "ledger_manifest_sha256": ledger_manifest_sha256,
                "abstained": draft.abstained,
                "abstention_reason": draft.abstention_reason,
                "statements": [
                    {
                        "answer_claim_key": item["answer_claim_key"],
                        "statement": item["statement"],
                        "statement_type": item["statement_type"],
                        "qualification": item["qualification"],
                        "relationship_id": item["relationship_id"],
                        "citations": item["citations"],
                    }
                    for item in answer_claims
                ],
            }
        )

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
        draft: AnswerDraft,
        ledger: list[dict[str, object]],
        *,
        relationships: list[dict[str, object]] | None = None,
    ) -> list[dict[str, object]]:
        allowed = {
            (item["claim_id"], span["span_id"])
            for item in ledger
            for span in item["evidence"]
        }
        claims_by_id = {
            str(item["claim_id"]): item for item in ledger
        }
        relationships_by_id = {
            str(item["relationship_id"]): item
            for item in relationships or []
        }
        answer_claims: list[dict[str, object]] = []
        answer_claim_keys: set[str] = set()
        for item in draft.answer_claims:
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
            cited_claim_ids = {
                str(citation["claim_id"]) for citation in citations
            }
            cited_items = [claims_by_id[claim_id] for claim_id in cited_claim_ids]
            cited_paper_ids = {
                str(claim.get("paper_id") or "") for claim in cited_items
            }
            cited_source_text = " ".join(
                [
                    str(claim.get("claim_text") or "")
                    for claim in cited_items
                ]
                + [
                    str(span.get("quote_text") or "")
                    for claim in cited_items
                    for span in claim["evidence"]
                ]
            ).casefold()
            statement_text = item.statement.strip()
            statement_lower = statement_text.casefold()
            unsupported_numbers = set(
                re.findall(r"(?<![a-z0-9])[-+]?\d+(?:\.\d+)?%?", statement_lower)
            ) - set(
                re.findall(
                    r"(?<![a-z0-9])[-+]?\d+(?:\.\d+)?%?",
                    cited_source_text,
                )
            )
            if unsupported_numbers:
                raise AnswerValidationError(
                    "A synthesis statement introduced a numeric value that was "
                    "not present in its cited verified evidence."
                )
            causal_patterns = (
                r"\bcause\b",
                r"\bcaused\b",
                r"\bcausal\b",
                r"\bleads to\b",
                r"\bled to\b",
                r"\bresults in\b",
                r"\bresulted in\b",
                r"\bproves\b",
            )
            if any(
                re.search(pattern, statement_lower)
                and not re.search(pattern, cited_source_text)
                for pattern in causal_patterns
            ):
                raise AnswerValidationError(
                    "A synthesis statement introduced an unsupported causal claim."
                )
            aggregation_markers = (
                "pooled",
                "combined average",
                "average across",
                "mean across",
                "overall rate",
            )
            if len(cited_paper_ids) > 1 and any(
                marker in statement_lower for marker in aggregation_markers
            ):
                raise AnswerValidationError(
                    "A synthesis statement introduced an unsupported cross-paper "
                    "calculation."
                )
            if relationships is not None and any(
                claim["verification_status"] == "qualified"
                or claim.get("conditions")
                or str(claim.get("hedges") or "").strip()
                for claim in cited_items
            ) and not str(item.qualification or "").strip():
                raise AnswerValidationError(
                    "A corpus statement citing qualified evidence must preserve "
                    "its qualification explicitly."
                )
            if item.statement_type == "paper_finding":
                if len(cited_paper_ids) > 1:
                    raise AnswerValidationError(
                        "A paper_finding cannot aggregate citations across papers "
                        "without an approved relationship candidate."
                    )
                relationship = None
            else:
                relationship = relationships_by_id.get(str(item.relationship_id))
                if relationship is None:
                    raise AnswerValidationError(
                        "A cross-paper statement referenced an unknown relationship."
                    )
                expected_claim_ids = {
                    str(claim_id) for claim_id in relationship["claim_ids"]
                }
                if cited_claim_ids != expected_claim_ids:
                    raise AnswerValidationError(
                        "A cross-paper statement must cite every claim in its "
                        "relationship candidate and no others."
                    )
                if (
                    item.statement_type == "cross_paper_agreement"
                    and relationship["relationship_type"]
                    != "exact_statement_agreement"
                ):
                    raise AnswerValidationError(
                        "Cross-paper agreement requires an exact-statement "
                        "agreement candidate."
                    )
                if (
                    item.statement_type == "cross_paper_difference"
                    and relationship["relationship_type"]
                    != "unresolved_numeric_tension"
                ):
                    raise AnswerValidationError(
                        "Cross-paper difference requires a deterministic numeric "
                        "tension candidate."
                    )
            stable_payload = {
                "statement": statement_text,
                "statement_type": item.statement_type,
                "qualification": (
                    str(item.qualification).strip()
                    if item.qualification is not None
                    else None
                ),
                "relationship_id": (
                    relationship["relationship_id"] if relationship else None
                ),
                "citations": sorted(
                    citations,
                    key=lambda citation: (
                        str(citation["claim_id"]),
                        str(citation["span_id"]),
                    ),
                ),
            }
            answer_claim_key = "answer-" + hashlib.sha256(
                canonical_json(stable_payload).encode("utf-8")
            ).hexdigest()[:20]
            if answer_claim_key in answer_claim_keys:
                raise AnswerValidationError(
                    "Answer model returned a duplicate factual statement."
                )
            answer_claim_keys.add(answer_claim_key)
            answer_claims.append(
                {
                    "answer_claim_key": answer_claim_key,
                    **stable_payload,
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
            source_rows = connection.execute(
                """
                SELECT statement.statement_key, statement.statement_text,
                       statement.paper_id, statement.source_fidelity_status,
                       statement.summary_mode,
                       citation.evidence_object_id, object.page_start,
                       object.object_kind, citation.supporting_quote
                FROM source_summary_statements statement
                JOIN source_summary_citations citation
                  ON citation.query_run_id = statement.query_run_id
                 AND citation.statement_key = statement.statement_key
                JOIN evidence_objects object
                  ON object.evidence_object_id = citation.evidence_object_id
                WHERE statement.query_run_id = ?
                ORDER BY statement.statement_key, citation.evidence_object_id
                """,
                (query_run_id,),
            ).fetchall()
            review_rows = connection.execute(
                """
                SELECT answer_review_run_id, policy_version, status,
                       source_final_answer_manifest_sha256,
                       source_ledger_manifest_sha256, issue_count,
                       review_manifest_json, created_at
                FROM answer_review_runs WHERE query_run_id = ?
                ORDER BY created_at, answer_review_run_id
                """,
                (query_run_id,),
            ).fetchall()
            revision_rows = connection.execute(
                """
                SELECT answer_revision_id, answer_review_run_id,
                       parent_answer_revision_id, status, answer_text,
                       revision_manifest_json, reason, accepted_by, created_at
                FROM answer_revisions WHERE query_run_id = ?
                ORDER BY created_at, answer_revision_id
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
        for row in source_rows:
            item = grouped.setdefault(
                row["statement_key"],
                {
                    "answer_claim_key": row["statement_key"],
                    "statement_key": row["statement_key"],
                    "statement": row["statement_text"],
                    "paper_id": row["paper_id"],
                    "statement_type": "paper_report",
                    "summary_mode": row["summary_mode"],
                    "ledger_status": "atomic_claim_guard_passed",
                    "source_fidelity_status": row["source_fidelity_status"],
                    "citations": [],
                },
            )
            item["citations"].append(
                {
                    "evidence_object_id": row["evidence_object_id"],
                    "claim_id": row["evidence_object_id"],
                    "span_id": row["evidence_object_id"],
                    "page_start": row["page_start"],
                    "object_kind": row["object_kind"],
                    "supporting_quote": row["supporting_quote"],
                    "reviewer_verdict": None,
                }
            )
        result = dict(query)
        for field in ("coverage_json", "retrieval_json"):
            result[field.removesuffix("_json")] = (
                json.loads(result.pop(field)) if result[field] else None
            )
        result["abstained"] = bool(result["abstained"])
        result["answer_claims"] = list(grouped.values())
        result["answer_reviews"] = [
            {
                **{
                    key: value
                    for key, value in dict(row).items()
                    if key != "review_manifest_json"
                },
                "review_manifest": json.loads(row["review_manifest_json"]),
            }
            for row in review_rows
        ]
        result["answer_revisions"] = [
            {
                **{
                    key: value
                    for key, value in dict(row).items()
                    if key != "revision_manifest_json"
                },
                "revision_manifest": json.loads(row["revision_manifest_json"]),
            }
            for row in revision_rows
        ]
        return result
