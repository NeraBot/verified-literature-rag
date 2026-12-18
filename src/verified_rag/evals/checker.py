"""E3: measure how often an answer checker lets corrupted statements through."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import pymupdf
from pydantic import BaseModel, ConfigDict, Field, model_validator

from verified_rag.db import utc_now
from verified_rag.evals.mutations import SENTENCE_MUTATORS
from verified_rag.evals.stats import trials_to_prove_at_most, wilson_rate
from verified_rag.source_summary import (
    SOURCE_SUMMARY_POLICY,
    EvidenceSummaryService,
    SourceCitation,
    SourceSummaryDraft,
    SourceSummaryStatement,
    SourceSummaryValidationError,
)

CHECKER_EVALUATION_POLICY = "v2-checker-mutation-v1"
MAX_ESCAPE_RATE = 0.01
MAX_FALSE_REJECTION_RATE = 0.10

Arm = Literal["authored", "source_text"]
AuthoredMutation = Literal[
    "number_change",
    "number_swap",
    "negation_flip",
    "direction_reverse",
    "certainty_inflation",
    "scope_drop",
    "comparison_swap",
    "entity_swap",
    "unsupported_cause",
    "unsupported_addition",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AuthoredSeed(_Strict):
    seed_id: str = Field(min_length=1)
    source: str = Field(min_length=20, max_length=1000)
    faithful: str = Field(min_length=10, max_length=1000)
    corruptions: dict[AuthoredMutation, str] = Field(min_length=1)

    @model_validator(mode="after")
    def corruptions_differ(self) -> AuthoredSeed:
        if self.faithful in self.corruptions.values():
            raise ValueError("a corruption must differ from the faithful statement")
        return self


class AuthoredSeedSet(_Strict):
    format: Literal["verified-rag-v2-checker-seeds-v1"]
    description: str
    seeds: list[AuthoredSeed] = Field(min_length=2)

    @model_validator(mode="after")
    def seeds_are_unique(self) -> AuthoredSeedSet:
        if len({seed.seed_id for seed in self.seeds}) != len(self.seeds):
            raise ValueError("seed IDs must be unique")
        return self


@dataclass(frozen=True)
class EvidenceItem:
    evidence_id: str
    paper_id: str
    text: str


@dataclass(frozen=True)
class CheckerCase:
    case_id: str
    arm: Arm
    mutation: str | None
    statement: str
    paper_id: str
    cited: tuple[EvidenceItem, ...]
    ledger: tuple[EvidenceItem, ...]


@dataclass(frozen=True)
class CheckerVerdict:
    accepted: bool
    reason: str | None = None


class StatementChecker(Protocol):
    name: str

    def check(self, case: CheckerCase) -> CheckerVerdict: ...


class CurrentLedgerGuard:
    """Today's deterministic guard, quoting each cited item in full."""

    name = SOURCE_SUMMARY_POLICY

    def check(self, case: CheckerCase) -> CheckerVerdict:
        draft = SourceSummaryDraft(
            statements=[
                SourceSummaryStatement(
                    statement=case.statement,
                    paper_id=case.paper_id,
                    summary_mode="contextual_paraphrase",
                    citations=[
                        SourceCitation(
                            evidence_object_id=item.evidence_id,
                            supporting_quote=item.text,
                        )
                        for item in case.cited
                    ],
                )
            ]
        )
        evidence: list[dict[str, object]] = [
            {
                "evidence_object_id": item.evidence_id,
                "paper_id": item.paper_id,
                "display_text": item.text,
                "page_start": 1,
                "object_kind": "prose",
            }
            for item in case.ledger
        ]
        try:
            EvidenceSummaryService._validate(draft, evidence)
        except SourceSummaryValidationError as error:
            return CheckerVerdict(False, str(error))
        return CheckerVerdict(True)


def _tokens(text: str) -> set[str]:
    return EvidenceSummaryService._content_tokens(text)


def _structural_cases(
    *,
    arm: Arm,
    key: str,
    statement: str,
    item: EvidenceItem,
    other: EvidenceItem,
) -> list[CheckerCase]:
    """Attribution corruptions, which change the citation and not the wording."""

    ledger = (item, other)
    return [
        CheckerCase(
            f"{key}:wrong_paper_label",
            arm,
            "wrong_paper_label",
            statement,
            other.paper_id,
            (item,),
            ledger,
        ),
        CheckerCase(
            f"{key}:misattributed_evidence",
            arm,
            "misattributed_evidence",
            statement,
            other.paper_id,
            (other,),
            ledger,
        ),
        CheckerCase(
            f"{key}:cross_paper_merge",
            arm,
            "cross_paper_merge",
            statement,
            item.paper_id,
            (item, other),
            ledger,
        ),
    ]


def authored_cases(seed_set: AuthoredSeedSet) -> list[CheckerCase]:
    items = [
        EvidenceItem(f"evidence-{seed.seed_id}", f"paper-{seed.seed_id}", seed.source)
        for seed in seed_set.seeds
    ]
    cases: list[CheckerCase] = []
    for seed, item in zip(seed_set.seeds, items, strict=True):
        variants: list[tuple[str | None, str]] = [(None, seed.faithful)]
        variants.extend(seed.corruptions.items())
        cases.extend(
            CheckerCase(
                f"{seed.seed_id}:{mutation or 'faithful'}",
                "authored",
                mutation,
                statement,
                item.paper_id,
                (item,),
                (item,),
            )
            for mutation, statement in variants
        )
        cases.extend(
            _structural_cases(
                arm="authored",
                key=seed.seed_id,
                statement=seed.faithful,
                item=item,
                other=_closest_other_paper(item, items),
            )
        )
    return cases


def _closest_other_paper(
    item: EvidenceItem, candidates: Iterable[EvidenceItem]
) -> EvidenceItem:
    """The most similar sentence elsewhere: the mistake a model would make."""

    tokens = _tokens(item.text)
    others = [other for other in candidates if other.paper_id != item.paper_id]
    if not others:
        raise ValueError("attribution cases need evidence from at least two papers")
    return max(
        others,
        key=lambda other: (
            len(tokens & _tokens(other.text))
            / max(len(tokens | _tokens(other.text)), 1),
            other.evidence_id,
        ),
    )


_LIGATURES = str.maketrans(
    {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"}
)
_ABBREVIATION_END = re.compile(
    r"(?:\bet al|\be\.g|\bi\.e|\bcf|\bvs|\bFig|\bFigs|\bEq|\bEqs|\bSec|\bTab|"
    r"\bNo|\bresp|\bapprox|\bRef|\bRefs|\b[A-Z])\.$"
)


def split_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    for part in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\[(])", text):
        if sentences and _ABBREVIATION_END.search(sentences[-1]):
            sentences[-1] = f"{sentences[-1]} {part}"
        else:
            sentences.append(part)
    return sentences


def _is_clean_claim(sentence: str) -> bool:
    if not 60 <= len(sentence) <= 350 or len(sentence.split()) < 9:
        return False
    if not re.match(r"[A-Z][a-z]*\s", sentence) or not sentence.endswith("."):
        return False
    if re.search(r"@|https?:|arXiv|©|\bet al\b.*\bpp\.|\n", sentence):
        return False
    readable = sum(char.isascii() and (char.isalpha() or char == " ") for char in sentence)
    return readable / len(sentence) >= 0.88


def extract_pdf_sentences(path: Path) -> list[str]:
    """Complete prose sentences from a trusted local development PDF."""

    sentences: list[str] = []
    with pymupdf.open(path) as document:
        for page in document:
            for block in page.get_text("blocks"):
                if block[6] != 0:
                    continue
                raw = str(block[4]).translate(_LIGATURES).strip()
                if re.fullmatch(r"(?:\d+\.?\s*)?references", raw, re.IGNORECASE):
                    return list(dict.fromkeys(sentences))
                text = re.sub(r"(?<=[a-z])-\n(?=[a-z])", "", raw)
                text = " ".join(text.split())
                sentences.extend(
                    sentence
                    for sentence in split_sentences(text)
                    if _is_clean_claim(sentence)
                )
    return list(dict.fromkeys(sentences))


def source_text_cases(
    papers: dict[str, Sequence[str]], *, max_per_mutation: int = 500
) -> list[CheckerCase]:
    """Corrupt real sentences, drawing evenly from every paper."""

    if max_per_mutation < 1:
        raise ValueError("max_per_mutation must be positive")
    items = [
        EvidenceItem(f"{paper_id}-s{index}", paper_id, sentence)
        for paper_id, sentences in sorted(papers.items())
        for index, sentence in enumerate(sentences)
    ]
    by_paper: dict[str, list[EvidenceItem]] = defaultdict(list)
    for item in items:
        by_paper[item.paper_id].append(item)
    interleaved = _interleave(list(by_paper.values()))

    counts: Counter[str] = Counter()
    cases: list[CheckerCase] = []
    for item in interleaved:
        for mutation, mutate in SENTENCE_MUTATORS.items():
            if counts[mutation] >= max_per_mutation:
                continue
            statement = mutate(item.text)
            if statement is None:
                continue
            counts[mutation] += 1
            cases.append(
                CheckerCase(
                    f"{item.evidence_id}:{mutation}",
                    "source_text",
                    mutation,
                    statement,
                    item.paper_id,
                    (item,),
                    (item,),
                )
            )
        if len(by_paper) > 1 and counts["structural"] < max_per_mutation:
            counts["structural"] += 1
            cases.extend(
                _structural_cases(
                    arm="source_text",
                    key=item.evidence_id,
                    statement=item.text,
                    item=item,
                    other=_closest_other_paper(item, items),
                )
            )
    return cases


def _interleave(groups: list[list[EvidenceItem]]) -> list[EvidenceItem]:
    longest = max((len(group) for group in groups), default=0)
    return [
        group[index]
        for index in range(longest)
        for group in groups
        if index < len(group)
    ]


def load_development_papers(directory: Path) -> tuple[
    dict[str, Sequence[str]], list[dict[str, object]]
]:
    papers: dict[str, Sequence[str]] = {}
    manifest: list[dict[str, object]] = []
    for path in sorted(directory.rglob("*.pdf")):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        paper_id = f"paper-{digest[:12]}"
        if paper_id in papers:
            continue
        sentences = extract_pdf_sentences(path)
        papers[paper_id] = sentences
        manifest.append(
            {
                "file": path.name,
                "source_sha256": digest,
                "sentence_count": len(sentences),
            }
        )
    if not papers:
        raise ValueError(f"no PDF files found under {directory}")
    return papers, manifest


def run_checker_evaluation(
    checker: StatementChecker, cases: Sequence[CheckerCase]
) -> tuple[dict[str, object], list[dict[str, object]]]:
    """Return an aggregate report and the per-case outcomes behind it.

    The report carries no paper text, so it can be committed; outcomes do.
    """

    outcomes: list[dict[str, object]] = []
    accepted: Counter[tuple[str, str | None]] = Counter()
    trials: Counter[tuple[str, str | None]] = Counter()
    reasons: dict[tuple[str, str | None], Counter[str]] = defaultdict(Counter)
    for case in cases:
        verdict = checker.check(case)
        key = (case.arm, case.mutation)
        trials[key] += 1
        accepted[key] += verdict.accepted
        if not verdict.accepted:
            reasons[key][verdict.reason or "unspecified"] += 1
        outcomes.append(
            {
                "case_id": case.case_id,
                "arm": case.arm,
                "mutation": case.mutation,
                "accepted": verdict.accepted,
                "reason": verdict.reason,
                "statement": case.statement,
                "cited_text": [item.text for item in case.cited],
            }
        )

    arms: dict[str, dict[str, object]] = {}
    verdicts: list[str] = []
    for arm in sorted({case.arm for case in cases}):
        mutations: dict[str, object] = {}
        for mutation in sorted(
            mutation for key_arm, mutation in trials if key_arm == arm and mutation
        ):
            key = (arm, mutation)
            escape = wilson_rate(accepted[key], trials[key])
            gate = escape.gate_at_most(MAX_ESCAPE_RATE)
            verdicts.append(gate)
            mutations[mutation] = {
                "escape": escape.as_dict(),
                "gate": gate,
                "rejection_reasons": dict(reasons[key].most_common()),
            }
        arms[arm] = {"mutations": mutations}
        faithful = (arm, None)
        if trials[faithful]:
            rejection = wilson_rate(
                trials[faithful] - accepted[faithful], trials[faithful]
            )
            gate = rejection.gate_at_most(MAX_FALSE_REJECTION_RATE)
            verdicts.append(gate)
            arms[arm]["faithful"] = {
                "false_rejection": rejection.as_dict(),
                "gate": gate,
                "rejection_reasons": dict(reasons[faithful].most_common()),
            }

    overall = (
        "fail"
        if "fail" in verdicts
        else "pass"
        if verdicts and set(verdicts) == {"pass"}
        else "inconclusive"
    )
    report: dict[str, object] = {
        "format": "verified-rag-v2-checker-report-v1",
        "policy": CHECKER_EVALUATION_POLICY,
        "created_at": utc_now(),
        "checker": checker.name,
        "case_count": len(cases),
        "gates": {
            "max_escape_rate": MAX_ESCAPE_RATE,
            "max_false_rejection_rate": MAX_FALSE_REJECTION_RATE,
            "decision_rule": "wilson-95-bound",
            "zero_escape_trials_needed": trials_to_prove_at_most(MAX_ESCAPE_RATE),
        },
        "arms": arms,
        "overall": overall,
    }
    return report, outcomes
