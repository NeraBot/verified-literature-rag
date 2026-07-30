from __future__ import annotations

from verified_rag.evidence_compatibility import compare_evidence_rows


def evidence(**changes):
    value = {
        "source_sha256": "a" * 64,
        "page_start": 2,
        "page_end": 2,
        "source_kind": "text",
        "quote_text": "The result was 5.0%.",
        "normalized_quote_hash": "b" * 64,
        "bbox_json": '[{"page":2,"x":10,"y":20,"width":100,"height":20}]',
        "table_cell_json": None,
    }
    value.update(changes)
    return value


def test_exact_evidence_can_carry_review_forward() -> None:
    result = compare_evidence_rows(evidence(), evidence())
    assert result.verdict == "exact"
    assert result.carry_forward_allowed is True


def test_normalized_text_with_nearby_coordinates_can_carry_forward() -> None:
    result = compare_evidence_rows(
        evidence(),
        evidence(
            quote_text="The result was 5.0 %. ",
            bbox_json='[{"page":2,"x":11,"y":20,"width":100,"height":20}]',
        ),
    )
    assert result.verdict == "normalized_equivalent"
    assert result.carry_forward_allowed is True


def test_same_text_in_a_different_region_is_ambiguous() -> None:
    result = compare_evidence_rows(
        evidence(),
        evidence(bbox_json='[{"page":2,"x":300,"y":500,"width":100,"height":20}]'),
    )
    assert result.verdict == "ambiguous"
    assert result.carry_forward_allowed is False


def test_changed_number_or_table_semantics_requires_review() -> None:
    changed_number = compare_evidence_rows(
        evidence(), evidence(normalized_quote_hash="c" * 64)
    )
    changed_headers = compare_evidence_rows(
        evidence(source_kind="table", table_cell_json='{"row":1,"header":"Treatment"}'),
        evidence(source_kind="table", table_cell_json='{"row":1,"header":"Control"}'),
    )
    assert changed_number.verdict == "material_change"
    assert changed_headers.verdict == "material_change"
    assert not changed_number.carry_forward_allowed
    assert not changed_headers.carry_forward_allowed
