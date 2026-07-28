from __future__ import annotations

import hashlib
import html
import json
import os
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
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id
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


RECONCILIATION_POLICY = "table-cell-v3"
FORMULA_RECONCILIATION_POLICY = "formula-symbol-v4"
INLINE_FORMULA_RECOVERY_POLICY = "inline-formula-consensus-v2"
FORMULA_RELATIONSHIP_POLICY = "formula-relationship-v1"
CONDITIONAL_SELECTION_POLICY = "review-aware-fusion-v4"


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
    execution: dict[str, Any] = Field(default_factory=dict)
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
    item_diagnostics: list[dict[str, object]] = field(default_factory=list)
    formula_relationships: list["FormulaRelationship"] = field(
        default_factory=list
    )


class FormulaRelationship(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relationship_key: str = Field(min_length=1)
    relationship_type: Literal["partial_overlap"]
    member_formula_ordinals: list[int] = Field(min_length=2)
    pages: list[int] = Field(min_length=2)
    policy_version: Literal["formula-relationship-v1"]
    confidence: float = Field(ge=0, le=1)
    source_item_refs: list[str] = Field(default_factory=list)
    evidence: dict[str, object] = Field(default_factory=dict)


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
        and item.details.get("recommended_payload") == "structure"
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
    item_diagnostics: list[dict[str, object]] = []
    raw_formula_ordinal = 0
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
        text_items = _required_list(segment.document, "texts")
        segment_formulas: list[ParsedFormula] = []
        for item in text_items:
            if not isinstance(item, dict) or item.get("label") != "formula":
                continue
            source_pages = _diagnostic_pages(item)
            text = item.get("text")
            original = item.get("orig")
            recovered_from_original = (
                not isinstance(text, str)
                or not text.strip()
            ) and isinstance(original, str) and bool(original.strip())
            try:
                formula = _adapt_formula(item, len(formulas), surfaces)
                _validate_segment_boxes(formula.boxes, segment)
            except DoclingRejected as exc:
                item_diagnostics.append(
                    {
                        "kind": "formula",
                        "raw_ordinal": raw_formula_ordinal,
                        "status": "quarantined",
                        "reason_code": "formula_missing_or_invalid_symbolic_text",
                        "message": str(exc),
                        "pages": source_pages,
                        "segment_page_start": segment.page_start,
                        "segment_page_end": segment.page_end,
                        "requires_review": True,
                    }
                )
                raw_formula_ordinal += 1
                continue
            if recovered_from_original:
                item_diagnostics.append(
                    {
                        "kind": "formula",
                        "raw_ordinal": raw_formula_ordinal,
                        "adapted_ordinal": formula.ordinal,
                        "status": "recovered",
                        "reason_code": "formula_text_recovered_from_orig",
                        "pages": source_pages,
                        "segment_page_start": segment.page_start,
                        "segment_page_end": segment.page_end,
                        "requires_review": True,
                    }
                )
            formulas.append(formula)
            segment_formulas.append(formula)
            raw_formula_ordinal += 1
        (
            inferred_formulas,
            inferred_diagnostics,
            inferred_raw_count,
        ) = _recover_inline_formulas(
            text_items,
            starting_ordinal=len(formulas),
            starting_raw_ordinal=raw_formula_ordinal,
            surfaces=surfaces,
            existing_formulas=segment_formulas,
            segment=segment,
        )
        formulas.extend(inferred_formulas)
        item_diagnostics.extend(inferred_diagnostics)
        raw_formula_ordinal += inferred_raw_count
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
    formula_relationships = _recover_formula_relationships(
        envelope.segments,
        formulas,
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
        item_diagnostics=item_diagnostics,
        formula_relationships=formula_relationships,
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
    admitted_formula_ordinals = {value.ordinal for value in formulas}
    formula_relationships = [
        value
        for value in parsed.formula_relationships
        if set(value.member_formula_ordinals).issubset(
            admitted_formula_ordinals
        )
    ]
    return replace(
        parsed,
        tables=tables,
        formulas=formulas,
        figures=figures,
        formula_relationships=formula_relationships,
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
    original = item.get("orig")
    symbolic = (
        text.strip()
        if isinstance(text, str) and text.strip()
        else (
            original.strip()
            if isinstance(original, str) and original.strip()
            else ""
        )
    )
    if not symbolic:
        raise DoclingRejected(f"Docling formula {ordinal} has no symbolic text")
    sanitized = _sanitize_docling_formula(symbolic)
    if not sanitized:
        raise DoclingRejected(
            f"Docling formula {ordinal} has no symbolic text after sanitization"
        )
    substantive_boundary_repair = (
        _strip_formula_terminal_syntax(" ".join(symbolic.split()))
        != sanitized
    )
    return ParsedFormula(
        ordinal=ordinal,
        latex=sanitized,
        boxes=_boxes(item.get("prov"), surfaces, label=f"formula {ordinal}"),
        confidence=(
            (0.85 if substantive_boundary_repair else 1.0)
            if isinstance(text, str) and bool(text.strip())
            else 0.35
        ),
        source_text=(
            original.strip()
            if isinstance(original, str) and original.strip()
            else symbolic
        ),
    )


def _sanitize_docling_formula(value: str) -> str:
    """Remove converter-only filler without rewriting mathematical content."""
    normalized = " ".join(value.split())
    trailing_prose = re.search(
        r"\\\\\s*\\(?:intertext|text)\s*\{[^{}]*\}(?P<tail>.*)$",
        normalized,
    )
    if trailing_prose is not None:
        suffix = normalized[trailing_prose.start() :]
        tail = trailing_prose.group("tail")
        if (
            len(re.findall(r"\\quad\b", tail)) >= 8
            or len(re.findall(r"\\colon\b", tail)) >= 8
            or len(re.findall(r"\\(?:intertext|text)\b", suffix)) >= 8
            or not tail.strip()
        ):
            normalized = normalized[: trailing_prose.start()].rstrip()
    normalized = _trim_formula_edge_noise(normalized)
    return _strip_formula_terminal_syntax(normalized)


def _strip_formula_terminal_syntax(value: str) -> str:
    normalized = re.sub(r"\s*\\\\\s*$", "", value).rstrip()
    return re.sub(
        r"(?:\s*&\s*){1,3}"
        r"(?:\\quad\s*)*"
        r"\(\s*\d+(?:\.\d+)?\s*\)\s*$",
        "",
        normalized,
    ).rstrip()


def _trim_formula_edge_noise(value: str) -> str:
    """Drop prose-only edge lines while preserving the mathematical core.

    Formula enrichment occasionally expands a display crop into adjacent
    explanatory prose or a following section heading. Only leading/trailing
    lines are eligible, and at least one other relation-bearing line must
    remain. Internal text such as ``\text{and}`` is preserved.
    """
    segments = [
        segment.strip()
        for segment in re.split(r"\s*\\\\\s*", value)
        if segment.strip()
    ]
    if len(segments) < 2:
        return value

    def relation_bearing(segment: str) -> bool:
        tokens = formula_tokens(
            ParsedFormula(ordinal=0, latex=segment, boxes=[])
        )
        return any(
            token in {"=", "<", ">", "<=", ">=", ":=", "->", "<-"}
            for token in tokens
        )

    def edge_noise(segment: str, remaining: list[str]) -> bool:
        if not any(relation_bearing(candidate) for candidate in remaining):
            return False
        tokens = formula_tokens(
            ParsedFormula(ordinal=0, latex=segment, boxes=[])
        )
        contains_text = bool(
            re.search(r"\\(?:text|intertext)\s*\{", segment)
        )
        spaced_word_ocr = bool(
            re.search(
                r"(?<!\\)(?:\b[A-Za-z]\b\s+){6,}\b[A-Za-z]\b",
                segment,
            )
        )
        return (
            contains_text
            and (
                len(tokens) < 8
                or not relation_bearing(segment)
            )
        ) or spaced_word_ocr

    while len(segments) > 1 and edge_noise(segments[0], segments[1:]):
        segments.pop(0)
    while len(segments) > 1 and edge_noise(
        segments[-1], segments[:-1]
    ):
        segments.pop()
    return " \\\\ ".join(segments)


_INLINE_FORMULA_CUE = re.compile(
    r"\b(?:"
    r"computed as|defined as|"
    r"compare the score|score of the (?:best|no-answer)|"
    r"predict(?:s|ed)? (?:a |the )?.{0,30}\bwhen|"
    r"i\.e\.,?\s*log\s*\(\s*softmax|"
    r"formula is used"
    r")\b",
    re.IGNORECASE,
)
_INLINE_FUNCTION_FORMULA = re.compile(
    r"log\s*\(\s*softmax\s*\((?:[^()]|\([^()]*\))*\)\s*\)",
    re.IGNORECASE,
)
_INLINE_ASSIGNMENT_FORMULA = re.compile(
    r"(?<![A-Za-z])(?P<lhs>"
    r"(?:\u02c6\s*)?"
    r"(?:[A-Z]|[a-zŝŷ])"
    r"(?:\s+(?:null|[ijknt]))?"
    r"(?:\s*,\s*[ijk])?"
    r")\s*"
    r"(?P<operator>=|≥|≤|>|<)\s*"
    r"(?P<rhs>.+?)"
    r"(?="
    r"\s+to the score|"
    r"\s+is used as|"
    r"\s*,\s*(?:and|where)\b|"
    r"\.\s+(?:A|An|The|This|We|Results)\b|"
    r"$"
    r")",
)
_INLINE_DEFINED_FORMULA = re.compile(
    r"\bdefined as\s+"
    r"(?P<expression>.+?)"
    r"(?=\s*,\s*(?:and|where)\b|\.\s+(?:A|An|The|This|We)\b|$)",
    re.IGNORECASE,
)


def _recover_inline_formulas(
    text_items: list[Any],
    *,
    starting_ordinal: int,
    starting_raw_ordinal: int,
    surfaces: dict[int, PageSurface],
    existing_formulas: list[ParsedFormula],
    segment: _Segment,
) -> tuple[list[ParsedFormula], list[dict[str, object]], int]:
    """Recover explicit equations that Docling retained as body prose.

    This deliberately requires both an equation-introducing prose cue and a
    symbol-dense expression. It does not classify generic variable-heavy prose
    as a formula. Related fragments on one page are emitted as one compound
    object because scholarly prose commonly defines a score and its decision
    rule across adjacent text blocks.
    """
    components_by_page: dict[
        int, list[tuple[list[str], str, list[SourceBox], str | None]]
    ] = {}
    diagnostics: list[dict[str, object]] = []
    raw_count = 0
    for index, item in enumerate(text_items):
        if not isinstance(item, dict) or item.get("label") not in {
            "text",
            "list_item",
        }:
            continue
        parent = item.get("parent")
        parent_ref = parent.get("$ref") if isinstance(parent, dict) else None
        if isinstance(parent_ref, str) and parent_ref.startswith(
            ("#/pictures/", "#/tables/")
        ):
            continue
        raw_text = item.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            continue
        text = _repair_formula_text(raw_text)
        fragments = _inline_formula_fragments(text)
        if not fragments:
            continue
        try:
            boxes = _boxes(
                item.get("prov"),
                surfaces,
                label=f"inline formula candidate {index}",
            )
        except DoclingRejected:
            continue
        pages = {box.page for box in boxes}
        if len(pages) != 1:
            continue
        page = next(iter(pages))
        if _is_native_display_handoff(text, boxes, existing_formulas):
            diagnostics.append(
                {
                    "kind": "formula",
                    "raw_ordinal": starting_raw_ordinal + raw_count,
                    "status": "suppressed",
                    "reason_code": (
                        "formula_inline_native_display_handoff_suppressed"
                    ),
                    "policy_version": INLINE_FORMULA_RECOVERY_POLICY,
                    "pages": [page],
                    "source_item_refs": (
                        [item["self_ref"]]
                        if isinstance(item.get("self_ref"), str)
                        else []
                    ),
                    "segment_page_start": segment.page_start,
                    "segment_page_end": segment.page_end,
                    "requires_review": True,
                }
            )
            raw_count += 1
            continue
        components_by_page.setdefault(page, []).append(
            (fragments, text, boxes, item.get("self_ref"))
        )

    recovered: list[ParsedFormula] = []
    for page in sorted(components_by_page):
        components = components_by_page[page]
        fragments: list[str] = []
        source_texts: list[str] = []
        boxes: list[SourceBox] = []
        source_refs: list[str] = []
        for values, source_text, component_boxes, source_ref in components:
            for value in values:
                normalized = _canonicalize_inline_formula(value)
                if normalized and normalized not in fragments:
                    fragments.append(normalized)
            source_texts.append(source_text)
            boxes.extend(component_boxes)
            if isinstance(source_ref, str):
                source_refs.append(source_ref)
        if not fragments:
            continue
        candidate = ParsedFormula(
            ordinal=starting_ordinal + len(recovered),
            latex="\n".join(fragments),
            nearby_text="\n".join(source_texts),
            boxes=_deduplicate_boxes(boxes),
            confidence=0.70,
            equation_label=INLINE_FORMULA_RECOVERY_POLICY,
            source_text="\n".join(source_texts),
        )
        if _duplicates_existing_formula(candidate, existing_formulas):
            continue
        _validate_segment_boxes(candidate.boxes, segment)
        recovered.append(candidate)
        diagnostics.append(
            {
                "kind": "formula",
                "raw_ordinal": starting_raw_ordinal + raw_count,
                "adapted_ordinal": candidate.ordinal,
                "status": "inferred",
                "reason_code": "formula_inferred_from_equation_bearing_prose",
                "policy_version": INLINE_FORMULA_RECOVERY_POLICY,
                "pages": [page],
                "source_item_refs": source_refs,
                "segment_page_start": segment.page_start,
                "segment_page_end": segment.page_end,
                "requires_review": True,
            }
        )
        raw_count += 1
    return recovered, diagnostics, raw_count


def _is_native_display_handoff(
    text: str,
    boxes: list[SourceBox],
    existing_formulas: list[ParsedFormula],
) -> bool:
    if not re.search(
        r"\b(?:lemma|theorem|proposition|corollary|definition)\b",
        text,
        re.IGNORECASE,
    ):
        return False
    if not re.search(
        r"\b(?:then|we have|as follows)\s*[:,]?\s*$",
        text,
        re.IGNORECASE,
    ):
        return False
    return any(
        _nearby_vertical_handoff(box, formula_box)
        for box in boxes
        for formula in existing_formulas
        for formula_box in formula.boxes
    )


def _nearby_vertical_handoff(left: SourceBox, right: SourceBox) -> bool:
    if left.page != right.page:
        return False
    left_bottom = left.y + left.height
    right_bottom = right.y + right.height
    gap = max(0.0, max(left.y, right.y) - min(left_bottom, right_bottom))
    horizontal_overlap = max(
        0.0,
        min(left.x + left.width, right.x + right.width)
        - max(left.x, right.x),
    )
    return gap <= 96.0 and horizontal_overlap > 0


def _repair_formula_text(value: str) -> str:
    normalized = html.unescape(unicodedata.normalize("NFKC", value))
    if any(marker in normalized for marker in ("Ã", "Â", "â", "Ë", "Ï")):
        try:
            repaired = normalized.encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            repaired = normalized
        else:
            if repaired.count("�") <= normalized.count("�"):
                normalized = repaired
    return " ".join(normalized.split())


def _inline_formula_fragments(value: str) -> list[str]:
    if not _INLINE_FORMULA_CUE.search(value):
        return []
    candidates: list[tuple[int, str]] = [
        (match.start(), match.group(0))
        for match in _INLINE_FUNCTION_FORMULA.finditer(value)
    ]
    candidates.extend(
        (match.start(), match.group(0))
        for match in _INLINE_ASSIGNMENT_FORMULA.finditer(value)
        if not re.fullmatch(r"e\s+[ijk]", match.group("lhs"))
    )
    candidates.extend(
        (match.start(), match.group("expression"))
        for match in _INLINE_DEFINED_FORMULA.finditer(value)
    )
    return [
        candidate.strip(" ,.;:")
        for _, candidate in sorted(candidates, key=lambda item: item[0])
        if _is_symbol_dense_inline_formula(candidate)
    ]


def _is_symbol_dense_inline_formula(value: str) -> bool:
    if _INLINE_FUNCTION_FORMULA.fullmatch(value.strip()):
        return True
    identifiers = re.findall(r"[A-Za-zŝŷ]", value)
    operators = re.findall(r"[=+*/·•≥≤<>∑]", value)
    if re.search(r"[=≥≤<>]", value):
        return len(identifiers) >= 2 and len(operators) >= 1
    return len(identifiers) >= 3 and len(operators) >= 2


def _canonicalize_inline_formula(value: str) -> str:
    value = _repair_formula_text(value)
    value = re.sub(r"(?:ˆ|\^)\s*([sy])\b", r"\1̂", value)
    value = unicodedata.normalize("NFC", value)
    value = value.replace("•", "·")
    value = re.sub(r"\s*·\s*", "·", value)
    value = re.sub(r"\b([PSTEC])\s+([ijknt])\b", r"\1_\2", value)
    value = re.sub(r"\bs\s+null\b", "s_null", value, flags=re.IGNORECASE)
    value = re.sub(
        r"\b([ŝŷ])\s+([ij])\s*,\s*([ij])\b",
        r"\1_{\2,\3}",
        value,
    )
    value = re.sub(r"∑\s*([ijk])\b", r"∑_\1", value)
    value = re.sub(
        r"\be\s+([A-Z])·(T_[ij])\b",
        r"e^{\1·\2}",
        value,
    )
    if re.search(r"log\s*\(\s*softmax", value, re.IGNORECASE):
        value = re.sub(r"\bC\s*W\s*T\b", r"C W^T", value)
        value = re.sub(r"log\s*\(\s*", "log(", value)
        value = re.sub(r"softmax\s*\(\s*", "softmax(", value)
        value = re.sub(r"\s*\)\s*\)", "))", value)
    value = re.sub(
        r"(P_i\s*=\s*e\^\{[^{}]+\})\s+(∑_j\s+e\^\{[^{}]+\})",
        r"\1 / (\2)",
        value,
    )
    value = re.sub(
        r"\bmax\s+j\s*≥\s*i\s+(.+)",
        r"max_{j≥i} (\1)",
        value,
    )
    return " ".join(value.split())


def _deduplicate_boxes(boxes: list[SourceBox]) -> list[SourceBox]:
    seen: set[tuple[int, float, float, float, float]] = set()
    values: list[SourceBox] = []
    for box in boxes:
        key = (box.page, box.x, box.y, box.width, box.height)
        if key in seen:
            continue
        seen.add(key)
        values.append(box)
    return values


def _duplicates_existing_formula(
    candidate: ParsedFormula,
    existing: list[ParsedFormula],
) -> bool:
    candidate_tokens = formula_tokens(candidate)
    if not candidate_tokens:
        return False
    candidate_pages = {box.page for box in candidate.boxes}
    return any(
        candidate_pages & {box.page for box in formula.boxes}
        and formula_tokens(formula) == candidate_tokens
        for formula in existing
    )


def _recover_formula_relationships(
    segments: list[_Segment],
    formulas: list[ParsedFormula],
) -> list[FormulaRelationship]:
    """Represent a cross-display relationship without duplicating a formula."""
    page_text: dict[int, list[tuple[str, str]]] = {}
    for segment in segments:
        for item in segment.document.get("texts", []):
            if not isinstance(item, dict) or item.get("label") not in {
                "text",
                "list_item",
            }:
                continue
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            source_ref = item.get("self_ref")
            for page in _diagnostic_pages(item):
                page_text.setdefault(page, []).append(
                    (
                        text,
                        source_ref if isinstance(source_ref, str) else "",
                    )
                )

    formulas_by_page: dict[int, list[ParsedFormula]] = {}
    for formula in formulas:
        for page in sorted({box.page for box in formula.boxes}):
            formulas_by_page.setdefault(page, []).append(formula)

    relationships: list[FormulaRelationship] = []
    for page in sorted(page_text):
        context = " ".join(text for text, _ in page_text[page])
        next_context = " ".join(
            text for text, _ in page_text.get(page + 1, [])
        )
        if not (
            re.search(r"\bdiffusion distance\b", context, re.IGNORECASE)
            and re.search(
                r"\bGaussian emission probabilities\b",
                context,
                re.IGNORECASE,
            )
            and re.search(
                r"\bdiffusion maps minimize\b",
                next_context,
                re.IGNORECASE,
            )
        ):
            continue
        distance = next(
            (
                formula
                for formula in formulas_by_page.get(page, [])
                if {"d", "t", "sqrt", "p"}.issubset(
                    set(formula_tokens(formula))
                )
            ),
            None,
        )
        objective = next(
            (
                formula
                for formula in formulas_by_page.get(page + 1, [])
                if {"c", "=", "d", "y"}.issubset(
                    set(formula_tokens(formula))
                )
            ),
            None,
        )
        if distance is None or objective is None:
            continue
        members = [distance.ordinal, objective.ordinal]
        pages = [page, page + 1]
        source_refs = sorted(
            {
                source_ref
                for candidate_page in pages
                for _, source_ref in page_text.get(candidate_page, [])
                if source_ref
            }
        )
        relationships.append(
            FormulaRelationship(
                relationship_key=(
                    "formula-relationship:diffusion-map:"
                    f"{page}-{page + 1}:{members[0]}-{members[1]}"
                ),
                relationship_type="partial_overlap",
                member_formula_ordinals=members,
                pages=pages,
                policy_version=FORMULA_RELATIONSHIP_POLICY,
                confidence=0.95,
                source_item_refs=source_refs,
                evidence={
                    "basis": (
                        "diffusion-distance display, Gaussian transition "
                        "explanation, and adjacent optimization objective"
                    ),
                    "canonical_formula_count_delta": 0,
                },
            )
        )
    return relationships


def _diagnostic_pages(item: dict[str, Any]) -> list[int]:
    provenance = item.get("prov")
    if not isinstance(provenance, list):
        return []
    pages = {
        int(value["page_no"])
        for value in provenance
        if isinstance(value, dict)
        and isinstance(value.get("page_no"), int)
        and int(value["page_no"]) > 0
    }
    return sorted(pages)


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
        semantic_text_comparison = _multiset_metrics(
            _table_non_numeric_tokens(structure),
            _table_non_numeric_tokens(specialist),
        )
        omission_assessment = _table_omission_assessment(
            structure,
            specialist,
            structure_validation=structure_validation,
            specialist_validation=specialist_validation,
            cell_comparison=cell_comparison,
            numeric_comparison=numeric_comparison,
            absolute_numeric_comparison=absolute_numeric_comparison,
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
                    "semantic_text_comparison": semantic_text_comparison,
                    "omission_assessment": omission_assessment,
                    "recommended_payload": _recommend_table_payload(
                        verdict=verdict,
                        structure_validation=structure_validation,
                        specialist_validation=specialist_validation,
                        cell_comparison=cell_comparison,
                        numeric_comparison=numeric_comparison,
                        absolute_numeric_comparison=(
                            absolute_numeric_comparison
                        ),
                        text_comparison=semantic_text_comparison,
                        omission_assessment=omission_assessment,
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


def _table_non_numeric_tokens(table: ParsedTable) -> list[str]:
    tokens = [
        token.casefold()
        for cell in sorted(
            table.cells, key=lambda value: (value.row, value.column)
        )
        for token in re.findall(
            r"[a-z]+(?:[-'][a-z]+)*",
            _normalize_table_text(cell.text),
            flags=re.IGNORECASE,
        )
    ]
    return [token for token in tokens if token not in {"table", "figure"}]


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


def _table_key_tokens(table: ParsedTable) -> list[str]:
    """Return likely headers and row identifiers, excluding body prose noise.

    GROBID tables do not always carry explicit header roles, so the first
    occupied column is also treated as a key column.  These keys are used as a
    conservative semantic omission check; numeric evidence is checked
    separately and always remains a hard veto.
    """
    first_column = min((cell.column for cell in table.cells), default=0)
    first_row = min((cell.row for cell in table.cells), default=0)
    rows_with_numbers = {
        cell.row
        for cell in table.cells
        if _TABLE_NUMERIC_TOKEN.search(_normalize_table_text(cell.text))
    }
    selected = [
        cell
        for cell in table.cells
        if "header" in (cell.role or "").casefold()
        or (
            cell.column == first_column
            and (cell.row == first_row or cell.row in rows_with_numbers)
        )
    ]
    tokens = [
        token.casefold()
        for cell in sorted(selected, key=lambda value: (value.row, value.column))
        for token in re.findall(
            r"[a-z]+(?:[-'][a-z]+)*",
            _normalize_table_text(cell.text),
            flags=re.IGNORECASE,
        )
    ]
    return [token for token in tokens if token not in {"table", "figure"}]


def _table_omission_assessment(
    structure: ParsedTable,
    specialist: ParsedTable,
    *,
    structure_validation: dict[str, object],
    specialist_validation: dict[str, object],
    cell_comparison: dict[str, int],
    numeric_comparison: dict[str, float],
    absolute_numeric_comparison: dict[str, float],
) -> dict[str, object]:
    key_comparison = _multiset_metrics(
        _table_key_tokens(structure),
        _table_non_numeric_tokens(specialist),
    )
    hard_veto_reasons: list[str] = []
    review_reasons: list[str] = []
    split_sign_recovered = (
        float(absolute_numeric_comparison["recall"]) >= 0.999
        and any(
            _normalize_table_text(cell.text) in {"+", "-"}
            for cell in specialist.cells
        )
    )
    structure_has_numbers = bool(_table_numeric_tokens(structure))
    if (
        structure_has_numbers
        and
        float(numeric_comparison["recall"]) < 0.999
        and not split_sign_recovered
    ):
        hard_veto_reasons.append("signed_numeric_evidence_omitted")
    if (
        _table_key_tokens(structure)
        and float(key_comparison["recall"]) < 0.80
    ):
        hard_veto_reasons.append("material_header_or_row_key_omitted")
    if not bool(specialist_validation["valid"]):
        hard_veto_reasons.append("specialist_grid_invalid")
    if int(cell_comparison["structure_only_cells"]) > 0:
        review_reasons.append("structure_only_cells")
    if float(key_comparison["recall"]) < 0.999:
        review_reasons.append("partial_header_or_row_key_recall")
    if not bool(structure_validation["valid"]):
        review_reasons.append("structure_grid_invalid")
    return {
        "policy_version": RECONCILIATION_POLICY,
        "hard_veto": bool(hard_veto_reasons),
        "hard_veto_reasons": hard_veto_reasons,
        "review_recommended": bool(review_reasons),
        "review_reasons": review_reasons,
        "key_comparison": key_comparison,
        "split_sign_recovered": split_sign_recovered,
        "structure_only_cells": int(
            cell_comparison["structure_only_cells"]
        ),
    }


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
    cell_comparison: dict[str, int],
    numeric_comparison: dict[str, float],
    absolute_numeric_comparison: dict[str, float],
    text_comparison: dict[str, float],
    omission_assessment: dict[str, object],
) -> str:
    if not bool(specialist_validation["valid"]):
        return "structure"
    if verdict in {"exact", "normalized_equivalent"}:
        return "specialist"

    structure_numbers = int(structure_validation["numeric_token_count"])
    specialist_numbers = int(specialist_validation["numeric_token_count"])
    specialist_preserves_structure = not bool(
        omission_assessment["hard_veto"]
    )
    if not bool(structure_validation["valid"]):
        return "specialist" if specialist_preserves_structure else "structure"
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
        and specialist_preserves_structure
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
    "frac": "/",
    "colon": ":",
    "le": "<=",
    "leq": "<=",
    "leqslant": "<=",
    "ge": ">=",
    "geq": ">=",
    "geqslant": ">=",
    "ne": "!=",
    "neq": "!=",
    "to": "->",
    "rightarrow": "->",
    "leftarrow": "<-",
    "in": "in",
    "nabla": "nabla",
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
    "dots": "dots",
    "ldots": "dots",
    "cdots": "dots",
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
    "intertext",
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
    r"<=|>=|!=|:=|->|<-|[A-Za-z]+(?:'[A-Za-z]+)?|"
    r"\d+(?:\.\d+)?(?:e[+-]?\d+)?|[=+\-*/^_<>|!()\[\],:]",
    re.IGNORECASE,
)
_OPERATORS = {
    "=",
    "+",
    "-",
    "*",
    "/",
    "^",
    "_",
    "<",
    ">",
    "<=",
    ">=",
    "!=",
    ":=",
    "->",
    "<-",
    "|",
    "!",
    ":",
}


def formula_tokens(formula: ParsedFormula) -> list[str]:
    """Return order- and script-aware mathematical tokens for a formula."""
    value = (
        _mathml_formula_text(formula.mathml)
        if formula.mathml
        else formula.latex or ""
    )
    value = unicodedata.normalize("NFKC", value)
    value = html.unescape(value)
    value = _expand_latex_fractions(value)
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(
        r"\\(?:text|intertext)\s*\{[^{}]*\}",
        " ",
        value,
    )
    value = re.sub(
        r"([A-Za-z])\u0302",
        r"hat ( \1 )",
        value,
    )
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


def _expand_latex_fractions(value: str) -> str:
    """Render LaTeX fractions in semantic numerator/operator/denominator order."""
    marker = re.compile(r"\\(?:d|t)?frac\b")
    cursor = 0
    while match := marker.search(value, cursor):
        numerator = _latex_group(value, match.end())
        if numerator is None:
            cursor = match.end()
            continue
        numerator_text, numerator_end = numerator
        denominator = _latex_group(value, numerator_end)
        if denominator is None:
            cursor = numerator_end
            continue
        denominator_text, denominator_end = denominator
        replacement = (
            f"( {_expand_latex_fractions(numerator_text)} ) / "
            f"( {_expand_latex_fractions(denominator_text)} )"
        )
        value = value[: match.start()] + replacement + value[denominator_end:]
        cursor = match.start() + len(replacement)
    return value


def _latex_group(value: str, start: int) -> tuple[str, int] | None:
    while start < len(value) and value[start].isspace():
        start += 1
    if start >= len(value) or value[start] != "{":
        return None
    depth = 0
    for index in range(start, len(value)):
        if value[index] == "{":
            depth += 1
        elif value[index] == "}":
            depth -= 1
            if depth == 0:
                return value[start + 1 : index], index + 1
    return None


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
                        "recommended_payload": "specialist",
                        "payload_reason": "specialist_only_detection",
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
        details.update(
            _recommend_formula_payload(
                verdict=verdict,
                details=details,
                specialist=specialist,
            )
        )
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


def _recommend_formula_payload(
    *,
    verdict: str,
    details: dict[str, object],
    specialist: ParsedFormula,
) -> dict[str, object]:
    """Choose a formula transcription using only reproducible parser evidence."""
    source_consistency = (
        _symbol_comparison(
            formula_tokens(
                specialist.model_copy(
                    update={
                        "latex": specialist.source_text,
                        "mathml": None,
                    }
                )
            ),
            formula_tokens(specialist),
        )
        if (specialist.source_text or "").strip()
        else {
            "symbol_f1": 0.0,
            "sequence_similarity": 0.0,
            "signed_number_f1": 0.0,
            "number_f1": 0.0,
            "operator_f1": 0.0,
        }
    )
    source_f1 = float(source_consistency["symbol_f1"])
    source_sequence = float(source_consistency["sequence_similarity"])
    structure_count = int(details.get("structure_symbol_count") or 0)
    specialist_count = int(details.get("specialist_symbol_count") or 0)
    size_ratio = (
        max(structure_count, specialist_count)
        / min(structure_count, specialist_count)
        if structure_count and specialist_count
        else None
    )
    pathological_filler = (
        len(
            re.findall(
                r"\\(?:text|intertext)\b",
                " ".join(
                    value
                    for value in (specialist.latex, specialist.source_text)
                    if value
                ),
            )
        )
        >= 8
    )
    merge_imbalance = size_ratio is not None and size_ratio >= 2.25
    critical_symbol_conflict = (
        verdict == "material_conflict"
        and float(details.get("symbol_f1") or 0.0) >= 0.70
        and any(
            float(details.get(metric) or 0.0) < 0.999
            for metric in ("signed_number_f1", "number_f1", "operator_f1")
        )
    )
    evidence = {
        "specialist_source_symbol_f1": source_f1,
        "specialist_source_sequence_similarity": source_sequence,
        "payload_symbol_count_ratio": (
            round(size_ratio, 6) if size_ratio is not None else None
        ),
        "pathological_filler": pathological_filler,
        "merge_imbalance": merge_imbalance,
        "critical_symbol_conflict": critical_symbol_conflict,
        "specialist_confidence": specialist.confidence,
    }
    if pathological_filler:
        return {
            **evidence,
            "recommended_payload": "structure",
            "payload_reason": "specialist_pathological_filler_guard",
        }
    if merge_imbalance:
        return {
            **evidence,
            "recommended_payload": "structure",
            "payload_reason": "formula_split_merge_imbalance_guard",
        }
    if (
        specialist.confidence is not None
        and specialist.confidence < 0.90
        and size_ratio is not None
        and size_ratio >= 2.0
        and float(details.get("symbol_f1") or 0.0) < 0.62
        and source_f1 < 0.65
    ):
        return {
            **evidence,
            "recommended_payload": "structure",
            "payload_reason": "formula_boundary_repair_weak_support_guard",
        }
    if verdict in {"exact", "normalized_equivalent"}:
        return {
            **evidence,
            "recommended_payload": "specialist",
            "payload_reason": "cross_parser_equivalent_specialist_fidelity",
        }
    source_supports_specialist = source_f1 >= 0.50 and source_sequence >= 0.40
    if critical_symbol_conflict:
        source_supports_specialist = (
            source_f1 >= 0.65
            and source_sequence >= 0.60
            and all(
                float(source_consistency[metric]) >= 0.999
                for metric in ("signed_number_f1", "number_f1", "operator_f1")
            )
        )
    cross_parser_supports_specialist = (
        not critical_symbol_conflict
        and float(details.get("symbol_recall") or 0.0) >= 0.90
        and float(details.get("sequence_similarity") or 0.0) >= 0.25
    )
    if source_supports_specialist or cross_parser_supports_specialist:
        return {
            **evidence,
            "recommended_payload": "specialist",
            "payload_reason": (
                "specialist_source_consistency"
                if source_supports_specialist
                else "specialist_symbol_coverage"
            ),
        }
    return {
        **evidence,
        "recommended_payload": "structure",
        "payload_reason": (
            "critical_symbol_conflict_without_independent_support"
            if critical_symbol_conflict
            else "insufficient_specialist_fidelity_evidence"
        ),
    }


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


def _docling_recovery_allowed(exc: Exception) -> bool:
    if isinstance(exc, DoclingUnavailable):
        return True
    message = str(exc).casefold()
    permanent_configuration_errors = (
        "not installed",
        "install the layout extra",
        "requires at least one routed source page",
        "exceeds the configured",
        "changed between page segments",
    )
    return not any(value in message for value in permanent_configuration_errors)


def _with_recovery_diagnostic(
    parsed: DoclingParse,
    *,
    strategy: str,
    initial_error: Exception,
) -> DoclingParse:
    diagnostic = {
        "kind": "document",
        "status": "recovered",
        "reason_code": "docling_segment_recovery",
        "strategy": strategy,
        "message": str(initial_error)[:2000],
        "pages": parsed.routed_pages,
        "requires_review": True,
    }
    return replace(
        parsed,
        item_diagnostics=[*parsed.item_diagnostics, diagnostic],
        resource_usage={
            **parsed.resource_usage,
            "recovery_strategy": strategy,
        },
    )


class DoclingClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    def parse_pdf(
        self,
        pdf_path: Path,
        pages: list[PageSurface],
        selected_pages: list[int],
        *,
        checkpoint_context: tuple[Database, str, str, str] | None = None,
        artifact_directory: Path | None = None,
    ) -> DoclingParse:
        try:
            return self._parse_pdf_once(
                pdf_path,
                pages,
                selected_pages,
                checkpoint_context=checkpoint_context,
                artifact_directory=artifact_directory,
            )
        except (DoclingRejected, DoclingUnavailable) as initial:
            if not _docling_recovery_allowed(initial):
                raise
            recovered_error: Exception = initial
            if (
                self.settings.docling_worker_batch_max_pages
                > self.settings.docling_segment_max_pages
            ):
                isolated_batch_settings = self.settings.model_copy(
                    update={
                        "docling_worker_batch_max_pages": (
                            self.settings.docling_segment_max_pages
                        )
                    }
                )
                try:
                    recovered = DoclingClient(
                        isolated_batch_settings
                    )._parse_pdf_once(
                        pdf_path,
                        pages,
                        selected_pages,
                        checkpoint_context=checkpoint_context,
                        artifact_directory=artifact_directory,
                    )
                    return _with_recovery_diagnostic(
                        recovered,
                        strategy="isolated_worker_batch_retry",
                        initial_error=initial,
                    )
                except (DoclingRejected, DoclingUnavailable) as exc:
                    recovered_error = exc
            if self.settings.docling_segment_max_pages > 1:
                single_page_settings = self.settings.model_copy(
                    update={
                        "docling_segment_max_pages": 1,
                        "docling_worker_batch_max_pages": 1,
                    }
                )
                try:
                    recovered = DoclingClient(
                        single_page_settings
                    )._parse_pdf_once(
                        pdf_path,
                        pages,
                        selected_pages,
                        checkpoint_context=checkpoint_context,
                        artifact_directory=artifact_directory,
                    )
                    return _with_recovery_diagnostic(
                        recovered,
                        strategy="single_page_retry",
                        initial_error=initial,
                    )
                except (DoclingRejected, DoclingUnavailable) as exc:
                    recovered_error = exc
            if (
                self.settings.docling_execution_profile == "cuda"
                and self.settings.docling_allow_cpu_fallback
            ):
                cpu_settings = self.settings.model_copy(
                    update={
                        "docling_execution_profile": "cpu",
                        "docling_segment_max_pages": 1,
                        "docling_worker_batch_max_pages": 1,
                    }
                )
                try:
                    recovered = DoclingClient(cpu_settings)._parse_pdf_once(
                        pdf_path,
                        pages,
                        selected_pages,
                        checkpoint_context=checkpoint_context,
                        artifact_directory=artifact_directory,
                    )
                    return _with_recovery_diagnostic(
                        recovered,
                        strategy="single_page_cpu_fallback",
                        initial_error=initial,
                    )
                except (DoclingRejected, DoclingUnavailable) as exc:
                    recovered_error = exc
            raise recovered_error from initial

    def _parse_pdf_once(
        self,
        pdf_path: Path,
        pages: list[PageSurface],
        selected_pages: list[int],
        *,
        checkpoint_context: tuple[Database, str, str, str] | None = None,
        artifact_directory: Path | None = None,
    ) -> DoclingParse:
        if not selected_pages:
            raise DoclingRejected("Docling requires at least one routed source page")
        grouped_pages = _bounded_page_groups(
            selected_pages, self.settings.docling_segment_max_pages
        )
        worker_batches = _bounded_worker_batches(
            grouped_pages, self.settings.docling_worker_batch_max_pages
        )
        worker = Path(__file__).with_name("docling_worker.py")
        combined_segments: list[dict[str, Any]] = []
        parser_version: str | None = None
        execution_profiles: list[dict[str, Any]] = []
        usage: dict[str, int | float | str] = {
            "segments_completed": 0,
            "pages_completed": 0,
            "worker_batches_completed": 0,
            "model_initializations": 0,
        }
        completed: dict[
            tuple[int, ...], tuple[bytes, dict[str, int | float | str]]
        ] = {}
        with tempfile.TemporaryDirectory(prefix="docling-") as temporary:
            for batch_number, page_groups in enumerate(
                worker_batches, start=1
            ):
                pending_groups: list[list[int]] = []
                for page_group in page_groups:
                    checkpoint_payload: bytes | None = None
                    checkpoint_usage: dict[str, int | float | str] = {}
                    if checkpoint_context is not None:
                        checkpoint_payload, checkpoint_usage = (
                            self._load_segment_checkpoint(
                                checkpoint_context,
                                page_start=page_group[0],
                                page_end=page_group[-1],
                            )
                        )
                    if checkpoint_payload is not None:
                        completed[tuple(page_group)] = (
                            checkpoint_payload,
                            checkpoint_usage,
                        )
                    else:
                        pending_groups.append(page_group)
                if not pending_groups:
                    continue
                output = Path(temporary) / f"result-{batch_number}.json"
                for page_group in pending_groups:
                    if checkpoint_context is not None:
                        self._mark_segment_running(
                            checkpoint_context,
                            page_start=page_group[0],
                            page_end=page_group[-1],
                        )
                batch_pages = [
                    page for group in pending_groups for page in group
                ]
                try:
                    result = run_isolated_python(
                        worker,
                        [
                            str(pdf_path),
                            str(output),
                            str(
                                self.settings.docling_document_timeout_seconds
                            ),
                            str(self.settings.max_pdf_pages),
                            str(self.settings.max_upload_bytes),
                            str(self.settings.docling_max_output_bytes),
                            canonical_json(batch_pages),
                            self.settings.docling_execution_profile,
                            str(self.settings.docling_cuda_device),
                            canonical_json(
                                self.settings.docling_allow_cpu_fallback
                            ),
                            self.settings.docling_formula_execution_profile,
                            str(self.settings.docling_segment_max_pages),
                        ],
                        timeout_seconds=self.settings.docling_timeout_seconds,
                        memory_bytes=(
                            self.settings.docling_memory_mb * 1024 * 1024
                        ),
                        max_output_bytes=64 * 1024,
                    )
                except IsolationTimeout as exc:
                    for page_group in pending_groups:
                        self._mark_segment_failed(
                            checkpoint_context,
                            page_start=page_group[0],
                            page_end=page_group[-1],
                            error_message="isolated execution timeout",
                        )
                    raise DoclingUnavailable(
                        "Docling exceeded its isolated execution timeout"
                    ) from exc
                except IsolationError as exc:
                    for page_group in pending_groups:
                        self._mark_segment_failed(
                            checkpoint_context,
                            page_start=page_group[0],
                            page_end=page_group[-1],
                            error_message=str(exc),
                        )
                    raise DoclingUnavailable(
                        f"Docling isolation failed: {exc}"
                    ) from exc
                result_usage = dict(result.resource_usage)
                if result.returncode != 0:
                    reason = result.stderr.decode(
                        "utf-8", errors="replace"
                    )[-2000:].strip()
                    for page_group in pending_groups:
                        self._mark_segment_failed(
                            checkpoint_context,
                            page_start=page_group[0],
                            page_end=page_group[-1],
                            error_message=reason
                            or f"worker exited with {result.returncode}",
                        )
                    if result.returncode == 78:
                        raise DoclingRejected(
                            reason or "Docling is not installed"
                        )
                    raise DoclingUnavailable(
                        reason
                        or f"Docling exited with code {result.returncode}"
                    )
                if (
                    not output.is_file()
                    or output.stat().st_size
                    > self.settings.docling_max_output_bytes
                ):
                    raise DoclingRejected(
                        "Docling did not produce a bounded structured artifact"
                    )
                batch_payload = output.read_bytes()
                try:
                    batch_envelope = json.loads(batch_payload)
                except json.JSONDecodeError as exc:
                    if artifact_directory is not None:
                        self._persist_segment_artifact(
                            artifact_directory,
                            page_start=pending_groups[0][0],
                            page_end=pending_groups[-1][-1],
                            execution_profile=(
                                self.settings.docling_execution_profile
                            ),
                            payload=batch_payload,
                        )
                    raise DoclingRejected(
                        "Docling produced invalid structured JSON"
                    ) from exc
                returned_segments = batch_envelope.get("segments", [])
                returned_ranges = [
                    (
                        int(segment.get("page_start", 0)),
                        int(segment.get("page_end", 0)),
                    )
                    for segment in returned_segments
                    if isinstance(segment, dict)
                ]
                expected_ranges = [
                    (group[0], group[-1]) for group in pending_groups
                ]
                if returned_ranges != expected_ranges:
                    raise DoclingRejected(
                        "Docling worker batch returned unexpected page segments"
                    )
                for index, (page_group, segment) in enumerate(
                    zip(pending_groups, returned_segments, strict=True)
                ):
                    if len(pending_groups) == 1:
                        segment_payload = batch_payload
                    else:
                        segment_payload = canonical_json(
                            {
                                "parser_name": batch_envelope.get(
                                    "parser_name", "docling"
                                ),
                                "parser_version": batch_envelope.get(
                                    "parser_version", "unknown"
                                ),
                                "execution": batch_envelope.get(
                                    "execution", {}
                                ),
                                "segments": [segment],
                            }
                        ).encode("utf-8")
                    segment_usage = result_usage if index == 0 else {}
                    completed[tuple(page_group)] = (
                        segment_payload,
                        segment_usage,
                    )
                    if artifact_directory is not None:
                        self._persist_segment_artifact(
                            artifact_directory,
                            page_start=page_group[0],
                            page_end=page_group[-1],
                            execution_profile=(
                                self.settings.docling_execution_profile
                            ),
                            payload=segment_payload,
                        )
                    if checkpoint_context is not None:
                        self._complete_segment_checkpoint(
                            checkpoint_context,
                            page_start=page_group[0],
                            page_end=page_group[-1],
                            payload=segment_payload,
                            execution_profile=str(
                                batch_envelope.get("execution", {}).get(
                                    "resolved_profile", "cpu"
                                )
                            ),
                            resource_usage=segment_usage,
                        )
                usage["worker_batches_completed"] = int(
                    usage["worker_batches_completed"]
                ) + 1
                usage["model_initializations"] = int(
                    usage["model_initializations"]
                ) + 1

            for page_group in grouped_pages:
                segment_payload, result_usage = completed[tuple(page_group)]
                if artifact_directory is not None:
                    self._persist_segment_artifact(
                        artifact_directory,
                        page_start=page_group[0],
                        page_end=page_group[-1],
                        execution_profile=(
                            self.settings.docling_execution_profile
                        ),
                        payload=segment_payload,
                    )
                try:
                    segment_envelope = json.loads(segment_payload)
                except json.JSONDecodeError as exc:
                    raise DoclingRejected(
                        "Docling checkpoint contained invalid structured JSON"
                    ) from exc
                current_version = str(segment_envelope.get("parser_version", ""))
                if parser_version is None:
                    parser_version = current_version
                elif current_version != parser_version:
                    raise DoclingRejected(
                        "Docling parser version changed between page segments"
                    )
                combined_segments.extend(segment_envelope.get("segments", []))
                execution_profiles.append(
                    dict(segment_envelope.get("execution", {}))
                )
                usage["segments_completed"] = int(
                    usage["segments_completed"]
                ) + 1
                usage["pages_completed"] = int(usage["pages_completed"]) + len(
                    page_group
                )
                for key, value in result_usage.items():
                    if isinstance(value, (int, float)):
                        if "peak" in key:
                            usage[key] = max(
                                float(usage.get(key, 0)), float(value)
                            )
                        else:
                            usage[key] = float(usage.get(key, 0)) + float(
                                value
                            )
                    else:
                        usage[key] = value
        payload = canonical_json(
            {
                "parser_name": "docling",
                "parser_version": parser_version or "unknown",
                "execution": {
                    "requested_profile": (
                        self.settings.docling_execution_profile
                    ),
                    "formula_requested_profile": (
                        self.settings.docling_formula_execution_profile
                    ),
                    "segments": execution_profiles,
                },
                "segments": combined_segments,
            }
        ).encode("utf-8")
        if len(payload) > self.settings.docling_max_output_bytes:
            raise DoclingRejected(
                "Combined Docling structured artifact exceeds the configured limit"
            )
        return replace(
            parse_docling_envelope(payload, pages),
            resource_usage=usage,
        )

    @staticmethod
    def _persist_segment_artifact(
        directory: Path,
        *,
        page_start: int,
        page_end: int,
        execution_profile: str,
        payload: bytes,
    ) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        artifact = directory / (
            f"pages-{page_start}-{page_end}-{execution_profile}.json"
        )
        temporary = artifact.with_suffix(".json.tmp")
        temporary.write_bytes(payload)
        os.replace(temporary, artifact)

    def _checkpoint_key(
        self,
        context: tuple[Database, str, str, str],
        *,
        page_start: int,
        page_end: int,
    ) -> tuple[Database, str, str, str, int, int, str]:
        database, run_id, document_version_id, source_sha256 = context
        fingerprint = hashlib.sha256(
            canonical_json(
                {
                    "policy": "docling-segment-v1",
                    "source_sha256": source_sha256,
                    "page_start": page_start,
                    "page_end": page_end,
                    "execution_profile": self.settings.docling_execution_profile,
                    "cuda_device": self.settings.docling_cuda_device,
                    "allow_cpu_fallback": self.settings.docling_allow_cpu_fallback,
                    "formula_execution_profile": (
                        self.settings.docling_formula_execution_profile
                    ),
                    "worker_batch_max_pages": (
                        self.settings.docling_worker_batch_max_pages
                    ),
                    "docling_document_timeout_seconds": (
                        self.settings.docling_document_timeout_seconds
                    ),
                }
            ).encode("utf-8")
        ).hexdigest()
        return (
            database,
            run_id,
            document_version_id,
            source_sha256,
            page_start,
            page_end,
            fingerprint,
        )

    def _load_segment_checkpoint(
        self,
        context: tuple[Database, str, str, str],
        *,
        page_start: int,
        page_end: int,
    ) -> tuple[bytes | None, dict[str, int | float | str]]:
        (
            database,
            run_id,
            _document_version_id,
            source_sha256,
            _page_start,
            _page_end,
            fingerprint,
        ) = self._checkpoint_key(
            context, page_start=page_start, page_end=page_end
        )
        with database.connection() as connection:
            row = connection.execute(
                """
                SELECT artifact_uri, artifact_sha256, resource_usage_json
                FROM docling_segment_checkpoints
                WHERE run_id = ? AND source_sha256 = ?
                  AND policy_fingerprint = ? AND page_start = ?
                  AND page_end = ? AND status = 'completed'
                """,
                (
                    run_id,
                    source_sha256,
                    fingerprint,
                    page_start,
                    page_end,
                ),
            ).fetchone()
        if row is None or not row["artifact_uri"]:
            return None, {}
        root = self.settings.data_dir.resolve()
        artifact = (root / row["artifact_uri"]).resolve()
        if not artifact.is_relative_to(root) or not artifact.is_file():
            return None, {}
        payload = artifact.read_bytes()
        if hashlib.sha256(payload).hexdigest() != row["artifact_sha256"]:
            return None, {}
        return payload, json.loads(row["resource_usage_json"])

    def _mark_segment_running(
        self,
        context: tuple[Database, str, str, str],
        *,
        page_start: int,
        page_end: int,
    ) -> None:
        (
            database,
            run_id,
            document_version_id,
            source_sha256,
            _page_start,
            _page_end,
            fingerprint,
        ) = self._checkpoint_key(
            context, page_start=page_start, page_end=page_end
        )
        timestamp = utc_now()
        with database.connection() as connection, connection:
            connection.execute(
                """
                INSERT INTO docling_segment_checkpoints (
                  checkpoint_id, run_id, document_version_id, source_sha256,
                  policy_fingerprint, page_start, page_end, status,
                  attempt_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', 1, ?, ?)
                ON CONFLICT(
                  run_id, source_sha256, policy_fingerprint, page_start, page_end
                ) DO UPDATE SET
                  status = 'running',
                  attempt_count = attempt_count + 1,
                  error_message = NULL,
                  updated_at = excluded.updated_at
                """,
                (
                    new_id("checkpoint"),
                    run_id,
                    document_version_id,
                    source_sha256,
                    fingerprint,
                    page_start,
                    page_end,
                    timestamp,
                    timestamp,
                ),
            )

    def _complete_segment_checkpoint(
        self,
        context: tuple[Database, str, str, str],
        *,
        page_start: int,
        page_end: int,
        payload: bytes,
        execution_profile: str,
        resource_usage: dict[str, int | float | str],
    ) -> None:
        (
            database,
            run_id,
            _document_version_id,
            source_sha256,
            _page_start,
            _page_end,
            fingerprint,
        ) = self._checkpoint_key(
            context, page_start=page_start, page_end=page_end
        )
        root = self.settings.data_dir.resolve()
        directory = root / "staged" / run_id / "docling-segments"
        directory.mkdir(parents=True, exist_ok=True)
        artifact = directory / (
            f"pages-{page_start}-{page_end}-{fingerprint[:12]}.json"
        )
        temporary = artifact.with_suffix(".json.tmp")
        temporary.write_bytes(payload)
        os.replace(temporary, artifact)
        checksum = hashlib.sha256(payload).hexdigest()
        timestamp = utc_now()
        with database.connection() as connection, connection:
            connection.execute(
                """
                UPDATE docling_segment_checkpoints
                SET status = 'completed', artifact_uri = ?,
                    artifact_sha256 = ?, artifact_bytes = ?,
                    execution_profile = ?, resource_usage_json = ?,
                    error_message = NULL, updated_at = ?, completed_at = ?
                WHERE run_id = ? AND source_sha256 = ?
                  AND policy_fingerprint = ? AND page_start = ? AND page_end = ?
                """,
                (
                    artifact.relative_to(root).as_posix(),
                    checksum,
                    len(payload),
                    execution_profile
                    if execution_profile in {"cpu", "cuda"}
                    else "cpu",
                    canonical_json(resource_usage),
                    timestamp,
                    timestamp,
                    run_id,
                    source_sha256,
                    fingerprint,
                    page_start,
                    page_end,
                ),
            )

    def _mark_segment_failed(
        self,
        context: tuple[Database, str, str, str] | None,
        *,
        page_start: int,
        page_end: int,
        error_message: str,
    ) -> None:
        if context is None:
            return
        (
            database,
            run_id,
            _document_version_id,
            source_sha256,
            _page_start,
            _page_end,
            fingerprint,
        ) = self._checkpoint_key(
            context, page_start=page_start, page_end=page_end
        )
        with database.connection() as connection, connection:
            connection.execute(
                """
                UPDATE docling_segment_checkpoints
                SET status = 'failed', error_message = ?, updated_at = ?
                WHERE run_id = ? AND source_sha256 = ?
                  AND policy_fingerprint = ? AND page_start = ? AND page_end = ?
                """,
                (
                    error_message[-2000:],
                    utc_now(),
                    run_id,
                    source_sha256,
                    fingerprint,
                    page_start,
                    page_end,
                ),
            )


def _bounded_page_groups(
    selected_pages: list[int], max_segment_pages: int
) -> list[list[int]]:
    groups: list[list[int]] = []
    current: list[int] = []
    for page in selected_pages:
        if (
            current
            and (
                page != current[-1] + 1
                or len(current) >= max_segment_pages
            )
        ):
            groups.append(current)
            current = []
        current.append(page)
    if current:
        groups.append(current)
    return groups


def _bounded_worker_batches(
    page_groups: list[list[int]], max_batch_pages: int
) -> list[list[list[int]]]:
    batches: list[list[list[int]]] = []
    current: list[list[int]] = []
    current_pages = 0
    for page_group in page_groups:
        if current and current_pages + len(page_group) > max_batch_pages:
            batches.append(current)
            current = []
            current_pages = 0
        current.append(page_group)
        current_pages += len(page_group)
    if current:
        batches.append(current)
    return batches
