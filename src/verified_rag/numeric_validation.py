from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

NUMBER_PATTERN = re.compile(
    r"(?P<operator><=|>=|<|>|≤|≥|=|≈|~)?\s*"
    r"(?P<number>[+\-−]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
    r"(?:[eE][+\-−]?\d+)?)"
    r"(?:\s*[×x]\s*10\s*(?:\^|\*\*)?\s*(?P<power>[+\-−]?\d+))?"
    r"\s*(?P<percent>%|percent\b)?",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True)
class NumericMention:
    raw: str
    value: Decimal
    operator: str | None
    is_percent: bool


@dataclass(frozen=True)
class NumericValidationReport:
    status: Literal["not_applicable", "exact", "normalized_equivalent", "missing"]
    requirements: tuple[NumericMention, ...]
    missing: tuple[NumericMention, ...]
    exact_match_count: int
    normalized_match_count: int
    unit: str | None
    unit_found: bool | None

    @property
    def passed(self) -> bool:
        return self.status != "missing" and self.unit_found is not False

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "requirements": [_mention_dict(item) for item in self.requirements],
            "missing": [_mention_dict(item) for item in self.missing],
            "exact_match_count": self.exact_match_count,
            "normalized_match_count": self.normalized_match_count,
            "unit": self.unit,
            "unit_found": self.unit_found,
            "policy_version": "numeric-local-v2",
        }


def _mention_dict(mention: NumericMention) -> dict[str, object]:
    return {
        "raw": mention.raw,
        "value": str(mention.value),
        "operator": mention.operator,
        "is_percent": mention.is_percent,
    }


def _normal_operator(value: str | None) -> str | None:
    return {"≤": "<=", "≥": ">=", "≈": "~"}.get(value, value)


def extract_numeric_mentions(text: str) -> tuple[NumericMention, ...]:
    mentions: list[NumericMention] = []
    normalized = text.replace("–", "-").replace("—", "-")
    for match in NUMBER_PATTERN.finditer(normalized):
        number = match.group("number").replace(",", "").replace("−", "-")
        try:
            value = Decimal(number)
            if match.group("power") is not None:
                power = int(match.group("power").replace("−", "-"))
                value *= Decimal(10) ** power
        except InvalidOperation:
            continue
        mentions.append(
            NumericMention(
                raw=match.group(0).strip(),
                value=value,
                operator=_normal_operator(match.group("operator")),
                is_percent=bool(match.group("percent")),
            )
        )
    return tuple(mentions)


def requirements_from_value(value: object) -> tuple[NumericMention, ...]:
    requirements: list[NumericMention] = []

    def visit(item: object) -> None:
        if item is None or isinstance(item, bool):
            return
        if isinstance(item, int):
            requirements.append(NumericMention(str(item), Decimal(item), None, False))
            return
        if isinstance(item, float):
            if math.isfinite(item):
                requirements.append(
                    NumericMention(str(item), Decimal(str(item)), None, False)
                )
            return
        if isinstance(item, str):
            requirements.extend(extract_numeric_mentions(item))
            return
        if isinstance(item, dict):
            for nested in item.values():
                visit(nested)
            return
        if isinstance(item, (list, tuple)):
            for nested in item:
                visit(nested)

    visit(value)
    unique: list[NumericMention] = []
    seen: set[tuple[Decimal, str | None, bool]] = set()
    for requirement in requirements:
        key = (requirement.value, requirement.operator, requirement.is_percent)
        if key not in seen:
            seen.add(key)
            unique.append(requirement)
    return tuple(unique)


def verify_numeric_value(
    value: object,
    evidence_texts: Iterable[str],
    *,
    unit: str | None = None,
) -> NumericValidationReport:
    requirements = requirements_from_value(value)
    texts = tuple(text for text in evidence_texts if text)
    if not requirements:
        return NumericValidationReport(
            status="not_applicable",
            requirements=(),
            missing=(),
            exact_match_count=0,
            normalized_match_count=0,
            unit=unit,
            unit_found=None,
        )

    evidence_mentions = tuple(
        mention for text in texts for mention in extract_numeric_mentions(text)
    )
    missing: list[NumericMention] = []
    exact_count = 0
    normalized_count = 0
    folded_text = " ".join(texts).casefold()
    for requirement in requirements:
        candidates = [
            mention
            for mention in evidence_mentions
            if mention.value == requirement.value
            and (
                requirement.operator is None
                or mention.operator == requirement.operator
            )
            and (
                not requirement.is_percent
                or mention.is_percent
            )
        ]
        if not candidates:
            missing.append(requirement)
            continue
        if requirement.raw.casefold() in folded_text:
            exact_count += 1
        else:
            normalized_count += 1

    normalized_unit = (unit or "").strip().casefold()
    unit_found = None if not normalized_unit else normalized_unit in folded_text
    if missing or unit_found is False:
        status: Literal["not_applicable", "exact", "normalized_equivalent", "missing"] = (
            "missing"
        )
    elif normalized_count:
        status = "normalized_equivalent"
    else:
        status = "exact"
    return NumericValidationReport(
        status=status,
        requirements=requirements,
        missing=tuple(missing),
        exact_match_count=exact_count,
        normalized_match_count=normalized_count,
        unit=unit,
        unit_found=unit_found,
    )
