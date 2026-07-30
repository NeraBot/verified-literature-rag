from __future__ import annotations

from verified_rag.query_transformation import (
    MAX_TRANSFORMATIONS,
    DeterministicQueryTransformer,
)


def test_query_transformation_preserves_original_and_expands_explicit_intent() -> None:
    question = "What approach does BERT use?"
    transformed = DeterministicQueryTransformer().transform(question)

    assert 1 <= len(transformed) <= MAX_TRANSFORMATIONS
    assert transformed[0].transformation_type == "terminology_expansion"
    assert "BERT" in transformed[0].query
    assert {"method", "algorithm", "procedure"}.issubset(
        set(transformed[0].introduced_terms)
    )
    assert question == "What approach does BERT use?"


def test_query_transformation_corrects_only_allowlisted_intent_typo() -> None:
    transformed = DeterministicQueryTransformer().transform(
        "What are the limtations of this paper?"
    )

    assert transformed[0].transformation_type == "intent_typo_correction"
    assert "limitation" in transformed[0].query.casefold()
    assert all("causal" not in item.query.casefold() for item in transformed)


def test_query_transformation_decomposes_only_explicit_subquestions() -> None:
    transformed = DeterministicQueryTransformer().transform(
        "Which datasets were used and what performance was reported?"
    )
    subquestions = [
        item.query
        for item in transformed
        if item.transformation_type == "explicit_subquestion"
    ]

    assert subquestions == ["Which datasets were used", "what performance was reported"]
    assert all(
        item.introduced_terms == ()
        for item in transformed
        if item.query in subquestions
    )


def test_query_transformation_does_not_invent_for_entity_only_question() -> None:
    transformed = DeterministicQueryTransformer().transform("When was BERT published?")

    assert transformed == []


def test_how_construction_expands_method_intent_without_changing_original() -> None:
    transformer = DeterministicQueryTransformer()

    transformed = transformer.transform(
        "How does BERT pre-train language representations?"
    )

    method_expansion = next(
        item
        for item in transformed
        if item.transformation_type == "terminology_expansion"
    )
    assert "method" in method_expansion.introduced_terms
    assert method_expansion.query.startswith("How does BERT")
