from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from verified_rag.parser_scoring import (
    ArmName,
    ItemKind,
    ParserScoringAnnotations,
)


class StrictLinkingModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReviewObjectLink(StrictLinkingModel):
    case_id: str = Field(min_length=1)
    object_kind: ItemKind
    object_key: str = Field(min_length=1)
    annotation_item_ids: list[str] = Field(min_length=1)
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def item_ids_are_unique(self) -> ReviewObjectLink:
        if len(self.annotation_item_ids) != len(set(self.annotation_item_ids)):
            raise ValueError("annotation item IDs must be unique within a link")
        return self


class ReviewObjectLinkAdjudication(StrictLinkingModel):
    protocol: Literal["review_object_link_adjudication_v1"]
    status: str = Field(min_length=1)
    source_evaluation_id: str = Field(min_length=1)
    replay_evaluation_id: str = Field(min_length=1)
    gold_path: str = Field(min_length=1)
    gold_sha256: str = Field(pattern=r"^[A-Fa-f0-9]{64}$")
    method: str = Field(min_length=1)
    links: list[ReviewObjectLink] = Field(min_length=1)

    @model_validator(mode="after")
    def canonical_objects_are_unique(self) -> ReviewObjectLinkAdjudication:
        identities = [
            (link.case_id, link.object_kind, link.object_key)
            for link in self.links
        ]
        if len(identities) != len(set(identities)):
            raise ValueError(
                "each canonical object may appear in at most one adjudication link"
            )
        return self


def apply_review_object_links(
    annotations: ParserScoringAnnotations,
    adjudication: ReviewObjectLinkAdjudication,
    *,
    arm: ArmName = "grobid_plus_selective_docling",
) -> tuple[ParserScoringAnnotations, dict[str, object]]:
    if annotations.evaluation_id != adjudication.source_evaluation_id:
        raise ValueError(
            "source annotation evaluation_id does not match link adjudication"
        )

    linked = annotations.model_copy(deep=True)
    linked.evaluation_id = adjudication.replay_evaluation_id
    cases = {case.case_id: case for case in linked.cases}
    linked_gold_items = 0
    linked_false_positives = 0
    assignments = 0

    for link in adjudication.links:
        case = cases.get(link.case_id)
        if case is None:
            raise ValueError(f"unknown annotation case: {link.case_id}")
        gold_items = {item.item_id: item for item in case.gold_items}
        false_positives = {
            item.item_id: item
            for item in case.false_positives
            if item.arm == arm
        }
        for item_id in link.annotation_item_ids:
            gold_item = gold_items.get(item_id)
            false_positive = false_positives.get(item_id)
            if gold_item is not None and false_positive is not None:
                raise ValueError(
                    f"ambiguous annotation item in {link.case_id}: {item_id}"
                )
            if gold_item is not None:
                judgement = gold_item.judgements[arm]
                if not judgement.detected:
                    raise ValueError(
                        "cannot link a canonical prediction to an undetected "
                        f"gold item: {link.case_id}/{item_id}"
                    )
                _validate_kind(link.object_kind, gold_item.kind)
                judgement.predicted_object_keys = sorted(
                    {*judgement.predicted_object_keys, link.object_key}
                )
                linked_gold_items += 1
            elif false_positive is not None:
                _validate_kind(link.object_kind, false_positive.kind)
                false_positive.predicted_object_keys = sorted(
                    {*false_positive.predicted_object_keys, link.object_key}
                )
                linked_false_positives += 1
            else:
                raise ValueError(
                    f"unknown {arm} annotation item in {link.case_id}: {item_id}"
                )
            assignments += 1

    validated = ParserScoringAnnotations.model_validate(linked.model_dump())
    return validated, {
        "protocol": "review_object_link_application_v1",
        "status": adjudication.status,
        "source_evaluation_id": adjudication.source_evaluation_id,
        "output_evaluation_id": adjudication.replay_evaluation_id,
        "arm": arm,
        "canonical_objects_linked": len(adjudication.links),
        "annotation_assignments": assignments,
        "gold_item_assignments": linked_gold_items,
        "false_positive_assignments": linked_false_positives,
    }


def _validate_kind(predicted: ItemKind, annotated: ItemKind) -> None:
    visual_kinds = {"figure", "chart"}
    if predicted == annotated:
        return
    if predicted in visual_kinds and annotated in visual_kinds:
        return
    raise ValueError(
        f"canonical object kind {predicted!r} does not match "
        f"annotation kind {annotated!r}"
    )
