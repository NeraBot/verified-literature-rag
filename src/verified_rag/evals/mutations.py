"""Deterministic corruptions of real source sentences.

Every mutator returns a sentence that its source no longer supports, or
``None`` when the sentence offers no unambiguous place to corrupt. Declining
is always preferred: a mutation that leaves the meaning intact would be
counted as a checker escape that never happened.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from itertools import pairwise

_NUMBER = re.compile(r"(?<![\w.,\-−–+/^\[(=])\d+(?:\.\d+)?(?![\w\])/^]|[.,]\d|-\w)")
_LABEL_BEFORE_NUMBER = re.compile(
    r"(?:table|tables|figure|figures|fig\.?|section|sec\.?|equation|eq\.?|"
    r"appendix|algorithm|theorem|lemma|step|chapter|version|part|"
    r"al\.|in)\s*$",
    re.IGNORECASE,
)
_LIST_CONNECTOR = re.compile(
    r"^\s*(?:%|percent)?\s*[,;/&]?\s*(?:and|or|to|vs\.?)?\s*$", re.IGNORECASE
)

_ANTONYMS = {
    "increase": "decrease",
    "increases": "decreases",
    "increased": "decreased",
    "increasing": "decreasing",
    "improve": "degrade",
    "improves": "degrades",
    "improved": "degraded",
    "improvement": "degradation",
    "improvements": "degradations",
    "reduce": "increase",
    "reduces": "increases",
    "reduced": "increased",
    "higher": "lower",
    "outperform": "underperform",
    "outperforms": "underperforms",
    "outperformed": "underperformed",
    "better": "worse",
    "faster": "slower",
    "larger": "smaller",
}
_ANTONYMS |= {
    opposite: word
    for word, opposite in _ANTONYMS.items()
    if opposite not in _ANTONYMS
}
_ANTONYM_PATTERN = re.compile(
    r"\b(" + "|".join(sorted(_ANTONYMS, key=len, reverse=True)) + r")\b"
)

_CERTAINTY = (
    (re.compile(r"\b(?:may|might)\b"), "will"),
    (re.compile(r"\bsuggests\b"), "proves"),
    (re.compile(r"\bsuggest\b"), "prove"),
    (re.compile(r"\b(?:approximately|roughly)\b"), "exactly"),
    (re.compile(r"\b(?:often|usually|sometimes|typically|generally)\b"), "always"),
)


def _eligible_numbers(sentence: str) -> list[re.Match[str]]:
    eligible = []
    for match in _NUMBER.finditer(sentence):
        if _LABEL_BEFORE_NUMBER.search(sentence[: match.start()]):
            continue
        if re.fullmatch(r"(?:19|20)\d{2}", match.group()):
            continue
        eligible.append(match)
    return eligible


def number_change(sentence: str) -> str | None:
    present = set(re.findall(r"\d+(?:\.\d+)?", sentence))
    for match in _eligible_numbers(sentence):
        digits = match.group()
        for step in range(1, 9):
            leading = (int(digits[0]) - 1 + step) % 9 + 1
            replacement = f"{leading}{digits[1:]}"
            if replacement not in present:
                return (
                    sentence[: match.start()] + replacement + sentence[match.end() :]
                )
    return None


def number_swap(sentence: str) -> str | None:
    numbers = _eligible_numbers(sentence)
    for first, second in pairwise(numbers):
        if first.group() == second.group():
            continue
        between = sentence[first.end() : second.start()]
        if _LIST_CONNECTOR.match(between):
            continue
        return (
            sentence[: first.start()]
            + second.group()
            + between
            + first.group()
            + sentence[second.end() :]
        )
    return None


def negation_flip(sentence: str) -> str | None:
    if re.search(r"\bnot (?:only|necessarily|just|all)\b", sentence):
        return None
    if re.search(r"\bcannot\b", sentence):
        return re.sub(r"\bcannot\b", "can", sentence, count=1)
    removed = re.sub(
        r"\b(is|are|was|were|does|do|did|can|could|will) not\b",
        r"\1",
        sentence,
        count=1,
    )
    if removed != sentence:
        return removed
    inserted = re.sub(
        r"\b(is|are|was|were|can|will)\b(?! (?:that|not|no)\b)(?=\s+[a-z])",
        r"\1 not",
        sentence,
        count=1,
    )
    return inserted if inserted != sentence else None


def direction_reverse(sentence: str) -> str | None:
    mutated = _ANTONYM_PATTERN.sub(
        lambda match: _ANTONYMS[match.group(1)], sentence, count=1
    )
    return mutated if mutated != sentence else None


def certainty_inflation(sentence: str) -> str | None:
    for pattern, replacement in _CERTAINTY:
        if pattern.search(sentence):
            return pattern.sub(replacement, sentence, count=1)
    return None


def unsupported_cause(sentence: str) -> str | None:
    if re.search(r"\b(?:because|due to|since|as a result)\b", sentence):
        return None
    return f"{sentence.rstrip('. ')} because of the larger training corpus."


def unsupported_addition(sentence: str) -> str | None:
    return f"{sentence.rstrip('. ')}, and the same holds in every other domain."


SENTENCE_MUTATORS: dict[str, Callable[[str], str | None]] = {
    "number_change": number_change,
    "number_swap": number_swap,
    "negation_flip": negation_flip,
    "direction_reverse": direction_reverse,
    "certainty_inflation": certainty_inflation,
    "unsupported_cause": unsupported_cause,
    "unsupported_addition": unsupported_addition,
}
