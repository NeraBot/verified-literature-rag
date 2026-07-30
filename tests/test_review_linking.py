from __future__ import annotations

import pytest

from verified_rag.parser_scoring import ParserScoringAnnotations
from verified_rag.review_linking import (
    ReviewObjectLinkAdjudication,
    apply_review_object_links,
)


def test_apply_review_object_links_supports_merged_gold_and_false_positive() -> None:
    annotations = _annotations()
    adjudication = ReviewObjectLinkAdjudication.model_validate(
        {
            "protocol": "review_object_link_adjudication_v1",
            "status": "human_adjudicated",
            "source_evaluation_id": "source-evaluation",
            "replay_evaluation_id": "replay-evaluation",
            "gold_path": "gold.json",
            "gold_sha256": "a" * 64,
            "method": "Compared canonical objects to fixed annotations.",
            "links": [
                {
                    "case_id": "case-1",
                    "object_kind": "table",
                    "object_key": "specialist:2",
                    "annotation_item_ids": ["gold-1", "gold-2"],
                    "basis": "merged_table_region",
                },
                {
                    "case_id": "case-1",
                    "object_kind": "formula",
                    "object_key": "specialist:3",
                    "annotation_item_ids": ["fp-1"],
                    "basis": "reviewed_false_positive",
                },
            ],
        }
    )

    linked, summary = apply_review_object_links(annotations, adjudication)

    assert annotations.evaluation_id == "source-evaluation"
    assert linked.evaluation_id == "replay-evaluation"
    assert (
        linked.cases[0]
        .gold_items[0]
        .judgements["grobid_plus_selective_docling"]
        .predicted_object_keys
        == ["specialist:2"]
    )
    assert (
        linked.cases[0]
        .gold_items[1]
        .judgements["grobid_plus_selective_docling"]
        .predicted_object_keys
        == ["specialist:2"]
    )
    assert linked.cases[0].false_positives[0].predicted_object_keys == [
        "specialist:3"
    ]
    assert summary["canonical_objects_linked"] == 2
    assert summary["annotation_assignments"] == 3
    assert summary["gold_item_assignments"] == 2
    assert summary["false_positive_assignments"] == 1


def test_apply_review_object_links_rejects_unknown_annotation_item() -> None:
    adjudication = ReviewObjectLinkAdjudication.model_validate(
        {
            "protocol": "review_object_link_adjudication_v1",
            "status": "human_adjudicated",
            "source_evaluation_id": "source-evaluation",
            "replay_evaluation_id": "replay-evaluation",
            "gold_path": "gold.json",
            "gold_sha256": "a" * 64,
            "method": "Compared canonical objects to fixed annotations.",
            "links": [
                {
                    "case_id": "case-1",
                    "object_kind": "table",
                    "object_key": "specialist:2",
                    "annotation_item_ids": ["missing"],
                    "basis": "manual",
                }
            ],
        }
    )

    with pytest.raises(ValueError, match="unknown .* annotation item"):
        apply_review_object_links(_annotations(), adjudication)


def _annotations() -> ParserScoringAnnotations:
    detected = {
        "detected": True,
        "predicted_pages": [1],
        "predicted_object_keys": [],
        "content_exact": False,
        "coordinates_correct": True,
        "checks": {"presence": True},
        "predicted_content": None,
    }
    return ParserScoringAnnotations.model_validate(
        {
            "protocol": "parser_ab_annotations_v1",
            "evaluation_id": "source-evaluation",
            "cases": [
                {
                    "case_id": "case-1",
                    "source_sha256": "b" * 64,
                    "page_count": 1,
                    "gold_items": [
                        {
                            "item_id": item_id,
                            "kind": "table",
                            "pages": [1],
                            "required_checks": ["presence"],
                            "judgements": {
                                "grobid_only": detected,
                                "grobid_plus_selective_docling": detected,
                            },
                        }
                        for item_id in ("gold-1", "gold-2")
                    ],
                    "false_positives": [
                        {
                            "item_id": "fp-1",
                            "arm": "grobid_plus_selective_docling",
                            "kind": "formula",
                            "predicted_pages": [1],
                            "reason": "Reviewed duplicate formula.",
                        }
                    ],
                }
            ],
        }
    )
