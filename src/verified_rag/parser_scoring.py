from __future__ import annotations

import copy
import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


ArmName = Literal["grobid_only", "grobid_plus_selective_docling"]
ItemKind = Literal["table", "formula", "algorithm", "figure", "chart", "prose"]
ARMS: tuple[ArmName, ...] = (
    "grobid_only",
    "grobid_plus_selective_docling",
)
KINDS: tuple[ItemKind, ...] = (
    "table",
    "formula",
    "algorithm",
    "figure",
    "chart",
    "prose",
)


class StrictScoringModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ItemJudgement(StrictScoringModel):
    detected: bool
    predicted_pages: list[int] = Field(default_factory=list)
    predicted_object_keys: list[str] = Field(default_factory=list)
    content_exact: bool | None = None
    coordinates_correct: bool | None = None
    checks: dict[str, bool] = Field(default_factory=dict)
    predicted_content: str | None = None

    @model_validator(mode="after")
    def detection_controls_details(self) -> ItemJudgement:
        if self.predicted_pages != sorted(set(self.predicted_pages)):
            raise ValueError("predicted pages must be sorted and unique")
        if self.predicted_object_keys != sorted(set(self.predicted_object_keys)):
            raise ValueError("predicted object keys must be sorted and unique")
        if self.detected:
            if not self.predicted_pages:
                raise ValueError("a detected item requires predicted pages")
            if self.content_exact is None or self.coordinates_correct is None:
                raise ValueError(
                    "a detected item requires content and coordinate judgements"
                )
        elif (
            self.predicted_pages
            or self.predicted_object_keys
            or self.content_exact is not None
            or self.coordinates_correct is not None
            or self.checks
            or self.predicted_content is not None
        ):
            raise ValueError("an undetected item cannot contain prediction judgements")
        return self


class GoldItem(StrictScoringModel):
    item_id: str = Field(min_length=1)
    kind: ItemKind
    pages: list[int] = Field(min_length=1)
    description: str | None = None
    required_checks: list[str] = Field(default_factory=list)
    gold_content: str | None = None
    judgements: dict[ArmName, ItemJudgement]

    @model_validator(mode="after")
    def complete_and_unique(self) -> GoldItem:
        if self.pages != sorted(set(self.pages)):
            raise ValueError("gold pages must be sorted and unique")
        if self.required_checks != sorted(set(self.required_checks)):
            raise ValueError("required checks must be sorted and unique")
        if set(self.judgements) != set(ARMS):
            raise ValueError("every gold item requires both parser-arm judgements")
        required = set(self.required_checks)
        for judgement in self.judgements.values():
            if judgement.detected and set(judgement.checks) != required:
                raise ValueError(
                    "detected item checks must exactly match required_checks"
                )
        return self


class FalsePositive(StrictScoringModel):
    item_id: str = Field(min_length=1)
    arm: ArmName
    kind: ItemKind
    predicted_pages: list[int] = Field(min_length=1)
    predicted_object_keys: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def pages_are_unique(self) -> FalsePositive:
        if self.predicted_pages != sorted(set(self.predicted_pages)):
            raise ValueError("false-positive pages must be sorted and unique")
        if self.predicted_object_keys != sorted(set(self.predicted_object_keys)):
            raise ValueError("predicted object keys must be sorted and unique")
        return self


class CaseAnnotations(StrictScoringModel):
    case_id: str = Field(min_length=1)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_count: int = Field(gt=0)
    gold_items: list[GoldItem] = Field(default_factory=list)
    false_positives: list[FalsePositive] = Field(default_factory=list)

    @model_validator(mode="after")
    def ids_and_pages_are_valid(self) -> CaseAnnotations:
        ids = [item.item_id for item in self.gold_items] + [
            item.item_id for item in self.false_positives
        ]
        if len(ids) != len(set(ids)):
            raise ValueError("annotation item IDs must be unique within a case")
        pages = [page for item in self.gold_items for page in item.pages]
        pages += [
            page
            for item in self.gold_items
            for judgement in item.judgements.values()
            for page in judgement.predicted_pages
        ]
        pages += [
            page for item in self.false_positives for page in item.predicted_pages
        ]
        if any(page < 1 or page > self.page_count for page in pages):
            raise ValueError("annotation page falls outside the source PDF")
        return self


class ParserScoringAnnotations(StrictScoringModel):
    protocol: Literal["parser_ab_annotations_v1"] = "parser_ab_annotations_v1"
    evaluation_id: str = Field(min_length=1)
    cases: list[CaseAnnotations] = Field(min_length=1)

    @model_validator(mode="after")
    def case_ids_are_unique(self) -> ParserScoringAnnotations:
        ids = [case.case_id for case in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError("annotation case IDs must be unique")
        return self


def score_parser_ab(
    report: dict[str, object], annotations: ParserScoringAnnotations
) -> dict[str, object]:
    _validate_report_identity(report, annotations)
    case_scores: list[dict[str, object]] = []
    for case in annotations.cases:
        arms = {
            arm: {kind: _score_kind(case, arm, kind) for kind in KINDS}
            for arm in ARMS
        }
        case_scores.append({"case_id": case.case_id, "arms": arms})
    score = {
        "protocol": "parser_ab_score_v1",
        "evaluation_id": annotations.evaluation_id,
        "case_ids": [case.case_id for case in annotations.cases],
        "gold_object_count": sum(len(case.gold_items) for case in annotations.cases),
        "definitions": {
            "precision_recall_f1": "Object detection against human-reviewed gold items.",
            "accuracy": (
                "Page-level presence/absence accuracy over the finite set of PDF pages: "
                "(TP + TN) / (TP + TN + FP + FN)."
            ),
            "content_accuracy": (
                "Gold objects with exact content divided by all gold objects; a miss is incorrect."
            ),
            "coordinate_accuracy": (
                "Gold objects with correct original-PDF coordinates divided by all gold objects; "
                "a miss is incorrect."
            ),
            "content_similarity": (
                "Optional diagnostic metrics over supplied gold and predicted content. "
                "Strict exact-content accuracy remains authoritative; normalization "
                "does not convert an inexact object into an exact one."
            ),
        },
        "cases": case_scores,
        "aggregate": {
            "micro": _micro_average(case_scores),
            "macro": _macro_average(case_scores),
        },
        "error_taxonomy": _error_taxonomy(annotations),
    }
    score["aggregate"]["overall_micro"] = _overall_micro(
        score["aggregate"]["micro"]
    )
    return score


def select_evaluation_cases(
    report: dict[str, object],
    annotations: ParserScoringAnnotations,
    case_ids: Sequence[str],
) -> tuple[dict[str, object], ParserScoringAnnotations]:
    """Return checksum-bound report and annotation views for a fixed case subset."""
    requested = list(dict.fromkeys(case_ids))
    if not requested:
        raise ValueError("at least one parser evaluation case must be selected")
    report_cases = {
        str(case.get("case_id")): case
        for case in report.get("cases", [])
        if isinstance(case, dict)
    }
    annotation_cases = {case.case_id: case for case in annotations.cases}
    missing_report = sorted(set(requested) - set(report_cases))
    missing_annotations = sorted(set(requested) - set(annotation_cases))
    if missing_report or missing_annotations:
        raise ValueError(
            "selected cases must exist in both inputs: "
            f"missing_report={missing_report}, "
            f"missing_annotations={missing_annotations}"
        )
    selected_report = copy.deepcopy(report)
    selected_report["cases"] = [report_cases[case_id] for case_id in requested]
    selected_annotations = annotations.model_copy(
        update={"cases": [annotation_cases[case_id] for case_id in requested]},
        deep=True,
    )
    return selected_report, selected_annotations


def _validate_report_identity(
    report: dict[str, object], annotations: ParserScoringAnnotations
) -> None:
    if report.get("evaluation_id") != annotations.evaluation_id:
        raise ValueError("annotation evaluation_id does not match the parser report")
    report_cases = {
        str(case.get("case_id")): case
        for case in report.get("cases", [])
        if isinstance(case, dict)
    }
    if set(report_cases) != {case.case_id for case in annotations.cases}:
        raise ValueError("annotations must cover every parser report case exactly once")
    for annotated in annotations.cases:
        source = report_cases[annotated.case_id].get("source", {})
        if not isinstance(source, dict):
            raise ValueError(f"parser report case {annotated.case_id} has no source")
        if source.get("sha256") != annotated.source_sha256:
            raise ValueError(f"source checksum mismatch for {annotated.case_id}")
        if source.get("page_count") != annotated.page_count:
            raise ValueError(f"source page count mismatch for {annotated.case_id}")


def _score_kind(
    case: CaseAnnotations, arm: ArmName, kind: ItemKind
) -> dict[str, object]:
    gold = [item for item in case.gold_items if item.kind == kind]
    false_positives = [
        item
        for item in case.false_positives
        if item.arm == arm and item.kind == kind
    ]
    true_positive = sum(item.judgements[arm].detected for item in gold)
    false_negative = len(gold) - true_positive
    false_positive = len(false_positives)
    detection = _detection_metrics(true_positive, false_positive, false_negative)

    gold_pages = {page for item in gold for page in item.pages}
    predicted_pages = {
        page
        for item in gold
        if item.judgements[arm].detected
        for page in item.judgements[arm].predicted_pages
    }
    predicted_pages.update(
        page for item in false_positives for page in item.predicted_pages
    )
    page_true_positive = len(gold_pages & predicted_pages)
    page_false_positive = len(predicted_pages - gold_pages)
    page_false_negative = len(gold_pages - predicted_pages)
    page_true_negative = case.page_count - len(gold_pages | predicted_pages)
    page_presence = _classification_metrics(
        page_true_positive,
        page_false_positive,
        page_false_negative,
        page_true_negative,
    )

    content_correct = sum(
        item.judgements[arm].detected
        and item.judgements[arm].content_exact is True
        for item in gold
    )
    coordinates_correct = sum(
        item.judgements[arm].detected
        and item.judgements[arm].coordinates_correct is True
        for item in gold
    )
    checks: dict[str, dict[str, int | float | None]] = {}
    check_names = sorted({name for item in gold for name in item.required_checks})
    for name in check_names:
        applicable = [item for item in gold if name in item.required_checks]
        correct = sum(
            item.judgements[arm].detected
            and item.judgements[arm].checks.get(name) is True
            for item in applicable
        )
        checks[name] = _accuracy_count(correct, len(applicable))
    return {
        "precision": detection["precision"],
        "recall": detection["recall"],
        "f1": detection["f1"],
        "accuracy": page_presence["accuracy"],
        "object_detection": detection,
        "page_presence": page_presence,
        "content_accuracy": _accuracy_count(content_correct, len(gold)),
        "coordinate_accuracy": _accuracy_count(coordinates_correct, len(gold)),
        "content_similarity": _content_similarity(gold, arm),
        "checks": checks,
    }


def _detection_metrics(tp: int, fp: int, fn: int) -> dict[str, int | float | None]:
    precision = _ratio(tp, tp + fp)
    if precision is None and fn > 0:
        precision = 0.0
    recall = _ratio(tp, tp + fn)
    f1 = (
        _ratio(2 * precision * recall, precision + recall)
        if precision is not None and recall is not None and precision + recall > 0
        else 0.0
        if precision is not None and recall is not None
        else None
    )
    return {"tp": tp, "fp": fp, "fn": fn, "precision": precision, "recall": recall, "f1": f1}


def _classification_metrics(
    tp: int, fp: int, fn: int, tn: int
) -> dict[str, int | float | None]:
    return {
        **_detection_metrics(tp, fp, fn),
        "tn": tn,
        "accuracy": _ratio(tp + tn, tp + fp + fn + tn),
    }


def _accuracy_count(correct: int, total: int) -> dict[str, int | float | None]:
    return {"correct": correct, "total": total, "accuracy": _ratio(correct, total)}


def _content_similarity(
    gold: list[GoldItem], arm: ArmName
) -> dict[str, object]:
    eligible = [item for item in gold if item.gold_content is not None]
    raw_exact = 0
    normalized_exact = 0
    token_precision = 0.0
    token_recall = 0.0
    token_f1 = 0.0
    character_accuracy = 0.0
    for item in eligible:
        expected = item.gold_content or ""
        judgement = item.judgements[arm]
        predicted = (
            judgement.predicted_content
            if judgement.detected and judgement.predicted_content is not None
            else ""
        )
        raw_exact += predicted == expected
        normalized_expected = _normalize_diagnostic_text(expected)
        normalized_predicted = _normalize_diagnostic_text(predicted)
        normalized_exact += normalized_predicted == normalized_expected
        token_metrics = _diagnostic_token_metrics(
            normalized_expected,
            normalized_predicted,
        )
        token_precision += token_metrics["precision"]
        token_recall += token_metrics["recall"]
        token_f1 += token_metrics["f1"]
        character_accuracy += _character_accuracy(
            normalized_expected,
            normalized_predicted,
        )
    total = len(eligible)
    return {
        "policy_version": "content-diagnostics-v1",
        "evaluated": total,
        "misses_score_zero": True,
        "raw_exact": _accuracy_count(raw_exact, total),
        "normalized_exact": _accuracy_count(normalized_exact, total),
        "mean_token_precision": _ratio(token_precision, total),
        "mean_token_recall": _ratio(token_recall, total),
        "mean_token_f1": _ratio(token_f1, total),
        "mean_character_accuracy": _ratio(character_accuracy, total),
    }


def _normalize_diagnostic_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).replace("\u00ad", "")
    value = re.sub(
        r"(?<=[a-z])-\s*(?:\r?\n)+\s*(?=[a-z])",
        "",
        value,
    )
    return " ".join(value.split())


def _diagnostic_tokens(value: str) -> list[str]:
    return [
        token.casefold()
        for token in re.findall(r"\w+(?:['’]\w+)?|[^\w\s]", value)
    ]


def _diagnostic_token_metrics(
    expected: str,
    predicted: str,
) -> dict[str, float]:
    from collections import Counter

    left = _diagnostic_tokens(expected)
    right = _diagnostic_tokens(predicted)
    intersection = sum((Counter(left) & Counter(right)).values())
    precision = intersection / len(right) if right else (1.0 if not left else 0.0)
    recall = intersection / len(left) if left else (1.0 if not right else 0.0)
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    return {"precision": precision, "recall": recall, "f1": f1}


def _character_accuracy(expected: str, predicted: str) -> float:
    denominator = max(len(expected), len(predicted))
    if denominator == 0:
        return 1.0
    return max(0.0, 1.0 - _levenshtein(expected, predicted) / denominator)


def _levenshtein(left: str, right: str) -> int:
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for left_index, left_character in enumerate(left, start=1):
        current = [left_index]
        for right_index, right_character in enumerate(right, start=1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[right_index] + 1,
                    previous[right_index - 1]
                    + (left_character != right_character),
                )
            )
        previous = current
    return previous[-1]


def _ratio(numerator: float, denominator: float) -> float | None:
    return round(numerator / denominator, 6) if denominator else None


def _micro_average(case_scores: list[dict[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for arm in ARMS:
        arm_scores: dict[str, object] = {}
        for kind in KINDS:
            values = [case["arms"][arm][kind] for case in case_scores]
            object_counts = _sum_counts(values, "object_detection", ("tp", "fp", "fn"))
            page_counts = _sum_counts(values, "page_presence", ("tp", "fp", "fn", "tn"))
            content = _sum_counts(values, "content_accuracy", ("correct", "total"))
            coordinates = _sum_counts(values, "coordinate_accuracy", ("correct", "total"))
            detection = _detection_metrics(
                object_counts["tp"], object_counts["fp"], object_counts["fn"]
            )
            page_presence = _classification_metrics(
                page_counts["tp"],
                page_counts["fp"],
                page_counts["fn"],
                page_counts["tn"],
            )
            arm_scores[kind] = {
                "precision": detection["precision"],
                "recall": detection["recall"],
                "f1": detection["f1"],
                "accuracy": page_presence["accuracy"],
                "object_detection": detection,
                "page_presence": page_presence,
                "content_accuracy": _accuracy_count(content["correct"], content["total"]),
                "coordinate_accuracy": _accuracy_count(
                    coordinates["correct"], coordinates["total"]
                ),
                "content_similarity": _aggregate_content_similarity(values),
                "checks": _micro_checks(values),
            }
        result[arm] = arm_scores
    return result


def _macro_average(case_scores: list[dict[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for arm in ARMS:
        arm_scores: dict[str, object] = {}
        for kind in KINDS:
            values = [case["arms"][arm][kind] for case in case_scores]
            arm_scores[kind] = {
                metric: _mean([value[metric] for value in values])
                for metric in ("precision", "recall", "f1", "accuracy")
            }
            arm_scores[kind]["content_accuracy"] = _mean(
                [value["content_accuracy"]["accuracy"] for value in values]
            )
            arm_scores[kind]["coordinate_accuracy"] = _mean(
                [value["coordinate_accuracy"]["accuracy"] for value in values]
            )
            arm_scores[kind]["content_similarity"] = {
                name: _mean(
                    [
                        value["content_similarity"][name]
                        for value in values
                    ]
                )
                for name in (
                    "mean_token_precision",
                    "mean_token_recall",
                    "mean_token_f1",
                    "mean_character_accuracy",
                )
            }
        result[arm] = arm_scores
    return result


def _overall_micro(micro_scores: dict[str, object]) -> dict[str, object]:
    result: dict[str, object] = {}
    for arm in ARMS:
        values = [micro_scores[arm][kind] for kind in KINDS]
        object_counts = _sum_counts(values, "object_detection", ("tp", "fp", "fn"))
        page_counts = _sum_counts(
            values, "page_presence", ("tp", "fp", "fn", "tn")
        )
        content = _sum_counts(values, "content_accuracy", ("correct", "total"))
        coordinates = _sum_counts(
            values, "coordinate_accuracy", ("correct", "total")
        )
        detection = _detection_metrics(
            object_counts["tp"], object_counts["fp"], object_counts["fn"]
        )
        page_presence = _classification_metrics(
            page_counts["tp"],
            page_counts["fp"],
            page_counts["fn"],
            page_counts["tn"],
        )
        result[arm] = {
            "precision": detection["precision"],
            "recall": detection["recall"],
            "f1": detection["f1"],
            "accuracy": page_presence["accuracy"],
            "object_detection": detection,
            "page_presence": page_presence,
            "content_accuracy": _accuracy_count(
                content["correct"], content["total"]
            ),
            "coordinate_accuracy": _accuracy_count(
                coordinates["correct"], coordinates["total"]
            ),
            "content_similarity": _aggregate_content_similarity(values),
            "checks": _micro_checks(values),
        }
    return result


def _error_taxonomy(
    annotations: ParserScoringAnnotations,
) -> dict[str, object]:
    aggregate = {arm: defaultdict(int) for arm in ARMS}
    by_kind = {
        arm: {kind: defaultdict(int) for kind in KINDS} for arm in ARMS
    }
    by_case: dict[str, dict[str, dict[str, int]]] = {}

    def record(
        arm: ArmName, kind: ItemKind, case_id: str, category: str
    ) -> None:
        aggregate[arm][category] += 1
        by_kind[arm][kind][category] += 1
        case_values = by_case.setdefault(
            case_id, {name: defaultdict(int) for name in ARMS}
        )
        case_values[arm][category] += 1

    for case in annotations.cases:
        for item in case.gold_items:
            for arm in ARMS:
                judgement = item.judgements[arm]
                if not judgement.detected:
                    record(arm, item.kind, case.case_id, "missed_object")
                    continue
                if judgement.predicted_pages != item.pages:
                    record(arm, item.kind, case.case_id, "page_mismatch")
                if judgement.content_exact is not True:
                    record(arm, item.kind, case.case_id, "content_mismatch")
                if judgement.coordinates_correct is not True:
                    record(arm, item.kind, case.case_id, "coordinate_mismatch")
                for name, correct in judgement.checks.items():
                    if not correct:
                        record(arm, item.kind, case.case_id, f"check:{name}")
        for item in case.false_positives:
            record(item.arm, item.kind, case.case_id, "false_positive")

    return {
        "definition": (
            "Non-exclusive error counts over fixed gold objects and reviewed false "
            "positives; one object may contribute to multiple categories."
        ),
        "aggregate": {
            arm: dict(sorted(categories.items()))
            for arm, categories in aggregate.items()
        },
        "by_kind": {
            arm: {
                kind: dict(sorted(categories.items()))
                for kind, categories in kinds.items()
            }
            for arm, kinds in by_kind.items()
        },
        "by_case": {
            case_id: {
                arm: dict(sorted(categories.items()))
                for arm, categories in arms.items()
            }
            for case_id, arms in sorted(by_case.items())
        },
    }


def _sum_counts(
    values: list[dict[str, object]], key: str, fields: tuple[str, ...]
) -> dict[str, int]:
    return {
        field: sum(int(value[key][field]) for value in values) for field in fields
    }


def _aggregate_content_similarity(
    values: list[dict[str, object]],
) -> dict[str, object]:
    diagnostics = [value["content_similarity"] for value in values]
    evaluated = sum(int(value["evaluated"]) for value in diagnostics)
    raw_correct = sum(
        int(value["raw_exact"]["correct"]) for value in diagnostics
    )
    normalized_correct = sum(
        int(value["normalized_exact"]["correct"]) for value in diagnostics
    )

    def weighted(name: str) -> float | None:
        total = sum(
            float(value[name]) * int(value["evaluated"])
            for value in diagnostics
            if value[name] is not None
        )
        return _ratio(total, evaluated)

    return {
        "policy_version": "content-diagnostics-v1",
        "evaluated": evaluated,
        "misses_score_zero": True,
        "raw_exact": _accuracy_count(raw_correct, evaluated),
        "normalized_exact": _accuracy_count(normalized_correct, evaluated),
        "mean_token_precision": weighted("mean_token_precision"),
        "mean_token_recall": weighted("mean_token_recall"),
        "mean_token_f1": weighted("mean_token_f1"),
        "mean_character_accuracy": weighted("mean_character_accuracy"),
    }


def _micro_checks(values: list[dict[str, object]]) -> dict[str, object]:
    totals: dict[str, dict[str, int]] = defaultdict(lambda: {"correct": 0, "total": 0})
    for value in values:
        for name, score in value["checks"].items():
            totals[name]["correct"] += int(score["correct"])
            totals[name]["total"] += int(score["total"])
    return {
        name: _accuracy_count(counts["correct"], counts["total"])
        for name, counts in sorted(totals.items())
    }


def _mean(values: list[float | None]) -> float | None:
    available = [value for value in values if value is not None]
    return round(sum(available) / len(available), 6) if available else None
