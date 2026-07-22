from __future__ import annotations

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from verified_rag.config import Settings, canonical_json
from verified_rag.isolated_process import IsolationError, IsolationTimeout, run_isolated_python
from verified_rag.parsing import (
    PageSurface,
    ParsedFigure,
    ParsedFormula,
    ParsedTable,
    ParsedTableCell,
    SourceAnchorFailure,
    SourceBox,
    _validate_box_within_surface,
)
from verified_rag.worker import PermanentStepFailure, RetryableStepFailure


RECONCILIATION_POLICY = "table-structure-v1"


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


@dataclass(frozen=True)
class TableReconciliation:
    specialist_ordinal: int
    structure_ordinal: int | None
    verdict: Literal["exact", "normalized_equivalent", "material_conflict", "insufficient"]
    overlap: float
    details: dict[str, object]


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
        for item in _required_list(segment.document, "tables"):
            table = _adapt_table(item, len(tables), surfaces, references)
            _validate_segment_boxes(table.boxes, segment)
            tables.append(table)
        for item in _required_list(segment.document, "texts"):
            if not isinstance(item, dict) or item.get("label") != "formula":
                continue
            formula = _adapt_formula(item, len(formulas), surfaces)
            _validate_segment_boxes(formula.boxes, segment)
            formulas.append(formula)
        for item in _required_list(segment.document, "pictures"):
            figure = _adapt_picture(item, len(figures), surfaces, references)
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


def _adapt_table(
    item: Any,
    ordinal: int,
    surfaces: dict[int, PageSurface],
    references: dict[str, str],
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
    caption = _referenced_text(item.get("captions"), references)
    linearized = _linearize(cells)
    return ParsedTable(
        ordinal=ordinal,
        caption=caption or None,
        linearized_text=linearized or None,
        cells=cells,
        boxes=boxes,
    )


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
    return ParsedFigure(
        ordinal=ordinal,
        kind=kind,
        caption=caption or None,
        boxes=_boxes(item.get("prov"), surfaces, label=f"picture {ordinal}"),
    )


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


def table_structure(table: ParsedTable, *, normalized: bool = False) -> str:
    def clean(value: str | None) -> str | None:
        if value is None:
            return None
        return " ".join(value.split()).casefold() if normalized else value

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
            results.append(
                TableReconciliation(specialist.ordinal, None, "insufficient", 0.0, {"reason": "no_overlapping_structure_table"})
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
        results.append(
            TableReconciliation(
                specialist.ordinal,
                structure.ordinal,
                verdict,
                overlap,
                {
                    "structure_sha256": hashlib.sha256(table_structure(structure).encode()).hexdigest(),
                    "specialist_sha256": hashlib.sha256(table_structure(specialist).encode()).hexdigest(),
                },
            )
        )
    return results


def _table_overlap(left: ParsedTable, right: ParsedTable) -> float:
    best = 0.0
    for a in left.boxes:
        for b in right.boxes:
            if a.page != b.page:
                continue
            x1, y1 = max(a.x, b.x), max(a.y, b.y)
            x2, y2 = min(a.x + a.width, b.x + b.width), min(a.y + a.height, b.y + b.height)
            intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
            union = a.width * a.height + b.width * b.height - intersection
            best = max(best, intersection / union if union else 0.0)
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
        return parse_docling_envelope(payload, pages)
