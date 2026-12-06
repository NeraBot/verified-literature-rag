from __future__ import annotations

import pytest

from verified_rag.evidence_presentation import EvidencePresentationService
from verified_rag.lookup import _responsive_highlight_boxes
from verified_rag.ui import evidence_view, pdf_page_view, review_view


def _source(
    *,
    text: str = "The method updates two adaptive moment estimates.",
    kind: str = "prose",
    page: int | None = 3,
    bbox: list[dict[str, object]] | None = None,
    verification: str = "accepted",
) -> dict[str, object]:
    return {
        "evidence_object_id": "eo-source",
        "paper_id": "p-paper",
        "object_kind": kind,
        "display_text": text,
        "page_start": page,
        "page_end": page,
        "bbox": (
            bbox
            if bbox is not None
            else (
                [
                    {
                        "page": page,
                        "x": 12,
                        "y": 24,
                        "width": 180,
                        "height": 30,
                    }
                ]
                if page is not None
                else []
            )
        ),
        "canonical_payload": {"section": "Method"},
        "verification_state": verification,
    }


def test_presentation_separates_source_fidelity_from_answer_eligibility() -> None:
    eligible = EvidencePresentationService.derive(_source())
    unlocated = EvidencePresentationService.derive(_source(bbox=[]))
    review = EvidencePresentationService.derive(
        _source(verification="needs_review")
    )

    assert eligible.answer_eligibility == "answer_eligible"
    assert eligible.card_title == "Method · Page 3"
    assert eligible.description is None
    assert unlocated.answer_eligibility == "context_only"
    assert unlocated.eligibility_reason == "missing_coordinate_anchor"
    assert review.answer_eligibility == "needs_review"


def test_presentation_quarantines_fragments_bibliography_and_duplicates() -> None:
    fragment = EvidencePresentationService.derive(
        _source(text="...", kind="note")
    )
    bibliography = EvidencePresentationService.derive(
        _source(
            text="Smith, J. 2020. A prior study.",
            kind="note",
            page=None,
        )
    )
    duplicate = EvidencePresentationService.derive(
        _source(),
        duplicate_of="eo-canonical",
    )

    assert fragment.answer_eligibility == "excluded_fragment"
    assert fragment.eligibility_reason == "low_information_fragment"
    assert bibliography.answer_eligibility == "bibliography"
    assert duplicate.answer_eligibility == "excluded_fragment"
    assert duplicate.duplicate_of_evidence_object_id == "eo-canonical"


def test_pdf_viewer_uses_stored_percent_boxes_and_preserves_evidence_id() -> None:
    page = pdf_page_view(
        paper_id="p-paper",
        title="Paper",
        page=3,
        page_count=5,
        highlight={
            "evidence_id": "eo-source",
            "pages": [3],
            "boxes": [
                {
                    "left_percent": 10.0,
                    "top_percent": 20.0,
                    "width_percent": 30.0,
                    "height_percent": 4.0,
                }
            ],
        },
    )

    assert "Highlighted source region" in page
    assert "left:10.00000%" in page
    assert "top:20.00000%" in page
    assert "page=2&amp;evidence=eo-source" in page
    assert "Hide highlight" in page


def test_highlight_geometry_is_responsive_and_high_dpi_invariant() -> None:
    boxes = _responsive_highlight_boxes(
        [
            {
                "page": 3,
                "x": 61.2,
                "y": 158.4,
                "width": 183.6,
                "height": 39.6,
            }
        ],
        page=3,
        page_width=612,
        page_height=792,
    )

    assert len(boxes) == 1
    assert boxes[0]["left_percent"] == pytest.approx(10.0)
    assert boxes[0]["top_percent"] == pytest.approx(20.0)
    assert boxes[0]["width_percent"] == pytest.approx(30.0)
    assert boxes[0]["height_percent"] == pytest.approx(5.0)
    for rendered_width, rendered_height in ((612, 792), (1224, 1584)):
        box = boxes[0]
        assert box["left_percent"] / 100 * rendered_width == (
            rendered_width * 0.1
        )
        assert box["top_percent"] / 100 * rendered_height == (
            rendered_height * 0.2
        )


def test_highlight_geometry_uses_landscape_parser_page_and_clamps_edges() -> None:
    boxes = _responsive_highlight_boxes(
        [
            {
                "page": 2,
                "x": 720,
                "y": 580,
                "width": 100,
                "height": 80,
            },
            {
                "page": 1,
                "x": 10,
                "y": 10,
                "width": 10,
                "height": 10,
            },
        ],
        page=2,
        page_width=792,
        page_height=612,
    )

    assert len(boxes) == 1
    assert boxes[0]["left_percent"] == 720 / 792 * 100
    assert boxes[0]["top_percent"] == 580 / 612 * 100
    assert boxes[0]["width_percent"] == 72 / 792 * 100
    assert boxes[0]["height_percent"] == 32 / 612 * 100


def test_pdf_viewer_does_not_guess_when_exact_region_is_missing() -> None:
    page = pdf_page_view(
        paper_id="p-paper",
        title="Paper",
        page=3,
        page_count=5,
        highlight={
            "evidence_id": "eo-source",
            "pages": [2],
            "boxes": [],
        },
    )

    assert "Exact region unavailable on this page" in page
    assert "No location has been estimated" in page
    assert "<span class='evidence-highlight'" not in page


def test_page_less_evidence_never_defaults_to_page_one() -> None:
    page = evidence_view(
        {
            **_source(page=None),
            "span_id": "eo-source",
            "claim_id": "eo-source",
            "claim_text": "Smith, J. 2020. A prior study.",
            "quote_text": "Smith, J. 2020. A prior study.",
            "verification_status": "accepted",
            "title": "Paper",
            "section": "note",
            "extraction_id": "extraction-1",
            "parse_id": "parse-1",
            "model_config_version": "config-1",
            "card_title": "Reference · Smith, J (2020)",
            "answer_eligibility": "bibliography",
        }
    )

    assert "Document-level; no page anchor" in page
    assert "does not have a verified page anchor" in page
    assert "pdf/view?page=1" not in page


def test_review_page_includes_parser_uncertainty_queue() -> None:
    page = review_view(
        [],
        parser_summary={"pending": 1, "counts": {"pending:high": 1}},
        parser_batches=[
            {
                "paper_id": "p-paper",
                "title": "Paper",
                "highest_severity": "high",
                "item_count": 1,
                "pages": [4],
                "reason_codes": ["coordinate_imbalance"],
                "items": [
                    {
                        "review_item_id": "parser-review-1",
                        "severity": "high",
                        "object_kind": "formula",
                        "reason_code": "coordinate_imbalance",
                        "recommended_action": "confirm_coordinates",
                        "object_key": "formula:4:1",
                        "evidence": {"pages": [4]},
                        "linked_evidence_objects": [
                            {
                                "evidence_object_id": "eo-formula",
                                "object_kind": "formula",
                                "display_text": "x = y + 1",
                                "canonical_payload": {
                                    "latex": "x = y + 1"
                                },
                                "page_start": 4,
                                "card_title": "Formula · Page 4",
                            }
                        ],
                    }
                ],
            }
        ],
    )

    assert "Parser evidence needing review (1)" in page
    assert "Coordinate Imbalance" in page
    assert "Accept source object" in page
    assert "Save checked correction" in page
    assert "Corrected source text" in page
    assert "x = y + 1" in page
    assert "Advanced structured content" in page
    assert "/evidence/eo-formula" in page
    assert "/api/parser-review/" in page
