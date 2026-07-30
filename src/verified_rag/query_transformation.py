from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher

QUERY_TRANSFORMATION_POLICY = "deterministic-retrieval-transform-v1"
MAX_TRANSFORMATIONS = 3

_INTENT_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "method",
        (
            "method",
            "methods",
            "approach",
            "approaches",
            "algorithm",
            "algorithms",
            "procedure",
            "procedures",
            "technique",
            "techniques",
        ),
    ),
    (
        "result",
        (
            "result",
            "results",
            "finding",
            "findings",
            "outcome",
            "outcomes",
            "performance",
        ),
    ),
    (
        "limitation",
        (
            "limitation",
            "limitations",
            "weakness",
            "weaknesses",
            "caveat",
            "caveats",
            "threat",
            "threats",
        ),
    ),
    (
        "data",
        (
            "data",
            "dataset",
            "datasets",
            "corpus",
            "corpora",
            "sample",
            "samples",
        ),
    ),
    (
        "formula",
        (
            "formula",
            "formulas",
            "equation",
            "equations",
            "objective",
            "objectives",
        ),
    ),
    ("table", ("table", "tables", "tabular")),
    ("figure", ("figure", "figures", "diagram", "diagrams", "chart", "charts")),
)

_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "method": (
        "method",
        "approach",
        "algorithm",
        "procedure",
        "technique",
        "framework",
        "architecture",
        "implementation",
        "methodology",
        "introduce",
        "propose",
        "present",
        "argue",
        "advocate",
    ),
    "result": ("results", "findings", "outcomes", "performance"),
    "limitation": ("limitations", "weaknesses", "caveats", "threats to validity"),
    "data": ("data", "dataset", "corpus", "samples"),
    "formula": ("formula", "equation", "objective", "update rule"),
    "table": ("table", "tabular results"),
    "figure": ("figure", "diagram", "chart"),
}

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
_SUBSTANTIVE_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "did",
    "do",
    "does",
    "for",
    "from",
    "how",
    "in",
    "is",
    "it",
    "of",
    "on",
    "paper",
    "papers",
    "the",
    "to",
    "what",
    "which",
    "with",
}


@dataclass(frozen=True)
class QueryTransformation:
    transformation_id: str
    transformation_type: str
    query: str
    reason: str
    introduced_terms: tuple[str, ...] = ()

    def as_manifest(self) -> dict[str, object]:
        payload = asdict(self)
        payload["introduced_terms"] = list(self.introduced_terms)
        return payload


class DeterministicQueryTransformer:
    """Produce bounded retrieval variants without changing the user's question."""

    policy_version = QUERY_TRANSFORMATION_POLICY

    def transform(self, question: str) -> list[QueryTransformation]:
        original = " ".join(question.split())
        if not original:
            raise ValueError("A query transformation requires a question")

        variants: list[tuple[str, str, str, tuple[str, ...]]] = []
        corrected = self._correct_intent_typo(original)
        working = corrected or original
        if corrected and corrected.casefold() != original.casefold():
            variants.append(
                (
                    "intent_typo_correction",
                    corrected,
                    "Corrected one high-confidence misspelling of an allow-listed intent term.",
                    (),
                )
            )

        if re.search(r"\bpre[- ]train(?:ed|ing)?\b", working, flags=re.IGNORECASE):
            variants.append(
                (
                    "orthographic_normalization",
                    f"{working} pretraining pretrained",
                    "Added joined inflections of the explicit pre-train term for retrieval.",
                    ("pretraining", "pretrained"),
                )
            )

        intents = self._detected_intents(working)
        if intents:
            expansion = tuple(
                dict.fromkeys(
                    term for intent in intents[:2] for term in _EXPANSIONS[intent]
                )
            )
            existing = {token.casefold() for token in _TOKEN_RE.findall(working)}
            introduced = tuple(
                term for term in expansion if term.casefold() not in existing
            )
            if introduced:
                variants.append(
                    (
                        "terminology_expansion",
                        f"{working} {' '.join(introduced)}",
                        "Expanded the explicit "
                        + " and ".join(intents[:2])
                        + " intent with allow-listed retrieval synonyms.",
                        introduced,
                    )
                )

        decomposed = self._decompose_explicit_parts(working)
        for part in decomposed:
            variants.append(
                (
                    "explicit_subquestion",
                    part,
                    "Retrieved one substantive clause already explicit in the original question.",
                    (),
                )
            )

        results: list[QueryTransformation] = []
        seen = {original.casefold()}
        for transformation_type, query, reason, introduced_terms in variants:
            normalized = " ".join(query.split())
            if normalized.casefold() in seen:
                continue
            seen.add(normalized.casefold())
            results.append(
                QueryTransformation(
                    transformation_id=f"qt-{len(results) + 1}",
                    transformation_type=transformation_type,
                    query=normalized,
                    reason=reason,
                    introduced_terms=introduced_terms,
                )
            )
            if len(results) >= MAX_TRANSFORMATIONS:
                break
        return results

    @staticmethod
    def _detected_intents(question: str) -> list[str]:
        tokens = {token.casefold() for token in _TOKEN_RE.findall(question)}
        detected: list[str] = []
        for intent, terms in _INTENT_TERMS:
            if tokens.intersection(terms):
                detected.append(intent)
        lowered = question.casefold()
        if (
            "method" not in detected
            and re.search(
                r"\bhow\s+(?:do|does|did|can|could|is|are|was|were)\b", lowered
            )
            and not re.search(r"\bhow\s+(?:many|much|often|long)\b", lowered)
        ):
            detected.insert(0, "method")
        return detected

    @staticmethod
    def _correct_intent_typo(question: str) -> str | None:
        known = {
            term
            for _intent, terms in _INTENT_TERMS
            for term in terms
            if len(term) >= 5 and " " not in term
        }
        tokens = list(_TOKEN_RE.finditer(question))
        correction: tuple[re.Match[str], str] | None = None
        best_ratio = 0.0
        for match in tokens:
            token = match.group(0).casefold()
            if token in known or len(token) < 5:
                continue
            for candidate in known:
                if abs(len(token) - len(candidate)) > 1:
                    continue
                ratio = SequenceMatcher(None, token, candidate).ratio()
                if ratio >= 0.86 and ratio > best_ratio:
                    best_ratio = ratio
                    correction = (match, candidate)
        if correction is None:
            return None
        match, replacement = correction
        return question[: match.start()] + replacement + question[match.end() :]

    @staticmethod
    def _decompose_explicit_parts(question: str) -> list[str]:
        parts = re.split(r"\s+(?:and|versus|vs\.?)\s+", question, flags=re.IGNORECASE)
        if len(parts) < 2:
            return []
        substantive_parts: list[str] = []
        for part in parts:
            tokens = {
                token.casefold()
                for token in _TOKEN_RE.findall(part)
                if token.casefold() not in _SUBSTANTIVE_STOPWORDS
            }
            if len(tokens) >= 2:
                substantive_parts.append(part.strip(" ?.,;:"))
        return substantive_parts[:2] if len(substantive_parts) >= 2 else []
