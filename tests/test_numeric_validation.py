from __future__ import annotations

from verified_rag.numeric_validation import (
    extract_numeric_mentions,
    requirements_from_value,
    verify_numeric_value,
)


def test_extract_numeric_mentions_preserves_operators_percent_and_scientific_notation() -> None:
    mentions = extract_numeric_mentions("p ≤ 0.05, response 12.5%, error 2×10^-3")
    assert [(str(item.value), item.operator, item.is_percent) for item in mentions] == [
        ("0.05", "<=", False),
        ("12.5", None, True),
        ("0.002", None, False),
    ]


def test_numeric_gate_accepts_formatting_equivalence_and_records_unit_presence() -> None:
    report = verify_numeric_value(
        {"sample_size": 1200, "p": "< 0.050"},
        ["The sample included 1,200 participants and the result was p < .05."],
        unit="participants",
    )
    assert report.passed
    assert report.status == "normalized_equivalent"
    assert report.unit_found is True


def test_numeric_gate_rejects_missing_value_and_comparison_operator() -> None:
    wrong_value = verify_numeric_value(
        {"effect": 0.95}, ["The reported effect was 0.59."]
    )
    wrong_operator = verify_numeric_value(
        {"p": "< 0.05"}, ["The p-value was 0.05."]
    )
    assert wrong_value.status == "missing"
    assert [str(item.value) for item in wrong_value.missing] == ["0.95"]
    assert wrong_operator.status == "missing"


def test_numeric_gate_rejects_value_when_required_unit_is_absent() -> None:
    report = verify_numeric_value(
        {"sample_size": 1200},
        ["The sample included 1,200 observations."],
        unit="participants",
    )

    assert report.passed is False
    assert report.status == "missing"
    assert report.unit_found is False


def test_numeric_requirements_ignore_booleans_and_deduplicate_values() -> None:
    requirements = requirements_from_value(
        {"count": 20, "duplicate": 20.0, "significant": True, "note": "not reported"}
    )
    assert [(str(item.value), item.operator) for item in requirements] == [("20", None)]
