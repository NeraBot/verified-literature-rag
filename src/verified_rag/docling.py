from __future__ import annotations

import hashlib
import html
import json
import re
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from verified_rag.config import Settings, canonical_json
from verified_rag.isolated_process import IsolationError, IsolationTimeout, run_isolated_python
from verified_rag.parsing import (
    FIGURE_CONTENT_POLICY,
    PageSurface,
    ParsedFigure,
    ParsedFigureLabel,
    ParsedFormula,
    ParsedTable,
    ParsedTableCell,
    SpecialistPageSelection,
    SourceAnchorFailure,
    SourceBox,
    _validate_box_within_surface,
)
from verified_rag.worker import PermanentStepFailure, RetryableStepFailure


RECONCILIATION_POLICY = "table-cell-v2"
FORMULA_RECONCILIATION_POLICY = "formula-symbol-v2"
CONDITIONAL_SELECTION_POLICY = "cell-aware-fusion-v3"


class DoclingUnavailable(RetryableStepFailure):
    code = "docling_unavailable"


class DoclingRejected(PermanentStepFailure):
    code = "docling_rejected"


class _Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_start: int = Field(gt=0)
    page_end: int = Field(gt=0)
    document: dict[str, Any]
    markdown: str


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parser_name: Literal["docling"]
    parser_version: str = Field(min_length=1)
    segments: list[_Segment] = Field(min_length=1)


class _BBox(BaseModel):
    model_config = ConfigDict(extra="ignore")

    left: float = Field(alias="l", allow_inf_nan=False)
    t: float = Field(allow_inf_nan=False)
    r: float = Field(allow_inf_nan=False)
    b: float = Field(allow_inf_nan=False)
    coord_origin: Literal["TOPLEFT", "BOTTOMLEFT"] = "TOPLEFT"


class _Provenance(BaseModel):
    model_config = ConfigDict(extra="ignore")

    page_no: int = Field(gt=0)
    bbox: _BBox


@dataclass(frozen=True)
class DoclingParse:
    parser_name: str
    parser_version: str
    raw_json: bytes
    markdown: str
    tables: list[ParsedTable]
    formulas: list[ParsedFormula]
    figures: list[ParsedFigure]
    routed_pages: list[int]
    resource_usage: dict[str, int | float | str] = field(default_factory=dict)
    routing_filter: dict[str, int | str] = field(default_factory=dict)


@dataclass(frozen=True)
class TableReconciliation:
    specialist_ordinal: int
    structure_ordinal: int | None
    verdict: Literal["exact", "normalized_equivalent", "material_conflict", "insufficient"]
    overlap: float
    details: dict[str, object]


@dataclass(frozen=True)
class FormulaReconciliation:
    specialist_ordinal: int
    structure_ordinal: int | None
    verdict: Literal[
        "exact", "normalized_equivalent", "material_conflict", "insufficient"
    ]
    overlap: float
    details: dict[str, object]


@dataclass(frozen=True)
class ConditionalHybridSelection:
    policy_version: str
    grobid_table_ordinals: list[int]
    specialist_table_ordinals: list[int]
    grobid_formula_ordinals: list[int]
    specialist_formula_ordinals: list[int]
    grobid_figure_ordinals: list[int]
    specialist_figure_ordinals: list[int]
    table_grobid_payload_by_specialist: dict[int, int] = field(
        default_factory=dict
    )
    formula_grobid_payload_by_specialist: dict[int, int] = field(
        default_factory=dict
    )
    figure_grobid_payload_by_specialist: dict[int, int] = field(
        default_factory=dict
    )


def select_conditional_hybrid(
    *,
    structure_tables: list[ParsedTable],
    specialist_tables: list[ParsedTable],
    table_reconciliations: list[TableReconciliation],
    structure_formulas: list[ParsedFormula],
    specialist_formulas: list[ParsedFormula],
    formula_reconciliations: list[FormulaReconciliation],
    structure_figures: list[ParsedFigure],
    specialist_figures: list[ParsedFigure],
) -> ConditionalHybridSelection:
    """Fuse detector membership and payload quality without duplicating objects.

    Docling is the primary detector for structured regions. Spatially or
    semantically aligned GROBID regions can supply a safer payload, but do not
    become a second canonical detection. Unmatched GROBID regions are admitted
    only through conservative, type-specific fallback gates.
    """
    table_decision_by_specialist = {
        item.specialist_ordinal: item for item in table_reconciliations
    }
    accepted_specialist_tables = [
        table.ordinal
        for table in specialist_tables
        if not _caption_claims_other_kind(table.caption, expected="table")
        and table_decision_by_specialist.get(table.ordinal) is not None
        and table_decision_by_specialist[table.ordinal].details.get(
            "recommended_payload"
        )
        != "withhold"
    ]
    specialist_table_pages = {
        box.page
        for table in specialist_tables
        if table.ordinal in accepted_specialist_tables
        for box in table.boxes
    }
    accepted_grobid_tables = [
        table.ordinal
        for table in structure_tables
        if not ({box.page for box in table.boxes} & specialist_table_pages)
        and _is_meaningful_table(table)
    ]
    table_grobid_payload_by_specialist = {
        item.specialist_ordinal: item.structure_ordinal
        for item in table_reconciliations
        if item.structure_ordinal is not None
        and item.details.get("recommended_payload") == "structure"
        and item.specialist_ordinal in accepted_specialist_tables
    }

    formula_grobid_payload_by_specialist = {
        item.specialist_ordinal: item.structure_ordinal
        for item in formula_reconciliations
        if item.structure_ordinal is not None
        and item.verdict == "material_conflict"
    }

    (
        accepted_specialist_figures,
        accepted_grobid_figures,
        figure_grobid_payload_by_specialist,
    ) = _select_figures(structure_figures, specialist_figures)

    return ConditionalHybridSelection(
        policy_version=CONDITIONAL_SELECTION_POLICY,
        grobid_table_ordinals=accepted_grobid_tables,
        specialist_table_ordinals=accepted_specialist_tables,
        grobid_formula_ordinals=[],
        specialist_formula_ordinals=[
            formula.ordinal for formula in specialist_formulas
        ],
        grobid_figure_ordinals=accepted_grobid_figures,
        specialist_figure_ordinals=accepted_specialist_figures,
        table_grobid_payload_by_specialist=table_grobid_payload_by_specialist,
        formula_grobid_payload_by_specialist=(
            formula_grobid_payload_by_specialist
        ),
        figure_grobid_payload_by_specialist=(
            figure_grobid_payload_by_specialist
        ),
    )


def _caption_claims_other_kind(
    caption: str | None, *, expected: Literal["table", "figure"]
) -> bool:
    value = " ".join((caption or "").split())
    if expected == "table":
        return bool(re.match(r"^(?:figure|fig\.)\s*\d+", value, re.IGNORECASE))
    return bool(re.match(r"^table\s*\d+", value, re.IGNORECASE))


def _is_meaningful_table(table: ParsedTable) -> bool:
    return (
        not _caption_claims_other_kind(table.caption, expected="table")
        and bool(table.cells)
        and bool((table.caption or table.linearized_text or "").strip())
    )


def _select_figures(
    structure_figures: list[ParsedFigure],
    specialist_figures: list[ParsedFigure],
) -> tuple[list[int], list[int], dict[int, int]]:
    available_structure = {figure.ordinal for figure in structure_figures}
    aligned: dict[int, int] = {}
    accepted_specialist: list[int] = []

    ordered_specialist = sorted(
        specialist_figures,
        key=lambda value: (not bool((value.caption or "").strip()), value.ordinal),
    )
    structure_by_ordinal = {
        figure.ordinal: figure for figure in structure_figures
    }
    for specialist in ordered_specialist:
        if _caption_claims_other_kind(specialist.caption, expected="figure"):
            continue
        match = _best_figure_match(
            specialist,
            [structure_by_ordinal[value] for value in available_structure],
        )
        has_caption = bool((specialist.caption or "").strip())
        if has_caption:
            accepted_specialist.append(specialist.ordinal)
        elif match is not None and _has_numbered_figure_caption(match):
            accepted_specialist.append(specialist.ordinal)
        else:
            continue
        if match is not None:
            aligned[specialist.ordinal] = match.ordinal
            available_structure.remove(match.ordinal)

    accepted_grobid = [
        ordinal
        for ordinal in sorted(available_structure)
        if _has_numbered_figure_caption(structure_by_ordinal[ordinal])
    ]
    return sorted(accepted_specialist), accepted_grobid, aligned


def _best_figure_match(
    specialist: ParsedFigure, candidates: list[ParsedFigure]
) -> ParsedFigure | None:
    ranked: list[tuple[float, ParsedFigure]] = []
    specialist_pages = {box.page for box in specialist.boxes}
    specialist_caption = (specialist.caption or "").strip()
    if not specialist_caption:
        numbered_same_page = [
            candidate
            for candidate in candidates
            if _has_numbered_figure_caption(candidate)
            and bool(
                specialist_pages & {box.page for box in candidate.boxes}
            )
        ]
        if numbered_same_page:
            candidates = numbered_same_page
    for candidate in candidates:
        candidate_pages = {box.page for box in candidate.boxes}
        same_page = bool(specialist_pages & candidate_pages)
        caption_similarity = _caption_similarity(
            specialist_caption, candidate.caption or ""
        )
        spatial_overlap = _region_containment(specialist, candidate)
        specialist_number = _caption_object_number(specialist_caption)
        candidate_number = _caption_object_number(candidate.caption or "")
        same_number = (
            specialist_number is not None
            and specialist_number == candidate_number
        )
        if not (
            spatial_overlap >= 0.10
            or caption_similarity >= 0.55
            or (same_page and same_number)
            or (
                same_page
                and not specialist_caption
                and _has_numbered_figure_caption(candidate)
            )
        ):
            continue
        score = (
            3.0 * caption_similarity
            + 1.5 * spatial_overlap
            + (1.0 if same_number else 0.0)
            + (0.25 if same_page else 0.0)
            + (0.25 if _has_numbered_figure_caption(candidate) else 0.0)
        )
        ranked.append((score, candidate))
    if not ranked:
        return None
    return max(ranked, key=lambda value: (value[0], -value[1].ordinal))[1]


def _has_numbered_figure_caption(figure: ParsedFigure) -> bool:
    return bool(
        re.match(
            r"^(?:figure|fig\.)\s*\d+",
            " ".join((figure.caption or "").split()),
            re.IGNORECASE,
        )
    )


def _caption_object_number(value: str) -> str | None:
    match = re.match(
        r"^(?:figure|fig\.|table)\s*(\d+)",
        " ".join(value.split()),
        re.IGNORECASE,
    )
    return match.group(1) if match else None


def _caption_similarity(left: str, right: str) -> float:
    def normalized(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()

    first, second = normalized(left), normalized(right)
    if not first or not second:
        return 0.0
    return SequenceMatcher(None, first, second).ratio()


def _region_containment(left: Any, right: Any) -> float:
    best = 0.0
    for a in left.boxes:
        for b in right.boxes:
            if a.page != b.page:
                continue
            x1, y1 = max(a.x, b.x), max(a.y, b.y)
            x2 = min(a.x + a.width, b.x + b.width)
            y2 = min(a.y + a.height, b.y + b.height)
            intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
            smaller = min(a.width * a.height, b.width * b.height)
            best = max(best, intersection / smaller if smaller else 0.0)
    return best


def parse_docling_envelope(payload: bytes, pages: list[PageSurface]) -> DoclingParse:
    try:
        raw = json.loads(payload)
        envelope = _Envelope.model_validate(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError) as exc:
        raise DoclingRejected(f"Docling returned invalid structured output: {exc}") from exc

    surfaces = {page.page: page for page in pages}
    tables: list[ParsedTable] = []
    formulas: list[ParsedFormula] = []
    figures: list[ParsedFigure] = []
    routed_pages: set[int] = set()
    markdown_parts: list[str] = []
    for segment in envelope.segments:
        if segment.page_end < segment.page_start:
            raise DoclingRejected("Docling segment page range is reversed")
        routed_pages.update(range(segment.page_start, segment.page_end + 1))
        references = _text_references(segment.document)
        document_items = _document_items_by_ref(segment.document)
        table_captions = _table_caption_candidates(segment.document, surfaces)
        for item in _required_list(segment.document, "tables"):
            table = _adapt_table(
                item,
                len(tables),
                surfaces,
                references,
                table_captions,
            )
            _validate_segment_boxes(table.boxes, segment)
            tables.append(table)
        for item in _required_list(segment.document, "texts"):
            if not isinstance(item, dict) or item.get("label") != "formula":
                continue
            formula = _adapt_formula(item, len(formulas), surfaces)
            _validate_segment_boxes(formula.boxes, segment)
            formulas.append(formula)
        for item in _required_list(segment.document, "pictures"):
            figure = _adapt_picture(
                item,
                len(figures),
                surfaces,
                references,
                document_items,
            )
            _validate_segment_boxes(figure.boxes, segment)
            figures.append(figure)
        markdown_parts.append(
            f"<!-- Docling source pages {segment.page_start}-{segment.page_end} -->\n"
            f"{segment.markdown}"
        )
    return DoclingParse(
        parser_name=envelope.parser_name,
        parser_version=envelope.parser_version,
        raw_json=payload,
        markdown="\n\n".join(markdown_parts),
        tables=tables,
        formulas=formulas,
        figures=figures,
        routed_pages=sorted(routed_pages),
    )


def apply_specialist_region_routing(
    parsed: DoclingParse, routing: SpecialistPageSelection
) -> DoclingParse:
    """Admit only Docling object kinds nominated by the immutable router."""
    if not routing.allowed_kinds:
        return parsed
    allowed = {
        page: set(kinds) for page, kinds in routing.allowed_kinds.items()
    }

    def admitted(value: Any, kind: str) -> bool:
        return any(kind in allowed.get(box.page, set()) for box in value.boxes)

    tables = [value for value in parsed.tables if admitted(value, "table")]
    formulas = [value for value in parsed.formulas if admitted(value, "formula")]
    figures = [
        value for value in parsed.figures if admitted(value, value.kind)
    ]
    return replace(
        parsed,
        tables=tables,
        formulas=formulas,
        figures=figures,
        routing_filter={
            "policy_version": routing.policy_version,
            "raw_tables": len(parsed.tables),
            "admitted_tables": len(tables),
            "raw_formulas": len(parsed.formulas),
            "admitted_formulas": len(formulas),
            "raw_figures_and_charts": len(parsed.figures),
            "admitted_figures_and_charts": len(figures),
        },
    )


def _validate_segment_boxes(boxes: list[SourceBox], segment: _Segment) -> None:
    if any(box.page < segment.page_start or box.page > segment.page_end for box in boxes):
        raise DoclingRejected("Docling output escaped its routed source-page range")


def _required_list(document: dict[str, Any], key: str) -> list[Any]:
    value = document.get(key, [])
    if not isinstance(value, list):
        raise DoclingRejected(f"Docling document field {key!r} must be a list")
    return value


def _text_references(document: dict[str, Any]) -> dict[str, str]:
    values: dict[str, str] = {}
    for collection in ("texts", "groups", "pictures", "tables"):
        for item in _required_list(document, collection):
            if not isinstance(item, dict):
                raise DoclingRejected(f"Docling {collection} contains a non-object item")
            ref = item.get("self_ref")
            text = item.get("text")
            if isinstance(ref, str) and isinstance(text, str):
                values[ref] = text.strip()
    return values


def _document_items_by_ref(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    values: dict[str, dict[str, Any]] = {}
    for collection in ("texts", "groups", "pictures", "tables"):
        for item in _required_list(document, collection):
            if not isinstance(item, dict):
                raise DoclingRejected(f"Docling {collection} contains a non-object item")
            ref = item.get("self_ref")
            if isinstance(ref, str):
                values[ref] = item
    return values


def _table_caption_candidates(
    document: dict[str, Any],
    surfaces: dict[int, PageSurface],
) -> list[tuple[str, list[SourceBox]]]:
    candidates: list[tuple[str, list[SourceBox]]] = []
    for index, item in enumerate(_required_list(document, "texts")):
        if not isinstance(item, dict):
            raise DoclingRejected("Docling texts contains a non-object item")
        text = item.get("text")
        if (
            item.get("label") != "caption"
            or not isinstance(text, str)
            or not re.match(r"^\s*table\s+\d+", text, re.IGNORECASE)
        ):
            continue
        try:
            boxes = _boxes(
                item.get("prov"),
                surfaces,
                label=f"table caption candidate {index}",
            )
        except DoclingRejected:
            continue
        candidates.append((text.strip(), boxes))
    return candidates


def _adapt_table(
    item: Any,
    ordinal: int,
    surfaces: dict[int, PageSurface],
    references: dict[str, str],
    caption_candidates: list[tuple[str, list[SourceBox]]],
) -> ParsedTable:
    if not isinstance(item, dict):
        raise DoclingRejected("Docling table must be an object")
    boxes = _boxes(item.get("prov"), surfaces, label=f"table {ordinal}")
    data = item.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("table_cells", []), list):
        raise DoclingRejected(f"Docling table {ordinal} has invalid cell data")
    cells: list[ParsedTableCell] = []
    table_page = boxes[0].page
    for raw_cell in data.get("table_cells", []):
        if not isinstance(raw_cell, dict):
            raise DoclingRejected(f"Docling table {ordinal} contains an invalid cell")
        text = raw_cell.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        try:
            row = int(raw_cell["start_row_offset_idx"])
            column = int(raw_cell["start_col_offset_idx"])
            end_row = int(raw_cell.get("end_row_offset_idx", row + 1))
            end_column = int(raw_cell.get("end_col_offset_idx", column + 1))
        except (KeyError, TypeError, ValueError) as exc:
            raise DoclingRejected(f"Docling table {ordinal} has invalid cell indices") from exc
        role = None
        if raw_cell.get("column_header"):
            role = "column_header"
        elif raw_cell.get("row_header"):
            role = "row_header"
        cell_boxes: list[SourceBox] = []
        if raw_cell.get("bbox") is not None:
            cell_boxes = [
                _box(raw_cell["bbox"], table_page, surfaces, label=f"table {ordinal} cell")
            ]
        cells.append(
            ParsedTableCell(
                row=row,
                column=column,
                text=text.strip(),
                role=role,
                row_span=max(1, end_row - row),
                column_span=max(1, end_column - column),
                coords=cell_boxes,
            )
        )
    attached_caption = _referenced_text(item.get("captions"), references)
    caption = _repair_table_caption(
        attached_caption,
        boxes,
        caption_candidates,
    )
    cells = _repair_collapsed_numeric_columns(cells)
    linearized = _linearize(cells)
    return ParsedTable(
        ordinal=ordinal,
        caption=caption or None,
        linearized_text=linearized or None,
        cells=cells,
        boxes=boxes,
    )


def _repair_table_caption(
    attached: str,
    table_boxes: list[SourceBox],
    candidates: list[tuple[str, list[SourceBox]]],
) -> str:
    if re.match(r"^\s*table\s+\d+", attached, re.IGNORECASE):
        return attached.strip()
    ranked: list[tuple[float, str]] = []
    for text, boxes in candidates:
        for table_box in table_boxes:
            for caption_box in boxes:
                if table_box.page != caption_box.page:
                    continue
                horizontal_overlap = max(
                    0.0,
                    min(
                        table_box.x + table_box.width,
                        caption_box.x + caption_box.width,
                    )
                    - max(table_box.x, caption_box.x),
                )
                overlap_ratio = horizontal_overlap / min(
                    table_box.width, caption_box.width
                )
                vertical_gap = min(
                    abs(caption_box.y - (table_box.y + table_box.height)),
                    abs(table_box.y - (caption_box.y + caption_box.height)),
                )
                if overlap_ratio < 0.20 or vertical_gap > 120:
                    continue
                ranked.append(
                    (
                        vertical_gap + (1.0 - overlap_ratio) * 20.0,
                        text,
                    )
                )
    if not ranked:
        return attached.strip()
    return min(ranked, key=lambda value: (value[0], value[1]))[1]


def _adapt_formula(
    item: dict[str, Any],
    ordinal: int,
    surfaces: dict[int, PageSurface],
) -> ParsedFormula:
    text = item.get("text")
    if not isinstance(text, str) or not text.strip():
        raise DoclingRejected(f"Docling formula {ordinal} has no symbolic text")
    return ParsedFormula(
        ordinal=ordinal,
        latex=text.strip(),
        boxes=_boxes(item.get("prov"), surfaces, label=f"formula {ordinal}"),
    )


def _adapt_picture(
    item: Any,
    ordinal: int,
    surfaces: dict[int, PageSurface],
    references: dict[str, str],
    document_items: dict[str, dict[str, Any]],
) -> ParsedFigure:
    if not isinstance(item, dict):
        raise DoclingRejected("Docling picture must be an object")
    caption = _referenced_text(item.get("captions"), references)
    label = str(item.get("label") or "")
    kind = (
        "chart"
        if re.search(r"\b(chart|graph|plot)\b", f"{label} {caption}", re.IGNORECASE)
        else "figure"
    )
    labels = _picture_labels(item, surfaces, document_items)
    return ParsedFigure(
        ordinal=ordinal,
        kind=kind,
        caption=caption or None,
        boxes=_boxes(item.get("prov"), surfaces, label=f"picture {ordinal}"),
        labels=labels,
        content_text="\n".join(label.text for label in labels) or None,
        content_policy=FIGURE_CONTENT_POLICY,
    )


def _picture_labels(
    picture: dict[str, Any],
    surfaces: dict[int, PageSurface],
    document_items: dict[str, dict[str, Any]],
) -> list[ParsedFigureLabel]:
    picture_ref = picture.get("self_ref")
    caption_refs = {
        value.get("$ref")
        for value in picture.get("captions", [])
        if isinstance(value, dict) and isinstance(value.get("$ref"), str)
    }
    refs: list[str] = []
    seen: set[str] = set()

    def add_ref(ref: str) -> None:
        if ref in seen or ref in caption_refs:
            return
        seen.add(ref)
        target = document_items.get(ref)
        if target is None:
            return
        text = target.get("text")
        if isinstance(text, str) and text.strip():
            refs.append(ref)
        for child in target.get("children", []):
            if isinstance(child, dict) and isinstance(child.get("$ref"), str):
                add_ref(child["$ref"])

    for child in picture.get("children", []):
        if isinstance(child, dict) and isinstance(child.get("$ref"), str):
            add_ref(child["$ref"])
    if isinstance(picture_ref, str):
        for ref, candidate in document_items.items():
            parent = candidate.get("parent")
            if (
                isinstance(parent, dict)
                and parent.get("$ref") == picture_ref
            ):
                add_ref(ref)

    labels: list[ParsedFigureLabel] = []
    label_keys: set[tuple[str, str | None]] = set()
    for ref in refs:
        target = document_items[ref]
        text = str(target["text"]).strip()
        role = str(target.get("label") or "text")
        key = (text, role)
        if key in label_keys:
            continue
        label_keys.add(key)
        boxes: list[SourceBox] = []
        if target.get("prov"):
            try:
                boxes = _boxes(
                    target["prov"],
                    surfaces,
                    label=f"picture label {ref}",
                )
            except DoclingRejected:
                boxes = []
        labels.append(ParsedFigureLabel(text=text, role=role, boxes=boxes))
    return labels


def _boxes(
    raw: Any, surfaces: dict[int, PageSurface], *, label: str
) -> list[SourceBox]:
    if not isinstance(raw, list) or not raw:
        raise DoclingRejected(f"Docling {label} has no PDF provenance")
    boxes: list[SourceBox] = []
    for value in raw:
        try:
            provenance = _Provenance.model_validate(value)
        except ValidationError as exc:
            raise DoclingRejected(f"Docling {label} has invalid provenance") from exc
        boxes.append(_canonical_box(provenance, surfaces, label=label))
    return boxes


def _box(
    raw: Any, page: int, surfaces: dict[int, PageSurface], *, label: str
) -> SourceBox:
    try:
        bbox = _BBox.model_validate(raw)
    except ValidationError as exc:
        raise DoclingRejected(f"Docling {label} has invalid coordinates") from exc
    return _canonical_box(_Provenance(page_no=page, bbox=bbox), surfaces, label=label)


def _canonical_box(
    provenance: _Provenance,
    surfaces: dict[int, PageSurface],
    *,
    label: str,
) -> SourceBox:
    surface = surfaces.get(provenance.page_no)
    if surface is None:
        raise DoclingRejected(f"Docling {label} points to unknown page {provenance.page_no}")
    bbox = provenance.bbox
    left, right = sorted((bbox.left, bbox.r))
    low, high = sorted((bbox.t, bbox.b))
    y = low if bbox.coord_origin == "TOPLEFT" else surface.height - high
    try:
        box = SourceBox(
            page=provenance.page_no,
            x=left,
            y=y,
            width=right - left,
            height=high - low,
        )
        _validate_box_within_surface(box, surface, tolerance=0.5)
    except (ValidationError, SourceAnchorFailure) as exc:
        raise DoclingRejected(f"Docling {label} coordinates exceed the PDF page") from exc
    return box


def _referenced_text(raw: Any, references: dict[str, str]) -> str:
    if not isinstance(raw, list):
        return ""
    values: list[str] = []
    for item in raw:
        ref = item if isinstance(item, str) else item.get("$ref") if isinstance(item, dict) else None
        if isinstance(ref, str) and references.get(ref):
            values.append(references[ref])
    return " ".join(values).strip()


def _linearize(cells: list[ParsedTableCell]) -> str:
    rows: dict[int, list[ParsedTableCell]] = {}
    for cell in cells:
        rows.setdefault(cell.row, []).append(cell)
    return "\n".join(
        " | ".join(cell.text for cell in sorted(row, key=lambda value: value.column))
        for _, row in sorted(rows.items())
    )


_TABLE_NUMBER_TOKEN = re.compile(
    r"^(?:[-â€“â€”âˆ’]|[<>~â‰ˆ]?[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
    r"(?:[eE][+-]?\d+)?(?:%|[kKmMbB])?(?:[Â±+/-]\d+(?:\.\d+)?)?)$"
)


def _repair_collapsed_numeric_columns(
    cells: list[ParsedTableCell],
) -> list[ParsedTableCell]:
    """Expand a dense numeric tail that Docling collapsed into one grid cell.

    Wide result tables sometimes arrive with every metric label in one header
    cell and every corresponding number in one body cell. The repair is
    deliberately narrow: at least two body rows must contain an all-numeric
    token sequence matching the header width. A single trailing number may be
    recovered from the preceding cell when Docling crossed that one boundary.
    """
    repaired = list(cells)
    for header in sorted(
        (
            cell
            for cell in repaired
            if cell.role == "column_header"
            and len(cell.text.split()) >= 4
            and cell.column_span == 1
        ),
        key=lambda value: (value.row, value.column),
    ):
        header_tokens = header.text.split()
        expected = len(header_tokens)
        body = [
            cell
            for cell in repaired
            if cell.column == header.column and cell.row > header.row
        ]
        if len(body) < 2:
            continue

        rows: dict[int, tuple[ParsedTableCell, list[str], ParsedTableCell | None]] = {}
        eligible = True
        for cell in body:
            tokens = cell.text.split()
            borrowed_from: ParsedTableCell | None = None
            if len(tokens) == expected - 1:
                previous = next(
                    (
                        candidate
                        for candidate in repaired
                        if candidate.row == cell.row
                        and candidate.column == header.column - 1
                    ),
                    None,
                )
                if previous is not None:
                    previous_tokens = previous.text.split()
                    if (
                        len(previous_tokens) > 1
                        and _is_table_number(previous_tokens[-1])
                    ):
                        tokens.insert(0, previous_tokens[-1])
                        borrowed_from = previous
            if len(tokens) != expected or not all(
                _is_table_number(token) for token in tokens
            ):
                eligible = False
                break
            rows[cell.row] = (cell, tokens, borrowed_from)
        if not eligible or len(rows) < 2:
            continue

        delta = expected - 1
        expanded: list[ParsedTableCell] = []
        borrowed = {
            (value[2].row, value[2].column)
            for value in rows.values()
            if value[2] is not None
        }
        for cell in repaired:
            if cell is header:
                expanded.extend(
                    _expanded_cells(cell, header_tokens, role="column_header")
                )
                continue
            row = rows.get(cell.row)
            if row is not None and cell is row[0]:
                expanded.extend(_expanded_cells(cell, row[1], role=cell.role))
                continue
            if (cell.row, cell.column) in borrowed:
                parts = cell.text.split()
                expanded.append(
                    cell.model_copy(
                        update={"text": " ".join(parts[:-1])}
                    )
                )
                continue
            if cell.column > header.column:
                expanded.append(
                    cell.model_copy(
                        update={"column": cell.column + delta}
                    )
                )
            else:
                expanded.append(cell)
        repaired = expanded
        break
    return repaired


def _is_table_number(value: str) -> bool:
    token = value.strip("()[]{}*,;:")
    return bool(_TABLE_NUMBER_TOKEN.fullmatch(token))


def _expanded_cells(
    source: ParsedTableCell,
    values: list[str],
    *,
    role: str | None,
) -> list[ParsedTableCell]:
    result: list[ParsedTableCell] = []
    for offset, value in enumerate(values):
        coords = [
            box.model_copy(
                update={
                    "x": box.x + box.width * offset / len(values),
                    "width": box.width / len(values),
                }
            )
            for box in source.coords
        ]
        result.append(
            ParsedTableCell(
                row=source.row,
                column=source.column + offset,
                text=value,
                role=role,
                coords=coords,
            )
        )
    return result


def table_structure(table: ParsedTable, *, normalized: bool = False) -> str:
    def clean(value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_table_text(value) if normalized else value

    return canonical_json(
        {
            "caption": clean(table.caption),
            "cells": [
                {
                    "row": cell.row,
                    "column": cell.column,
                    "row_span": cell.row_span,
                    "column_span": cell.column_span,
                    "role": cell.role,
                    "text": clean(cell.text),
                }
                for cell in sorted(table.cells, key=lambda value: (value.row, value.column))
            ],
        }
    )


def validate_table(table: ParsedTable) -> dict[str, object]:
    """Return deterministic grid, caption, and source-coordinate diagnostics."""
    occupied: set[tuple[int, int]] = set()
    collisions = 0
    max_row = 0
    max_column = 0
    for cell in table.cells:
        max_row = max(max_row, cell.row + cell.row_span)
        max_column = max(max_column, cell.column + cell.column_span)
        for row in range(cell.row, cell.row + cell.row_span):
            for column in range(cell.column, cell.column + cell.column_span):
                origin = (row, column)
                if origin in occupied:
                    collisions += 1
                occupied.add(origin)
    slots = max_row * max_column
    coverage = len(occupied) / slots if slots else 0.0
    caption = _normalize_table_text(table.caption or "")
    if re.match(r"^(?:figure|fig)\s*\d+", caption):
        caption_kind = "other"
    elif re.match(r"^table\s*\d+", caption):
        caption_kind = "table"
    elif caption:
        caption_kind = "unlabelled"
    else:
        caption_kind = "missing"
    coordinate_cells = sum(bool(cell.coords) for cell in table.cells)
    header_cells = sum(
        cell.role in {"column_header", "row_header"} for cell in table.cells
    )
    valid = bool(table.cells) and collisions == 0 and caption_kind != "other"
    quality_score = (
        (0.35 if bool(table.cells) else 0.0)
        + (0.15 if collisions == 0 and table.cells else 0.0)
        + 0.15 * min(1.0, coverage)
        + (0.10 if max_row >= 2 and max_column >= 2 else 0.0)
        + (0.10 if header_cells else 0.0)
        + (0.10 if caption_kind == "table" else 0.0)
        + (0.05 if coordinate_cells else 0.0)
    )
    if caption_kind == "other":
        quality_score -= 0.50
    if len(table.cells) <= 1:
        quality_score -= 0.25
    return {
        "valid": valid,
        "shape": {"rows": max_row, "columns": max_column},
        "cell_count": len(table.cells),
        "occupied_slots": len(occupied),
        "grid_slots": slots,
        "grid_coverage": round(coverage, 6),
        "collisions": collisions,
        "header_cell_count": header_cells,
        "coordinate_cell_count": coordinate_cells,
        "caption_kind": caption_kind,
        "numeric_token_count": len(_table_numeric_tokens(table)),
        "quality_score": round(max(0.0, quality_score), 6),
    }


def reconcile_tables(
    structure_tables: list[ParsedTable], specialist_tables: list[ParsedTable]
) -> list[TableReconciliation]:
    available = set(range(len(structure_tables)))
    results: list[TableReconciliation] = []
    for specialist in specialist_tables:
        candidates = [
            (index, _table_overlap(structure_tables[index], specialist))
            for index in available
        ]
        candidates = [value for value in candidates if value[1] >= 0.10]
        if not candidates:
            specialist_validation = validate_table(specialist)
            results.append(
                TableReconciliation(
                    specialist.ordinal,
                    None,
                    "insufficient",
                    0.0,
                    {
                        "reason": "no_overlapping_structure_table",
                        "policy_version": RECONCILIATION_POLICY,
                        "specialist_validation": specialist_validation,
                        "recommended_payload": (
                            "specialist"
                            if specialist_validation["valid"]
                            else "withhold"
                        ),
                    },
                )
            )
            continue
        structure_index, overlap = max(candidates, key=lambda value: value[1])
        available.remove(structure_index)
        structure = structure_tables[structure_index]
        if table_structure(structure) == table_structure(specialist):
            verdict = "exact"
        elif table_structure(structure, normalized=True) == table_structure(specialist, normalized=True):
            verdict = "normalized_equivalent"
        else:
            verdict = "material_conflict"
        structure_validation = validate_table(structure)
        specialist_validation = validate_table(specialist)
        cell_comparison = _compare_table_cells(structure, specialist)
        numeric_comparison = _multiset_metrics(
            _table_numeric_tokens(structure),
            _table_numeric_tokens(specialist),
        )
        absolute_numeric_comparison = _multiset_metrics(
            _table_numeric_tokens(structure, absolute=True),
            _table_numeric_tokens(specialist, absolute=True),
        )
        text_comparison = _multiset_metrics(
            _table_text_tokens(structure),
            _table_text_tokens(specialist),
        )
        results.append(
            TableReconciliation(
                specialist.ordinal,
                structure.ordinal,
                verdict,
                overlap,
                {
                    "policy_version": RECONCILIATION_POLICY,
                    "structure_sha256": hashlib.sha256(table_structure(structure).encode()).hexdigest(),
                    "specialist_sha256": hashlib.sha256(table_structure(specialist).encode()).hexdigest(),
                    "structure_validation": structure_validation,
                    "specialist_validation": specialist_validation,
                    "cell_comparison": cell_comparison,
                    "numeric_comparison": numeric_comparison,
                    "absolute_numeric_comparison": (
                        absolute_numeric_comparison
                    ),
                    "text_comparison": text_comparison,
                    "recommended_payload": _recommend_table_payload(
                        verdict=verdict,
                        structure_validation=structure_validation,
                        specialist_validation=specialist_validation,
                        numeric_comparison=numeric_comparison,
                        absolute_numeric_comparison=(
                            absolute_numeric_comparison
                        ),
                    ),
                },
            )
        )
    return results


def _normalize_table_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", html.unescape(value))
    for original, replacement in (
        ("âˆ’", "-"),
        ("â€“", "-"),
        ("â€”", "-"),
        ("â€˜", "'"),
        ("â€™", "'"),
        ("â€œ", '"'),
        ("â€", '"'),
    ):
        normalized = normalized.replace(original, replacement)
    return " ".join(normalized.casefold().split())


_TABLE_TEXT_TOKEN = re.compile(
    r"[a-z]+(?:[-'][a-z]+)*|[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:%|[kmb])?",
    re.IGNORECASE,
)
_TABLE_NUMERIC_TOKEN = re.compile(
    r"(?<![a-z0-9])[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:%|[kmb])?(?![a-z0-9])",
    re.IGNORECASE,
)


def _table_text_tokens(table: ParsedTable) -> list[str]:
    return [
        token.casefold()
        for cell in sorted(
            table.cells, key=lambda value: (value.row, value.column)
        )
        for token in _TABLE_TEXT_TOKEN.findall(
            _normalize_table_text(cell.text)
        )
    ]


def _table_numeric_tokens(
    table: ParsedTable,
    *,
    absolute: bool = False,
) -> list[str]:
    values = [
        token.casefold()
        for cell in sorted(
            table.cells, key=lambda value: (value.row, value.column)
        )
        for token in _TABLE_NUMERIC_TOKEN.findall(
            _normalize_table_text(cell.text)
        )
    ]
    return [value.lstrip("+-") for value in values] if absolute else values


def _compare_table_cells(
    structure: ParsedTable,
    specialist: ParsedTable,
) -> dict[str, int]:
    left = {(cell.row, cell.column): cell for cell in structure.cells}
    right = {(cell.row, cell.column): cell for cell in specialist.cells}
    shared = sorted(set(left) & set(right))
    exact = sum(left[key].text == right[key].text for key in shared)
    normalized = sum(
        left[key].text != right[key].text
        and _normalize_table_text(left[key].text)
        == _normalize_table_text(right[key].text)
        for key in shared
    )
    return {
        "aligned_origins": len(shared),
        "exact_cells": exact,
        "normalized_equivalent_cells": normalized,
        "conflicting_cells": len(shared) - exact - normalized,
        "structure_only_cells": len(set(left) - set(right)),
        "specialist_only_cells": len(set(right) - set(left)),
    }


def _recommend_table_payload(
    *,
    verdict: str,
    structure_validation: dict[str, object],
    specialist_validation: dict[str, object],
    numeric_comparison: dict[str, float],
    absolute_numeric_comparison: dict[str, float],
) -> str:
    if not bool(specialist_validation["valid"]):
        return "structure"
    if not bool(structure_validation["valid"]):
        return "specialist"
    if verdict in {"exact", "normalized_equivalent"}:
        return "specialist"

    structure_numbers = int(structure_validation["numeric_token_count"])
    specialist_numbers = int(specialist_validation["numeric_token_count"])
    specialist_preserves_structure = (
        structure_numbers == 0
        or float(numeric_comparison["recall"]) >= 0.999
    )
    specialist_quality = float(specialist_validation["quality_score"])
    structure_quality = float(structure_validation["quality_score"])
    if (
        specialist_preserves_structure
        and specialist_numbers >= structure_numbers
        and specialist_quality > structure_quality
    ):
        return "specialist"
    structure_columns = int(structure_validation["shape"]["columns"])
    specialist_columns = int(specialist_validation["shape"]["columns"])
    if (
        specialist_columns > structure_columns
        and specialist_numbers >= structure_numbers
        and float(absolute_numeric_comparison["recall"]) >= 0.999
        and specialist_quality > structure_quality
    ):
        return "specialist"
    return "structure"


def _table_overlap(left: ParsedTable, right: ParsedTable) -> float:
    return _region_containment(left, right)


_UNICODE_SYMBOLS = str.maketrans(
    {
        "−": "-",
        "–": "-",
        "—": "-",
        "×": "*",
        "·": "*",
        "⋅": "*",
        "÷": "/",
        "≤": "<=",
        "≥": ">=",
        "≠": "!=",
        "→": "->",
        "∞": "infinity",
        "∑": "sum",
        "√": "sqrt",
        "α": "alpha",
        "β": "beta",
        "γ": "gamma",
        "δ": "delta",
        "ε": "epsilon",
        "θ": "theta",
        "λ": "lambda",
        "μ": "mu",
        "π": "pi",
        "σ": "sigma",
        "τ": "tau",
        "φ": "phi",
        "ψ": "psi",
        "ω": "omega",
        "Γ": "gamma",
        "Δ": "delta",
        "Θ": "theta",
        "Λ": "lambda",
        "Π": "pi",
        "Σ": "sigma",
        "Φ": "phi",
        "Ψ": "psi",
        "Ω": "omega",
    }
)
_LATEX_SYMBOLS = {
    "cdot": "*",
    "times": "*",
    "div": "/",
    "le": "<=",
    "leq": "<=",
    "ge": ">=",
    "geq": ">=",
    "ne": "!=",
    "neq": "!=",
    "to": "->",
    "rightarrow": "->",
    "infty": "infinity",
    "sum": "sum",
    "sqrt": "sqrt",
    "alpha": "alpha",
    "beta": "beta",
    "gamma": "gamma",
    "delta": "delta",
    "epsilon": "epsilon",
    "varepsilon": "epsilon",
    "theta": "theta",
    "lambda": "lambda",
    "mu": "mu",
    "pi": "pi",
    "sigma": "sigma",
    "tau": "tau",
    "phi": "phi",
    "varphi": "phi",
    "psi": "psi",
    "omega": "omega",
}
_LATEX_FORMATTING = {
    "begin",
    "big",
    "bigg",
    "biggl",
    "biggr",
    "bigr",
    "displaystyle",
    "end",
    "left",
    "mathbb",
    "mathbf",
    "mathcal",
    "mathrm",
    "operatorname",
    "quad",
    "qquad",
    "right",
    "text",
}
_FORMULA_TOKEN = re.compile(
    r"<=|>=|!=|:=|->|[A-Za-z]+(?:'[A-Za-z]+)?|"
    r"\d+(?:\.\d+)?(?:e[+-]?\d+)?|[=+\-*/^_<>|!()\[\],:]",
    re.IGNORECASE,
)
_OPERATORS = {"=", "+", "-", "*", "/", "^", "_", "<", ">", "<=", ">=", "!=", ":=", "->", "|", "!"}


def formula_tokens(formula: ParsedFormula) -> list[str]:
    """Return order- and script-aware mathematical tokens for a formula."""
    value = (
        _mathml_formula_text(formula.mathml)
        if formula.mathml
        else formula.latex or ""
    )
    value = unicodedata.normalize("NFKC", value)
    value = html.unescape(value)
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\\(?:begin|end)\s*\{[^{}]+\}", " ", value)
    value = re.sub(r"([_^])\s*\{([^{}]+)\}", r"\1 ( \2 )", value)
    value = re.sub(r"([_^])\s*([A-Za-z0-9]+)", r"\1 ( \2 )", value)
    value = value.translate(_UNICODE_SYMBOLS)

    def command(match: re.Match[str]) -> str:
        name = match.group(1).casefold()
        if name in _LATEX_FORMATTING:
            return " "
        return f" {_LATEX_SYMBOLS.get(name, name)} "

    value = re.sub(r"\\([A-Za-z]+)", command, value)
    value = value.replace("{", " ").replace("}", " ")
    return [token.casefold() for token in _FORMULA_TOKEN.findall(value)]


def _mathml_formula_text(value: str) -> str:
    try:
        root = ET.fromstring(value)
    except ET.ParseError:
        return value

    def local(node: ET.Element) -> str:
        return node.tag.rsplit("}", 1)[-1].casefold()

    def render(node: ET.Element) -> str:
        name = local(node)
        children = list(node)
        if name in {"mi", "mn", "mo", "mtext", "ms"}:
            return " ".join("".join(node.itertext()).split())
        if name == "msub" and len(children) >= 2:
            return f"{render(children[0])} _ ( {render(children[1])} )"
        if name == "msup" and len(children) >= 2:
            return f"{render(children[0])} ^ ( {render(children[1])} )"
        if name == "msubsup" and len(children) >= 3:
            return (
                f"{render(children[0])} _ ( {render(children[1])} ) "
                f"^ ( {render(children[2])} )"
            )
        if name == "mfrac" and len(children) >= 2:
            return f"( {render(children[0])} ) / ( {render(children[1])} )"
        if name == "msqrt":
            return f"sqrt ( {' '.join(render(child) for child in children)} )"
        if name == "mroot" and len(children) >= 2:
            return f"root ( {render(children[0])} , {render(children[1])} )"
        parts = []
        if node.text and node.text.strip():
            parts.append(node.text.strip())
        for child in children:
            rendered = render(child)
            if rendered:
                parts.append(rendered)
            if child.tail and child.tail.strip():
                parts.append(child.tail.strip())
        return " ".join(parts)

    return render(root)


def reconcile_formulas(
    structure_formulas: list[ParsedFormula],
    specialist_formulas: list[ParsedFormula],
) -> list[FormulaReconciliation]:
    """Align formula regions and compare their mathematical symbol sequences."""
    available = set(range(len(structure_formulas)))
    results: list[FormulaReconciliation] = []
    for specialist in specialist_formulas:
        candidates = [
            (index, _formula_overlap(structure_formulas[index], specialist))
            for index in available
        ]
        candidates = [value for value in candidates if value[1] >= 0.10]
        if not candidates:
            results.append(
                FormulaReconciliation(
                    specialist.ordinal,
                    None,
                    "insufficient",
                    0.0,
                    {
                        "policy_version": FORMULA_RECONCILIATION_POLICY,
                        "reason": "no_overlapping_structure_formula",
                    },
                )
            )
            continue
        structure_index, overlap = max(candidates, key=lambda value: value[1])
        available.remove(structure_index)
        structure = structure_formulas[structure_index]
        left = formula_tokens(structure)
        right = formula_tokens(specialist)
        details = _symbol_comparison(left, right)
        details.update(
            {
                "policy_version": FORMULA_RECONCILIATION_POLICY,
                "structure_sha256": _formula_sha256(structure),
                "specialist_sha256": _formula_sha256(specialist),
            }
        )
        if not left or not right:
            verdict = "insufficient"
            details["reason"] = "formula_has_no_comparable_symbols"
        elif _formula_display(structure) == _formula_display(specialist):
            verdict = "exact"
        elif left == right or _symbols_are_consistent(details):
            verdict = "normalized_equivalent"
        else:
            verdict = "material_conflict"
        results.append(
            FormulaReconciliation(
                specialist.ordinal,
                structure.ordinal,
                verdict,
                overlap,
                details,
            )
        )
    return results


def _formula_display(formula: ParsedFormula) -> str:
    return " ".join((formula.latex or formula.mathml or "").split()).casefold()


def _formula_sha256(formula: ParsedFormula) -> str:
    return hashlib.sha256(_formula_display(formula).encode()).hexdigest()


def _symbol_comparison(left: list[str], right: list[str]) -> dict[str, object]:
    symbols = _multiset_metrics(left, right)
    operators = _multiset_metrics(
        [token for token in left if token in _OPERATORS],
        [token for token in right if token in _OPERATORS],
    )
    identifiers = _multiset_metrics(
        [token for token in left if token[:1].isalpha()],
        [token for token in right if token[:1].isalpha()],
    )
    numbers = _multiset_metrics(
        [token for token in left if token[:1].isdigit()],
        [token for token in right if token[:1].isdigit()],
    )
    scripts = _multiset_metrics(
        [token for token in left if token in {"^", "_"}],
        [token for token in right if token in {"^", "_"}],
    )
    delimiters = _multiset_metrics(
        [token for token in left if token in {"(", ")", "[", "]"}],
        [token for token in right if token in {"(", ")", "[", "]"}],
    )
    signed_numbers = _multiset_metrics(
        _signed_numbers(left),
        _signed_numbers(right),
    )
    return {
        "structure_symbol_count": len(left),
        "specialist_symbol_count": len(right),
        "symbol_precision": symbols["precision"],
        "symbol_recall": symbols["recall"],
        "symbol_f1": symbols["f1"],
        "sequence_similarity": round(SequenceMatcher(None, left, right).ratio(), 6),
        "operator_f1": operators["f1"],
        "identifier_f1": identifiers["f1"],
        "number_f1": numbers["f1"],
        "script_f1": scripts["f1"],
        "delimiter_f1": delimiters["f1"],
        "signed_number_f1": signed_numbers["f1"],
    }


def _multiset_metrics(left: list[str], right: list[str]) -> dict[str, float]:
    if not left and not right:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0}
    intersection = sum((Counter(left) & Counter(right)).values())
    precision = intersection / len(right) if right else 0.0
    recall = intersection / len(left) if left else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "f1": round(f1, 6),
    }


def _symbols_are_consistent(details: dict[str, object]) -> bool:
    return (
        float(details["symbol_f1"]) >= 0.90
        and float(details["sequence_similarity"]) >= 0.90
        and float(details["operator_f1"]) >= 0.95
        and float(details["number_f1"]) >= 0.90
        and float(details["script_f1"]) >= 0.75
        and float(details["delimiter_f1"]) >= 0.90
        and float(details["signed_number_f1"]) >= 0.999
    )


def _signed_numbers(tokens: list[str]) -> list[str]:
    result: list[str] = []
    for index, token in enumerate(tokens):
        if not token[:1].isdigit():
            continue
        sign = ""
        if index > 0 and tokens[index - 1] in {"+", "-"}:
            if index == 1 or tokens[index - 2] in _OPERATORS | {"(", "[", ","}:
                sign = tokens[index - 1]
        result.append(f"{sign}{token}")
    return result


def _formula_overlap(left: ParsedFormula, right: ParsedFormula) -> float:
    best = 0.0
    for a in left.boxes:
        for b in right.boxes:
            if a.page != b.page:
                continue
            x1, y1 = max(a.x, b.x), max(a.y, b.y)
            x2 = min(a.x + a.width, b.x + b.width)
            y2 = min(a.y + a.height, b.y + b.height)
            intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
            smaller = min(a.width * a.height, b.width * b.height)
            best = max(best, intersection / smaller if smaller else 0.0)
    return best


class DoclingClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    def parse_pdf(
        self,
        pdf_path: Path,
        pages: list[PageSurface],
        selected_pages: list[int],
    ) -> DoclingParse:
        if not selected_pages:
            raise DoclingRejected("Docling requires at least one routed source page")
        worker = Path(__file__).with_name("docling_worker.py")
        with tempfile.TemporaryDirectory(prefix="docling-") as temporary:
            output = Path(temporary) / "result.json"
            try:
                result = run_isolated_python(
                    worker,
                    [
                        str(pdf_path),
                        str(output),
                        str(self.settings.docling_document_timeout_seconds),
                        str(self.settings.max_pdf_pages),
                        str(self.settings.max_upload_bytes),
                        str(self.settings.docling_max_output_bytes),
                        canonical_json(selected_pages),
                    ],
                    timeout_seconds=self.settings.docling_timeout_seconds,
                    memory_bytes=self.settings.docling_memory_mb * 1024 * 1024,
                    max_output_bytes=64 * 1024,
                )
            except IsolationTimeout as exc:
                raise DoclingUnavailable("Docling exceeded its isolated execution timeout") from exc
            except IsolationError as exc:
                raise DoclingUnavailable(f"Docling isolation failed: {exc}") from exc
            if result.returncode != 0:
                reason = result.stderr.decode("utf-8", errors="replace")[-2000:].strip()
                if result.returncode == 78:
                    raise DoclingRejected(reason or "Docling is not installed")
                raise DoclingUnavailable(reason or f"Docling exited with code {result.returncode}")
            if not output.is_file() or output.stat().st_size > self.settings.docling_max_output_bytes:
                raise DoclingRejected("Docling did not produce a bounded structured artifact")
            payload = output.read_bytes()
        return replace(
            parse_docling_envelope(payload, pages),
            resource_usage=dict(result.resource_usage),
        )
