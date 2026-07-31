from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from statistics import median
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.grobid_sidecar import SidecarError
from verified_rag.ids import new_id
from verified_rag.parser_review import insert_parser_review_item
from verified_rag.policy import stage_policy_fingerprint
from verified_rag.review_routing import (
    grobid_coordinate_review_candidates,
    production_review_items,
    review_identity_manifest,
)
from verified_rag.worker import (
    PermanentStepFailure,
    RetryableStepFailure,
    RunClaim,
    StepOutcome,
)

TEI_NAMESPACE = "http://www.tei-c.org/ns/1.0"
NS = {"tei": TEI_NAMESPACE}
COORDINATE_ELEMENTS = (
    "p",
    "s",
    "head",
    "figure",
    "formula",
    "biblStruct",
    "note",
    "title",
)
COORDINATE_SYSTEM = "pdf_units_top_left"
DEFAULT_MAX_TEI_BYTES = 128 * 1024 * 1024
PROSE_FIDELITY_POLICY = "tei-prose-fidelity-v1"
FIGURE_CONTENT_POLICY = "figure-content-v1"


def _historical_routing_profile(
    connection: sqlite3.Connection,
) -> dict[str, object]:
    rows = connection.execute(
        """
        SELECT wall_seconds, peak_memory_bytes, routed_pages
        FROM stage_telemetry
        WHERE step_name = 'I1_parse' AND status = 'completed'
          AND routed_pages IS NOT NULL AND routed_pages > 0
        ORDER BY created_at DESC LIMIT 20
        """
    ).fetchall()
    per_page = [
        float(row["wall_seconds"]) / int(row["routed_pages"])
        for row in rows
        if float(row["wall_seconds"]) > 0
    ]
    memory = [
        int(row["peak_memory_bytes"])
        for row in rows
        if row["peak_memory_bytes"] is not None
    ]
    return {
        "policy_version": "local-routing-profile-v1",
        "sample_count": len(rows),
        "median_stage_seconds_per_routed_page": (
            round(median(per_page), 6) if per_page else None
        ),
        "median_peak_memory_bytes": int(median(memory)) if memory else None,
        "advisory_only": True,
        "safety_limits_unchanged": True,
    }


class StrictParseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceBox(StrictParseModel):
    page: int = Field(gt=0)
    x: float = Field(ge=0, allow_inf_nan=False)
    y: float = Field(ge=0, allow_inf_nan=False)
    width: float = Field(gt=0, allow_inf_nan=False)
    height: float = Field(gt=0, allow_inf_nan=False)


class PageSurface(StrictParseModel):
    page: int = Field(gt=0)
    width: float = Field(gt=0, allow_inf_nan=False)
    height: float = Field(gt=0, allow_inf_nan=False)


def normalize_pixel_box(
    *,
    page: int,
    x: float,
    y: float,
    width: float,
    height: float,
    image_width: float,
    image_height: float,
    page_surface: PageSurface,
) -> SourceBox:
    """Convert a top-left pixel box to the canonical PDF-page coordinate space."""
    if page != page_surface.page:
        raise SourceAnchorFailure("Pixel box page does not match its PDF page surface")
    if image_width <= 0 or image_height <= 0:
        raise SourceAnchorFailure("Rendered page dimensions must be positive")
    try:
        box = SourceBox(
            page=page,
            x=x * page_surface.width / image_width,
            y=y * page_surface.height / image_height,
            width=width * page_surface.width / image_width,
            height=height * page_surface.height / image_height,
        )
    except ValueError as exc:
        raise SourceAnchorFailure(f"Invalid pixel source coordinates: {exc}") from exc
    _validate_box_within_surface(box, page_surface, tolerance=0.5)
    return box


def _validate_box_within_surface(
    box: SourceBox, surface: PageSurface, *, tolerance: float = 1.0
) -> None:
    if box.page != surface.page:
        raise SourceAnchorFailure(
            f"Source box page {box.page} does not match page surface {surface.page}"
        )
    if (
        box.x + box.width > surface.width + tolerance
        or box.y + box.height > surface.height + tolerance
    ):
        raise SourceAnchorFailure(
            f"Source coordinates exceed page {surface.page} dimensions"
        )


class ParsedChunk(StrictParseModel):
    ordinal: int = Field(ge=0)
    section: str | None = None
    text: str = Field(min_length=1)
    boxes: list[SourceBox]
    source_kind: Literal["text", "ocr"] = "text"
    normalized_text: str | None = None
    block_kind: Literal[
        "paragraph",
        "heading",
        "list_item",
        "abstract",
        "metadata",
        "note",
    ] = "paragraph"
    section_path: list[str] = Field(default_factory=list)
    tei_id: str | None = None
    ref_targets: list[str] = Field(default_factory=list)
    sentences: list[ParsedSentence] = Field(default_factory=list)


class ParsedSentence(StrictParseModel):
    ordinal: int = Field(ge=0)
    text: str = Field(min_length=1)
    normalized_text: str = Field(min_length=1)
    boxes: list[SourceBox] = Field(default_factory=list)
    tei_id: str | None = None
    ref_targets: list[str] = Field(default_factory=list)


class ParsedMetadata(StrictParseModel):
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    affiliations: list[str] = Field(default_factory=list)
    emails: list[str] = Field(default_factory=list)
    abstract: str | None = None
    keywords: list[str] = Field(default_factory=list)
    language: str | None = None
    identifiers: dict[str, str] = Field(default_factory=dict)
    venue: str | None = None
    published_date: str | None = None


class ParsedNote(StrictParseModel):
    ordinal: int = Field(ge=0)
    note_kind: Literal["footnote", "note"] = "note"
    text: str = Field(min_length=1)
    normalized_text: str = Field(min_length=1)
    boxes: list[SourceBox] = Field(default_factory=list)
    tei_id: str | None = None
    ref_targets: list[str] = Field(default_factory=list)


class ParsedTableCell(StrictParseModel):
    row: int = Field(ge=0)
    column: int = Field(ge=0)
    text: str = Field(min_length=1)
    role: str | None = None
    row_span: int = Field(default=1, ge=1)
    column_span: int = Field(default=1, ge=1)
    coords: list[SourceBox] = Field(default_factory=list)


class ParsedTable(StrictParseModel):
    ordinal: int = Field(ge=0)
    caption: str | None = None
    linearized_text: str | None = None
    cells: list[ParsedTableCell] = Field(default_factory=list)
    boxes: list[SourceBox]

    @model_validator(mode="after")
    def cells_have_unique_grid_origins(self) -> ParsedTable:
        origins = [(cell.row, cell.column) for cell in self.cells]
        if len(origins) != len(set(origins)):
            raise ValueError("table cells must have unique row and column origins")
        if self.cells and not (self.linearized_text or "").strip():
            raise ValueError("a structured table requires model-facing text")
        return self


class ParsedFormula(StrictParseModel):
    ordinal: int = Field(ge=0)
    latex: str | None = None
    mathml: str | None = None
    nearby_text: str | None = None
    boxes: list[SourceBox]
    confidence: float | None = Field(default=None, ge=0, le=1)
    equation_label: str | None = None
    source_text: str | None = None

    @model_validator(mode="after")
    def has_symbol_preserving_representation(self) -> ParsedFormula:
        if not (self.latex or "").strip() and not (self.mathml or "").strip():
            raise ValueError("a parsed formula requires LaTeX or MathML")
        return self


class ParsedFigureLabel(StrictParseModel):
    text: str = Field(min_length=1)
    role: str | None = None
    boxes: list[SourceBox] = Field(default_factory=list)


class ParsedFigure(StrictParseModel):
    ordinal: int = Field(ge=0)
    kind: Literal["figure", "chart"] = "figure"
    caption: str | None = None
    boxes: list[SourceBox]
    labels: list[ParsedFigureLabel] = Field(default_factory=list)
    content_text: str | None = None
    content_policy: str | None = None


class SpecialistPageSelection(StrictParseModel):
    policy_version: Literal["page-recall-v1", "region-value-v2"] = (
        "page-recall-v1"
    )
    pages: list[int]
    reasons: dict[int, list[str]]
    allowed_kinds: dict[
        int, list[Literal["table", "formula", "figure", "chart"]]
    ] = Field(default_factory=dict)

    @model_validator(mode="after")
    def pages_and_reasons_match(self) -> SpecialistPageSelection:
        if self.pages != sorted(set(self.pages)):
            raise ValueError("specialist pages must be sorted and unique")
        if set(self.pages) != set(self.reasons):
            raise ValueError("every specialist page requires routing reasons")
        if self.allowed_kinds and set(self.pages) != set(self.allowed_kinds):
            raise ValueError("every specialist page requires allowed region kinds")
        if any(
            values != sorted(set(values)) or not values
            for values in self.allowed_kinds.values()
        ):
            raise ValueError("allowed specialist region kinds must be sorted and unique")
        return self


class ParsedReference(StrictParseModel):
    ordinal: int = Field(ge=0)
    raw_text: str = Field(min_length=1)
    title: str | None = None
    doi: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = Field(default=None, ge=1000, le=9999)
    boxes: list[SourceBox] = Field(default_factory=list)
    identifiers: dict[str, str] = Field(default_factory=dict)
    venue: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    publisher: str | None = None


class ParsedDocument(StrictParseModel):
    parser_name: str
    parser_version: str
    tei_xml: bytes
    pages: list[PageSurface]
    chunks: list[ParsedChunk]
    tables: list[ParsedTable] = Field(default_factory=list)
    formulas: list[ParsedFormula] = Field(default_factory=list)
    figures: list[ParsedFigure] = Field(default_factory=list)
    references: list[ParsedReference] = Field(default_factory=list)
    metadata: ParsedMetadata = Field(default_factory=ParsedMetadata)
    notes: list[ParsedNote] = Field(default_factory=list)
    tei_feature_audit: dict[str, dict[str, int]] = Field(default_factory=dict)


class SourceAnchorFailure(PermanentStepFailure):
    code = "source_anchor_failure"


class GrobidUnavailable(RetryableStepFailure):
    code = "grobid_unavailable"


class GrobidRejected(PermanentStepFailure):
    code = "grobid_rejected"


class ParserOutputLimitExceeded(PermanentStepFailure):
    code = "parser_output_limit_exceeded"


class SpecialistRoutingFailure(PermanentStepFailure):
    code = "specialist_routing_rejected"


def _local_name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return " ".join("".join(element.itertext()).split())


def normalize_prose_text(value: str) -> str:
    """Normalize parser noise without changing meaningful prose symbols."""
    value = unicodedata.normalize("NFKC", value).replace("\u00ad", "")
    value = re.sub(
        r"(?<=[a-z])-\s*(?:\r?\n)+\s*(?=[a-z])",
        "",
        value,
    )
    value = re.sub(r"[ \t\f\v]+", " ", value)
    value = re.sub(r" *\r?\n *", "\n", value)
    return value.strip()


def _prose_text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    sentences = element.findall(".//tei:s", NS)
    if sentences:
        return " ".join(
            sentence_text
            for sentence in sentences
            if (sentence_text := _text(sentence))
        )
    return _text(element)


def _prose_source_text(element: ET.Element) -> str:
    sentences = element.findall(".//tei:s", NS)
    if sentences:
        return " ".join("".join(sentence.itertext()) for sentence in sentences)
    return "".join(element.itertext())


def _normalized_element_text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return normalize_prose_text(_prose_source_text(element))


def _xml_id(element: ET.Element) -> str | None:
    return element.attrib.get("{http://www.w3.org/XML/1998/namespace}id")


def _ref_targets(element: ET.Element) -> list[str]:
    targets = {
        token
        for ref in element.findall(".//tei:ref", NS)
        for token in (ref.attrib.get("target") or "").split()
        if token
    }
    return sorted(targets)


def _parse_boxes(value: str | None) -> list[SourceBox]:
    if not value:
        return []
    boxes: list[SourceBox] = []
    for item in value.split(";"):
        parts = [part.strip() for part in item.split(",")]
        if len(parts) != 5:
            raise SourceAnchorFailure(f"Malformed GROBID coordinate: {item!r}")
        try:
            page = int(parts[0])
            x, y, width, height = (float(part) for part in parts[1:])
            boxes.append(
                SourceBox(page=page, x=x, y=y, width=width, height=height)
            )
        except ValueError as exc:
            raise SourceAnchorFailure(f"Malformed GROBID coordinate: {item!r}") from exc
    return boxes


def _element_boxes(element: ET.Element) -> list[SourceBox]:
    values: list[str] = []
    if element.attrib.get("coords"):
        values.append(element.attrib["coords"])
    if not values:
        for descendant in element.iter():
            coords = descendant.attrib.get("coords")
            if coords:
                values.append(coords)
    boxes: list[SourceBox] = []
    seen: set[tuple[int, float, float, float, float]] = set()
    for value in values:
        for box in _parse_boxes(value):
            key = (box.page, box.x, box.y, box.width, box.height)
            if key not in seen:
                seen.add(key)
                boxes.append(box)
    return boxes


def _positive_span(element: ET.Element, attribute: str) -> int:
    try:
        return max(1, int(element.attrib.get(attribute, "1")))
    except ValueError:
        return 1


def _parse_metadata(root: ET.Element) -> ParsedMetadata:
    header = root.find("./tei:teiHeader", NS)
    if header is None:
        return ParsedMetadata()
    title = _text(header.find(".//tei:titleStmt/tei:title", NS)) or None
    author_nodes = header.findall(".//tei:titleStmt/tei:author", NS)
    author_nodes.extend(
        header.findall(".//tei:sourceDesc//tei:analytic/tei:author", NS)
    )
    authors = list(
        dict.fromkeys(
            name
            for author in author_nodes
            if (name := _metadata_author_name(author))
        )
    )
    affiliations = _unique_text(
        [
            *header.findall(".//tei:titleStmt//tei:affiliation", NS),
            *[
                affiliation
                for author in author_nodes
                for affiliation in author.findall(".//tei:affiliation", NS)
            ],
        ]
    )
    emails = _unique_text(
        email
        for author in author_nodes
        for email in author.findall(".//tei:email", NS)
    )
    abstract_node = header.find(".//tei:profileDesc/tei:abstract", NS)
    abstract = _normalized_element_text(abstract_node) or None
    keywords = _unique_text(
        header.findall(".//tei:profileDesc//tei:keywords/tei:term", NS)
    )
    language_node = header.find(".//tei:profileDesc//tei:language", NS)
    language = None
    if language_node is not None:
        language = (
            language_node.attrib.get("ident")
            or _text(language_node)
            or None
        )
    identifiers: dict[str, str] = {}
    for node in header.findall(".//tei:idno", NS):
        value = _text(node)
        if value:
            key = str(node.attrib.get("type") or "unknown").casefold()
            identifiers.setdefault(key, value)
    venue = _text(
        header.find(".//tei:sourceDesc//tei:monogr/tei:title", NS)
    ) or None
    date_node = header.find(".//tei:sourceDesc//tei:imprint/tei:date", NS)
    published_date = None
    if date_node is not None:
        published_date = (
            date_node.attrib.get("when")
            or date_node.attrib.get("date")
            or _text(date_node)
            or None
        )
    return ParsedMetadata(
        title=title,
        authors=authors,
        affiliations=affiliations,
        emails=emails,
        abstract=abstract,
        keywords=keywords,
        language=language,
        identifiers=identifiers,
        venue=venue,
        published_date=published_date,
    )


def _metadata_author_name(author: ET.Element) -> str:
    pers_name = author.find("./tei:persName", NS)
    if pers_name is None:
        return _text(author)
    parts = [
        _text(node)
        for node in pers_name.findall("./tei:forename", NS)
        + pers_name.findall("./tei:surname", NS)
        if _text(node)
    ]
    return " ".join(parts)


def _unique_text(elements: Iterable[ET.Element]) -> list[str]:
    return list(dict.fromkeys(value for item in elements if (value := _text(item))))


def _collect_front_chunks(root: ET.Element, chunks: list[ParsedChunk]) -> None:
    title = root.find(".//tei:teiHeader//tei:titleStmt/tei:title", NS)
    if title is not None and _text(title) and _element_boxes(title):
        content = _prose_text(title)
        chunks.append(
            ParsedChunk(
                ordinal=len(chunks),
                section="Document metadata",
                text=content,
                normalized_text=_normalized_element_text(title),
                boxes=_element_boxes(title),
                block_kind="metadata",
                section_path=["Document metadata"],
                tei_id=_xml_id(title),
                ref_targets=_ref_targets(title),
            )
        )
    abstract = root.find(".//tei:teiHeader//tei:profileDesc/tei:abstract", NS)
    if abstract is None:
        return
    paragraphs = abstract.findall(".//tei:p", NS) or [abstract]
    for paragraph in paragraphs:
        content = _prose_text(paragraph)
        boxes = _element_boxes(paragraph)
        if not content or not boxes:
            continue
        chunks.append(
            _parsed_chunk(
                paragraph,
                ordinal=len(chunks),
                text=content,
                block_kind="abstract",
                section_path=["Abstract"],
                boxes=boxes,
            )
        )


def _grobid_figure_labels(figure: ET.Element) -> list[ParsedFigureLabel]:
    labels: list[ParsedFigureLabel] = []
    for node in figure.iter():
        name = _local_name(node)
        if name not in {"label", "ab", "seg"}:
            continue
        text = _text(node)
        if not text:
            continue
        labels.append(
            ParsedFigureLabel(
                text=text,
                role=node.attrib.get("type") or name,
                boxes=_element_boxes(node),
            )
        )
    return _deduplicate_figure_labels(labels)


def _deduplicate_figure_labels(
    labels: list[ParsedFigureLabel],
) -> list[ParsedFigureLabel]:
    result: list[ParsedFigureLabel] = []
    seen: set[tuple[str, str | None]] = set()
    for label in labels:
        key = (label.text, label.role)
        if key in seen:
            continue
        seen.add(key)
        result.append(label)
    return result


def _join_unique(values: Iterable[str]) -> str | None:
    joined = "\n".join(dict.fromkeys(value for value in values if value))
    return joined or None


def _tei_feature_audit(
    root: ET.Element,
    *,
    chunks: list[ParsedChunk],
    notes: list[ParsedNote],
    references: list[ParsedReference],
    tables: list[ParsedTable],
    formulas: list[ParsedFormula],
    figures: list[ParsedFigure],
) -> dict[str, dict[str, int]]:
    present = {
        "titles": len(root.findall(".//tei:title", NS)),
        "authors": len(root.findall(".//tei:author", NS)),
        "affiliations": len(root.findall(".//tei:affiliation", NS)),
        "abstracts": len(root.findall(".//tei:abstract", NS)),
        "headings": len(root.findall(".//tei:head", NS)),
        "paragraphs": len(root.findall(".//tei:p", NS)),
        "sentences": len(root.findall(".//tei:s", NS)),
        "references": len(root.findall(".//tei:ref", NS)),
        "bibliography_entries": len(root.findall(".//tei:biblStruct", NS)),
        "notes": len(root.findall(".//tei:note", NS)),
        "tables": len(root.findall(".//tei:figure[@type='table']", NS)),
        "formulas": len(root.findall(".//tei:formula", NS)),
        "figures": len(
            [
                node
                for node in root.findall(".//tei:figure", NS)
                if node.attrib.get("type") != "table"
            ]
        ),
    }
    consumed = {
        "chunks": len(chunks),
        "sentences": sum(len(chunk.sentences) for chunk in chunks),
        "reference_targets": sum(len(chunk.ref_targets) for chunk in chunks),
        "bibliography_entries": len(references),
        "notes": len(notes),
        "tables": len(tables),
        "formulas": len(formulas),
        "figures": len(figures),
        "figure_labels": sum(len(figure.labels) for figure in figures),
    }
    omitted = {
        "unanchored_notes": sum(not note.boxes for note in notes),
        "unanchored_bibliography_entries": sum(
            not reference.boxes for reference in references
        ),
    }
    return {
        "present": dict(sorted(present.items())),
        "consumed": dict(sorted(consumed.items())),
        "omitted": dict(sorted(omitted.items())),
    }


def parse_grobid_tei(
    tei_xml: bytes,
    *,
    parser_version: str,
    max_bytes: int = DEFAULT_MAX_TEI_BYTES,
) -> ParsedDocument:
    if len(tei_xml) > max_bytes:
        raise ParserOutputLimitExceeded(
            f"GROBID output exceeds the configured {max_bytes}-byte limit"
        )
    upper_prefix = tei_xml[: min(len(tei_xml), 65536)].upper()
    if b"<!DOCTYPE" in upper_prefix or b"<!ENTITY" in upper_prefix:
        raise GrobidRejected("GROBID output contains a forbidden XML DTD or entity declaration")
    try:
        root = ET.fromstring(tei_xml)
    except ET.ParseError as exc:
        raise GrobidRejected(f"GROBID returned malformed TEI XML: {exc}") from exc

    pages: list[PageSurface] = []
    for surface in root.findall(".//tei:facsimile/tei:surface", NS):
        try:
            page = int(surface.attrib["n"])
            width = float(surface.attrib["lrx"]) - float(surface.attrib.get("ulx", "0"))
            height = float(surface.attrib["lry"]) - float(surface.attrib.get("uly", "0"))
            pages.append(PageSurface(page=page, width=width, height=height))
        except (KeyError, ValueError) as exc:
            raise SourceAnchorFailure("GROBID facsimile contains an invalid page surface") from exc

    metadata = _parse_metadata(root)
    chunks: list[ParsedChunk] = []
    _collect_front_chunks(root, chunks)
    body = root.find(".//tei:text/tei:body", NS)
    if body is not None:
        _collect_chunks(body, [], chunks)
    back = root.find(".//tei:text/tei:back", NS)
    if back is not None:
        _collect_chunks(back, [], chunks)

    notes: list[ParsedNote] = []
    for note in root.findall(".//tei:text//tei:note", NS):
        content = _prose_text(note)
        if not content:
            continue
        note_type = (note.attrib.get("type") or "").casefold()
        notes.append(
            ParsedNote(
                ordinal=len(notes),
                note_kind=(
                    "footnote"
                    if note_type in {"foot", "footnote"} or note.attrib.get("place") == "foot"
                    else "note"
                ),
                text=content,
                normalized_text=_normalized_element_text(note),
                boxes=_element_boxes(note),
                tei_id=_xml_id(note),
                ref_targets=_ref_targets(note),
            )
        )

    tables: list[ParsedTable] = []
    for figure in root.findall(".//tei:figure[@type='table']", NS):
        caption = _text(figure.find("./tei:figDesc", NS)) or _text(
            figure.find("./tei:head", NS)
        )
        table_node = figure.find("./tei:table", NS)
        structured_cells: list[ParsedTableCell] = []
        if table_node is not None:
            for row_index, row in enumerate(table_node.findall("./tei:row", NS)):
                for column_index, cell in enumerate(row.findall("./tei:cell", NS)):
                    value = _text(cell)
                    if value:
                        structured_cells.append(
                            ParsedTableCell(
                                row=row_index,
                                column=column_index,
                                text=value,
                                role=cell.attrib.get("role"),
                                row_span=_positive_span(cell, "rows"),
                                column_span=_positive_span(cell, "cols"),
                                coords=_element_boxes(cell),
                            )
                        )
        content = " | ".join(
            cell.text for cell in structured_cells
        ) or _text(table_node)
        tables.append(
            ParsedTable(
                ordinal=len(tables),
                caption=caption or None,
                linearized_text=content or None,
                cells=structured_cells,
                boxes=_element_boxes(figure),
            )
        )

    formulas: list[ParsedFormula] = []
    for formula in root.findall(".//tei:formula", NS):
        symbolic_text = _text(formula)
        math_node = next(
            (
                descendant
                for descendant in formula.iter()
                if _local_name(descendant) == "math"
            ),
            None,
        )
        mathml = (
            ET.tostring(math_node, encoding="unicode")
            if math_node is not None
            else None
        )
        boxes = _element_boxes(formula)
        if (symbolic_text or mathml) and boxes:
            formulas.append(
                ParsedFormula(
                    ordinal=len(formulas),
                    latex=symbolic_text or None,
                    mathml=mathml,
                    boxes=boxes,
                    equation_label=(
                        formula.attrib.get("n")
                        or _text(formula.find("./tei:label", NS))
                        or None
                    ),
                    source_text=symbolic_text or None,
                )
            )

    figures: list[ParsedFigure] = []
    for figure in root.findall(".//tei:figure", NS):
        if figure.attrib.get("type") == "table":
            continue
        boxes = _element_boxes(figure)
        if not boxes:
            continue
        caption = _text(figure.find("./tei:figDesc", NS)) or _text(
            figure.find("./tei:head", NS)
        )
        figure_type = (figure.attrib.get("type") or "").casefold()
        kind = (
            "chart"
            if figure_type in {"chart", "graph", "plot"}
            or re.search(r"\b(chart|graph|plot)\b", caption, re.IGNORECASE)
            else "figure"
        )
        labels = _grobid_figure_labels(figure)
        figures.append(
            ParsedFigure(
                ordinal=len(figures),
                kind=kind,
                caption=caption or None,
                boxes=boxes,
                labels=labels,
                content_text=_join_unique(label.text for label in labels),
                content_policy=FIGURE_CONTENT_POLICY,
            )
        )

    references: list[ParsedReference] = []
    for bibl in root.findall(".//tei:listBibl/tei:biblStruct", NS):
        raw = _text(bibl)
        if not raw:
            continue
        title_node = bibl.find(".//tei:title[@level='a']", NS)
        if title_node is None:
            title_node = bibl.find(".//tei:title", NS)
        doi_node = bibl.find(".//tei:idno[@type='DOI']", NS)
        date_node = bibl.find(".//tei:date", NS)
        year = _extract_year(date_node)
        authors = []
        for author in bibl.findall(".//tei:author", NS):
            name = _text(author)
            if name:
                authors.append(name)
        identifiers = {
            str(node.attrib.get("type") or "unknown").casefold(): value
            for node in bibl.findall(".//tei:idno", NS)
            if (value := _text(node))
        }
        venue = _text(bibl.find(".//tei:monogr/tei:title", NS)) or None
        volume = _text(bibl.find(".//tei:biblScope[@unit='volume']", NS)) or None
        issue = _text(bibl.find(".//tei:biblScope[@unit='issue']", NS)) or None
        pages_value = _text(bibl.find(".//tei:biblScope[@unit='page']", NS)) or None
        publisher = _text(bibl.find(".//tei:publisher", NS)) or None
        references.append(
            ParsedReference(
                ordinal=len(references),
                raw_text=raw,
                title=_text(title_node) or None,
                doi=_text(doi_node).lower() or None,
                authors=authors,
                year=year,
                boxes=_element_boxes(bibl),
                identifiers=identifiers,
                venue=venue,
                volume=volume,
                issue=issue,
                pages=pages_value,
                publisher=publisher,
            )
        )

    return ParsedDocument(
        parser_name="grobid",
        parser_version=parser_version.strip(),
        tei_xml=tei_xml,
        pages=sorted(pages, key=lambda item: item.page),
        chunks=chunks,
        tables=tables,
        formulas=formulas,
        figures=figures,
        references=references,
        metadata=metadata,
        notes=notes,
        tei_feature_audit=_tei_feature_audit(
            root,
            chunks=chunks,
            notes=notes,
            references=references,
            tables=tables,
            formulas=formulas,
            figures=figures,
        ),
    )


_SPECIALIST_CAPTION = re.compile(
    r"\b(?:table|figure|fig\.?|chart|graph|plot|equation|eq\.?)\s*\(?[A-Z]?\d+",
    re.IGNORECASE,
)
_MATH_SIGNAL = re.compile(
    r"[=∈∑∫√±≤≥≈]"
    r"|\b(?:p|r)\s*[<=>]\s*0?\.\d+"
    r"|\b(?:softmax|log|exp|argmax|argmin)\s*\(",
    re.IGNORECASE,
)


def select_specialist_pages(
    document: ParsedDocument,
    *,
    page_count: int,
    short_document_full_scan_pages: int,
    neighbor_pages: int,
    max_routed_pages: int,
    policy_version: Literal[
        "page-recall-v1", "region-value-v2"
    ] = "page-recall-v1",
    pdf_profile: dict[str, object] | None = None,
) -> SpecialistPageSelection:
    """Route specialist work with an auditable page and region-kind policy."""
    if policy_version == "region-value-v2":
        return _select_region_value_pages(
            document,
            page_count=page_count,
            short_document_full_scan_pages=short_document_full_scan_pages,
            max_routed_pages=max_routed_pages,
            pdf_profile=pdf_profile,
        )

    reasons: dict[int, set[str]] = {}

    def add(page: int, reason: str) -> None:
        if 1 <= page <= page_count:
            reasons.setdefault(page, set()).add(reason)

    for table in document.tables:
        for box in table.boxes:
            add(box.page, "grobid_table")
    for formula in document.formulas:
        for box in formula.boxes:
            add(box.page, "grobid_formula")
    for figure in document.figures:
        for box in figure.boxes:
            add(box.page, f"grobid_{figure.kind}")

    page_characters: Counter[int] = Counter()
    for chunk in document.chunks:
        chunk_pages = {box.page for box in chunk.boxes}
        for page in chunk_pages:
            page_characters[page] += len(chunk.text)
            if _SPECIALIST_CAPTION.search(chunk.text):
                add(page, "caption_text_signal")
            if _MATH_SIGNAL.search(chunk.text):
                add(page, "mathematical_text_signal")

    if page_count <= short_document_full_scan_pages:
        for page in range(1, page_count + 1):
            add(page, "short_document_recall_scan")
    elif page_characters:
        last_body_page = max(page_characters)
        for page in range(2, last_body_page + 1):
            if page_characters.get(page, 0) < 80:
                add(page, "sparse_grobid_body_text")

    primary_pages = sorted(reasons)
    for page in primary_pages:
        for offset in range(1, neighbor_pages + 1):
            add(page - offset, "adjacent_to_specialist_page")
            add(page + offset, "adjacent_to_specialist_page")

    pages = sorted(reasons)
    if len(pages) > max_routed_pages:
        raise SpecialistRoutingFailure(
            f"Specialist routing selected {len(pages)} pages, exceeding the configured "
            f"limit of {max_routed_pages}; increase the limit or inspect the PDF layout"
        )
    return SpecialistPageSelection(
        policy_version="page-recall-v1",
        pages=pages,
        reasons={page: sorted(reasons[page]) for page in pages},
        allowed_kinds={
            page: ["chart", "figure", "formula", "table"] for page in pages
        },
    )


def _select_region_value_pages(
    document: ParsedDocument,
    *,
    page_count: int,
    short_document_full_scan_pages: int,
    max_routed_pages: int,
    pdf_profile: dict[str, object] | None = None,
) -> SpecialistPageSelection:
    """Route only pages and object kinds where Docling can add information.

    GROBID tables and formulas remain direct targets. Figure regions already
    have a precision-preserving GROBID fallback, so Docling is invoked for them
    only when independent caption text nominates the page. Sparse prose and
    blanket neighboring pages are not sufficient specialist evidence.
    """
    reasons: dict[int, set[str]] = {}
    allowed: dict[int, set[str]] = {}
    surfaces = {surface.page: surface for surface in document.pages}

    def add(page: int, reason: str, *kinds: str) -> None:
        if not 1 <= page <= page_count:
            return
        reasons.setdefault(page, set()).add(reason)
        allowed.setdefault(page, set()).update(kinds)

    for table in document.tables:
        for box in table.boxes:
            add(box.page, "grobid_table_region", "table")
            surface = surfaces.get(box.page)
            if surface is None:
                continue
            margin = min(72.0, surface.height * 0.10)
            if box.y <= margin:
                add(box.page - 1, "table_region_crosses_upper_margin", "table")
            if box.y + box.height >= surface.height - margin:
                add(box.page + 1, "table_region_crosses_lower_margin", "table")
    for formula in document.formulas:
        for box in formula.boxes:
            add(box.page, "grobid_formula_region", "formula")

    for chunk in document.chunks:
        chunk_pages = {box.page for box in chunk.boxes}
        for page in chunk_pages:
            for match in _SPECIALIST_CAPTION.finditer(chunk.text):
                label = match.group(0).casefold()
                if label.startswith("table"):
                    add(page, "table_caption_text_region", "table")
                elif label.startswith(("equation", "eq")):
                    add(page, "equation_caption_text_region", "formula")
                else:
                    add(
                        page,
                        "figure_caption_text_region",
                        "chart",
                        "figure",
                    )
            if _MATH_SIGNAL.search(chunk.text):
                add(page, "mathematical_text_region", "formula")

    profile_pages = (
        pdf_profile.get("pages", [])
        if isinstance(pdf_profile, dict)
        else []
    )
    for signal in profile_pages:
        if not isinstance(signal, dict):
            continue
        page = int(signal.get("page") or 0)
        scan_likelihood = float(signal.get("scan_likelihood") or 0.0)
        image_coverage = float(signal.get("image_coverage") or 0.0)
        rotation = int(signal.get("rotation") or 0) % 360
        if scan_likelihood >= 0.75:
            add(
                page,
                "pdf_scan_likelihood",
                "chart",
                "figure",
                "formula",
                "table",
            )
        elif image_coverage >= 0.25:
            add(page, "pdf_image_coverage", "chart", "figure")
        if rotation:
            add(
                page,
                "pdf_page_rotation",
                "chart",
                "figure",
                "formula",
                "table",
            )

    if page_count <= short_document_full_scan_pages:
        for page in range(1, page_count + 1):
            add(
                page,
                "short_document_recall_scan",
                "chart",
                "figure",
                "formula",
                "table",
            )

    pages = sorted(reasons)
    if len(pages) > max_routed_pages:
        raise SpecialistRoutingFailure(
            f"Specialist routing selected {len(pages)} pages, exceeding the configured "
            f"limit of {max_routed_pages}; increase the limit or inspect the PDF layout"
        )
    return SpecialistPageSelection(
        policy_version="region-value-v2",
        pages=pages,
        reasons={page: sorted(reasons[page]) for page in pages},
        allowed_kinds={
            page: sorted(allowed[page])
            for page in pages
        },
    )


def _parsed_sentences(element: ET.Element) -> list[ParsedSentence]:
    result: list[ParsedSentence] = []
    for sentence in element.findall(".//tei:s", NS):
        content = _prose_text(sentence)
        if not content:
            continue
        result.append(
            ParsedSentence(
                ordinal=len(result),
                text=content,
                normalized_text=_normalized_element_text(sentence),
                boxes=_element_boxes(sentence),
                tei_id=_xml_id(sentence),
                ref_targets=_ref_targets(sentence),
            )
        )
    return result


def _parsed_chunk(
    element: ET.Element,
    *,
    ordinal: int,
    text: str,
    block_kind: Literal[
        "paragraph",
        "heading",
        "list_item",
        "abstract",
        "metadata",
        "note",
    ],
    section_path: list[str],
    boxes: list[SourceBox] | None = None,
) -> ParsedChunk:
    return ParsedChunk(
        ordinal=ordinal,
        section=section_path[-1] if section_path else None,
        text=text,
        normalized_text=_normalized_element_text(element),
        boxes=_element_boxes(element) if boxes is None else boxes,
        block_kind=block_kind,
        section_path=section_path,
        tei_id=_xml_id(element),
        ref_targets=_ref_targets(element),
        sentences=_parsed_sentences(element),
    )


def _collect_chunks(
    container: ET.Element,
    section_path: list[str],
    chunks: list[ParsedChunk],
    *,
    in_list_item: bool = False,
) -> None:
    local_path = list(section_path)
    for child in container:
        name = _local_name(child)
        if name == "head":
            heading = _prose_text(child)
            if not heading:
                continue
            if local_path:
                local_path = [*local_path[:-1], heading]
            else:
                local_path = [heading]
        elif name == "p":
            content = _prose_text(child)
            if content:
                chunks.append(
                    _parsed_chunk(
                        child,
                        ordinal=len(chunks),
                        text=content,
                        block_kind="list_item" if in_list_item else "paragraph",
                        section_path=list(local_path),
                    )
                )
        elif name in {"figure", "formula", "note"}:
            continue
        elif name == "div":
            nested_head = child.find("./tei:head", NS)
            nested_heading = _prose_text(nested_head)
            nested_path = (
                [*local_path, nested_heading] if nested_heading else list(local_path)
            )
            _collect_chunks(child, nested_path, chunks)
        elif name == "item":
            _collect_chunks(
                child,
                local_path,
                chunks,
                in_list_item=True,
            )
        else:
            _collect_chunks(
                child,
                local_path,
                chunks,
                in_list_item=in_list_item,
            )


def _extract_year(date_node: ET.Element | None) -> int | None:
    if date_node is None:
        return None
    candidate = date_node.attrib.get("when", "") + " " + _text(date_node)
    match = re.search(r"\b(1\d{3}|20\d{2})\b", candidate)
    return int(match.group(1)) if match else None


def validate_source_anchors(document: ParsedDocument, *, expected_page_count: int) -> None:
    page_numbers = [page.page for page in document.pages]
    expected_pages = list(range(1, expected_page_count + 1))
    if page_numbers != expected_pages:
        raise SourceAnchorFailure(
            f"Page map is incomplete: expected {expected_pages}, received {page_numbers}"
        )
    if not document.chunks:
        raise SourceAnchorFailure("GROBID returned no anchored body paragraphs")

    surfaces = {page.page: page for page in document.pages}
    for label, boxes in _all_anchored_items(document):
        if not boxes:
            raise SourceAnchorFailure(f"{label} has no PDF source coordinates")
        for box in boxes:
            surface = surfaces.get(box.page)
            if surface is None:
                raise SourceAnchorFailure(f"{label} points to unknown page {box.page}")
            try:
                _validate_box_within_surface(box, surface)
            except SourceAnchorFailure as exc:
                raise SourceAnchorFailure(f"{label} {exc.message}") from exc


def _all_anchored_items(
    document: ParsedDocument,
) -> Iterable[tuple[str, list[SourceBox]]]:
    for chunk in document.chunks:
        yield f"chunk {chunk.ordinal}", chunk.boxes
    for table in document.tables:
        yield f"table {table.ordinal}", table.boxes
    for formula in document.formulas:
        yield f"formula {formula.ordinal}", formula.boxes
    for figure in document.figures:
        yield f"{figure.kind} {figure.ordinal}", figure.boxes


class GrobidClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ):
        self.settings = settings
        self._transport = transport

    def parse_pdf(self, pdf_path: Path) -> ParsedDocument:
        base_url = self.settings.grobid_url.rstrip("/")
        try:
            with httpx.Client(
                timeout=self.settings.grobid_timeout_seconds,
                transport=self._transport,
            ) as client:
                version_response = client.get(f"{base_url}/api/version")
                version_response.raise_for_status()
                with pdf_path.open("rb") as source, client.stream(
                        "POST",
                        f"{base_url}/api/processFulltextDocument",
                        files={"input": (pdf_path.name, source, "application/pdf")},
                        data={
                            "segmentSentences": "1",
                            "includeRawCitations": "1",
                            "teiCoordinates": list(COORDINATE_ELEMENTS),
                        },
                    ) as response:
                    response.raise_for_status()
                    output = bytearray()
                    for chunk in response.iter_bytes():
                        output.extend(chunk)
                        if len(output) > self.settings.parser_max_output_bytes:
                            raise ParserOutputLimitExceeded(
                                "GROBID output exceeded the configured parser output limit"
                            )
        except httpx.TransportError as exc:
            raise GrobidUnavailable(
                "GROBID connection failed while loading or parsing the PDF: "
                f"{type(exc).__name__}: {exc}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code >= 500:
                raise GrobidUnavailable(
                    f"GROBID returned {exc.response.status_code}"
                ) from exc
            raise GrobidRejected(f"GROBID rejected the PDF: HTTP {exc.response.status_code}") from exc
        return parse_grobid_tei(
            bytes(output),
            parser_version=version_response.text.strip(),
            max_bytes=self.settings.parser_max_output_bytes,
        )


class GrobidRuntime(Protocol):
    def start(self) -> object: ...

    def invalidate(self) -> None: ...

    def failure_context(self) -> str | None: ...

    def stop(self, *, timeout_seconds: float = 10.0) -> None: ...


class I1ParseHandler:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        client: GrobidClient | None = None,
        layout_client: Any | None = None,
        runtime: GrobidRuntime | None = None,
    ):
        self.database = database
        self.settings = settings
        self.client = client or GrobidClient(settings)
        if layout_client is None and settings.docling_enabled:
            from verified_rag.docling import DoclingClient

            layout_client = DoclingClient(settings)
        self.layout_client = layout_client
        self.runtime = runtime

    def __call__(self, claim: RunClaim) -> StepOutcome:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT dv.pdf_path, dv.page_count, dv.pdf_profile_json,
                       dv.source_sha256,
                       p.title AS registered_title, p.doi AS registered_doi,
                       p.aliases_json AS registered_aliases_json
                FROM document_versions dv
                JOIN papers p ON p.paper_id = dv.paper_id
                WHERE dv.document_version_id = ? AND dv.paper_id = ?
                """,
                (claim.document_version_id, claim.paper_id),
            ).fetchone()
        if row is None:
            raise PermanentStepFailure("The run's document version no longer exists")
        data_root = self.settings.data_dir.resolve()
        pdf_path = (data_root / row["pdf_path"]).resolve()
        if not pdf_path.is_relative_to(data_root) or not pdf_path.is_file():
            raise PermanentStepFailure("The registered PDF path is missing or escapes the data root")

        if self.runtime is not None:
            try:
                self.runtime.start()
            except (FileNotFoundError, OSError, TimeoutError, SidecarError) as exc:
                raise GrobidUnavailable(
                    "The managed GROBID runtime could not be prepared: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
        try:
            parsed = self.client.parse_pdf(pdf_path)
        except GrobidUnavailable as exc:
            if self.runtime is not None:
                self.runtime.invalidate()
                context = self.runtime.failure_context()
                if context:
                    raise GrobidUnavailable(
                        f"{exc.message}. Managed runtime: {context}"
                    ) from exc
            raise
        finally:
            if self.runtime is not None:
                try:
                    self.runtime.stop()
                except (OSError, SidecarError):
                    # A completed parse remains valid even if optional resource
                    # release fails. The next attempt revalidates the runtime.
                    pass
        validate_source_anchors(parsed, expected_page_count=row["page_count"])
        parsed_title = (parsed.metadata.title or "").strip() or None
        parsed_doi = next(
            (
                value
                for key, value in parsed.metadata.identifiers.items()
                if key in {"doi", "digital object identifier"}
            ),
            None,
        )

        def normalized_identity(value: str | None) -> str:
            return " ".join(
                re.findall(r"\w+", (value or "").casefold(), flags=re.UNICODE)
            )

        probable_versions: list[dict[str, object]] = []
        with self.database.connection() as connection:
            for candidate in connection.execute(
                """
                SELECT p.paper_id, p.title, p.doi, dv.document_version_id,
                       dv.source_sha256
                FROM papers p
                JOIN document_versions dv ON dv.paper_id = p.paper_id
                WHERE p.paper_id <> ? AND p.status <> 'tombstoned'
                ORDER BY p.paper_id, dv.created_at
                """,
                (claim.paper_id,),
            ):
                reasons = []
                if (
                    parsed_doi
                    and candidate["doi"]
                    and parsed_doi.casefold() == str(candidate["doi"]).casefold()
                ):
                    reasons.append("doi")
                if (
                    parsed_title
                    and normalized_identity(parsed_title)
                    == normalized_identity(candidate["title"])
                ):
                    reasons.append("title")
                if reasons:
                    probable_versions.append(
                        {
                            "paper_id": candidate["paper_id"],
                            "document_version_id": candidate[
                                "document_version_id"
                            ],
                            "source_sha256": candidate["source_sha256"],
                            "reasons": reasons,
                        }
                    )
        parsed_aliases = json.loads(row["registered_aliases_json"])
        if (
            parsed_title
            and normalized_identity(parsed_title)
            != normalized_identity(row["registered_title"])
            and parsed_title not in parsed_aliases
        ):
            parsed_aliases.append(parsed_title)
        metadata_reconciliation = {
            "policy_version": "metadata-reconciliation-v1",
            "registered_title": row["registered_title"],
            "registered_doi": row["registered_doi"],
            "parsed_title_alias": parsed_title,
            "parsed_doi": parsed_doi,
            "probable_versions": probable_versions,
            "user_metadata_overwritten": False,
        }
        routing = select_specialist_pages(
            parsed,
            page_count=row["page_count"],
            short_document_full_scan_pages=(
                self.settings.docling_short_document_full_scan_pages
            ),
            neighbor_pages=self.settings.docling_neighbor_pages,
            max_routed_pages=(
                self.settings.docling_max_routed_pages
                if self.layout_client is not None
                else row["page_count"]
            ),
            policy_version=self.settings.docling_routing_policy,
            pdf_profile=json.loads(row["pdf_profile_json"]),
        )
        run_directory = self.settings.staged_run_dir / claim.run_id
        run_directory.mkdir(parents=True, exist_ok=True)
        docling_segment_directory = run_directory / "docling-segments"
        layout = None
        layout_failure: dict[str, object] | None = None
        if self.layout_client is not None and routing.pages:
            from verified_rag.docling import (
                DoclingClient,
                DoclingRejected,
                DoclingUnavailable,
            )

            try:
                if isinstance(self.layout_client, DoclingClient):
                    layout = self.layout_client.parse_pdf(
                        pdf_path,
                        parsed.pages,
                        routing.pages,
                        checkpoint_context=(
                            self.database,
                            claim.run_id,
                            claim.document_version_id,
                            row["source_sha256"],
                        ),
                        artifact_directory=docling_segment_directory,
                    )
                else:
                    layout = self.layout_client.parse_pdf(
                        pdf_path, parsed.pages, routing.pages
                    )
            except (DoclingRejected, DoclingUnavailable) as exc:
                layout_failure = {
                    "code": exc.code,
                    "message": str(exc)[:2000],
                    "degraded_to": "grobid",
                    "routed_pages": routing.pages,
                    "requires_review": True,
                }
        if layout is not None and layout.routed_pages != routing.pages:
            raise SourceAnchorFailure(
                "Docling output page ranges do not match the immutable routing decision"
            )
        if layout is not None:
            from verified_rag.docling import apply_specialist_region_routing

            layout = apply_specialist_region_routing(layout, routing)
        parse_id = new_id("parse")
        tei_path = run_directory / "document.tei.xml"
        tei_path.write_bytes(parsed.tei_xml)
        relative_tei_path = tei_path.relative_to(data_root).as_posix()
        tei_sha256 = hashlib.sha256(parsed.tei_xml).hexdigest()
        created_at = utc_now()
        structure_component_id = new_id("parser_component")
        table_component_id = new_id("parser_component")
        table_records: list[dict[str, object]] = []
        for table in parsed.tables:
            cells = [cell.model_dump() for cell in table.cells]
            structured_json = canonical_json(
                {"caption": table.caption, "cells": cells}
            )
            table_records.append(
                {
                    "table": table,
                    "cells_json": canonical_json(cells),
                    "structured_json": structured_json,
                    "structure_sha256": hashlib.sha256(
                        structured_json.encode("utf-8")
                    ).hexdigest(),
                    "source_region_id": new_id("source_region"),
                    "region_extraction_id": new_id("region_extraction"),
                }
            )
        table_component_output = canonical_json(
            [record["structured_json"] for record in table_records]
        )
        table_component_sha256 = hashlib.sha256(
            table_component_output.encode("utf-8")
        ).hexdigest()
        grobid_formula_records = [
            {
                "formula": formula,
                "structured_json": canonical_json(formula.model_dump()),
                "source_region_id": new_id("source_region"),
                "region_extraction_id": new_id("region_extraction"),
            }
            for formula in parsed.formulas
        ]
        grobid_figure_records = [
            {
                "figure": figure,
                "structured_json": canonical_json(figure.model_dump()),
                "source_region_id": new_id("source_region"),
                "region_extraction_id": new_id("region_extraction"),
            }
            for figure in parsed.figures
        ]
        layout_records: list[dict[str, object]] = []
        formula_records: list[dict[str, object]] = []
        figure_records: list[dict[str, object]] = []
        layout_components: dict[str, tuple[str, str]] = {}
        table_reconciliations: list[Any] = []
        formula_reconciliations: list[Any] = []
        conditional_selection: Any | None = None
        table_reconciliation_by_structure: dict[int, Any] = {}
        canonical_grobid_table_ordinals: dict[int, int] = {}
        canonical_specialist_table_ordinals: dict[int, int] = {}
        canonical_grobid_formula_payload_ordinals: set[int] = set()
        canonical_specialist_formula_ordinals: set[int] = set()
        canonical_grobid_figure_payload_ordinals: set[int] = set()
        canonical_specialist_figure_ordinals: set[int] = set()
        docling_json_path: Path | None = None
        markdown_path: Path | None = None
        relative_docling_path: str | None = None
        relative_markdown_path: str | None = None
        if layout is not None:
            from verified_rag.docling import (
                FORMULA_RECONCILIATION_POLICY,
                RECONCILIATION_POLICY,
                formula_tokens,
                reconcile_formulas,
                reconcile_tables,
                select_conditional_hybrid,
                table_structure,
            )

            docling_json_path = run_directory / "document.docling.json"
            markdown_path = run_directory / "document.machine.md"
            docling_json_path.write_bytes(layout.raw_json)
            markdown_path.write_text(layout.markdown, encoding="utf-8")
            relative_docling_path = docling_json_path.relative_to(data_root).as_posix()
            relative_markdown_path = markdown_path.relative_to(data_root).as_posix()
            table_reconciliations = reconcile_tables(parsed.tables, layout.tables)
            table_verdicts = {
                item.specialist_ordinal: item for item in table_reconciliations
            }
            formula_reconciliations = reconcile_formulas(
                parsed.formulas, layout.formulas
            )
            formula_verdicts = {
                item.specialist_ordinal: item for item in formula_reconciliations
            }
            conditional_selection = select_conditional_hybrid(
                structure_tables=parsed.tables,
                specialist_tables=layout.tables,
                table_reconciliations=table_reconciliations,
                structure_formulas=parsed.formulas,
                specialist_formulas=layout.formulas,
                formula_reconciliations=formula_reconciliations,
                structure_figures=parsed.figures,
                specialist_figures=layout.figures,
            )
            canonical_grobid_formula_payload_ordinals = set(
                conditional_selection.grobid_formula_ordinals
            ) | set(
                conditional_selection.formula_grobid_payload_by_specialist.values()
            )
            canonical_specialist_formula_ordinals = set(
                conditional_selection.specialist_formula_ordinals
            )
            canonical_grobid_figure_payload_ordinals = set(
                conditional_selection.grobid_figure_ordinals
            ) | set(
                conditional_selection.figure_grobid_payload_by_specialist.values()
            )
            canonical_specialist_figure_ordinals = set(
                conditional_selection.specialist_figure_ordinals
            )
            table_reconciliation_by_structure = {
                item.structure_ordinal: item
                for item in table_reconciliations
                if item.structure_ordinal is not None
            }
            replacement_by_structure = {
                item.structure_ordinal: item.specialist_ordinal
                for item in table_reconciliations
                if item.structure_ordinal is not None
                and item.details.get("recommended_payload") == "specialist"
            }
            canonical_table_sources: list[tuple[str, int]] = []
            selected_grobid = set(conditional_selection.grobid_table_ordinals)
            selected_specialist = set(
                conditional_selection.specialist_table_ordinals
            )
            grobid_table_payload_ordinals = set(
                conditional_selection.table_grobid_payload_by_specialist.values()
            )
            payload_overridden_specialist_tables = set(
                conditional_selection.table_grobid_payload_by_specialist
            )
            for table in parsed.tables:
                if (
                    table.ordinal in selected_grobid
                    or table.ordinal in grobid_table_payload_ordinals
                ):
                    canonical_table_sources.append(("grobid", table.ordinal))
                elif table.ordinal in replacement_by_structure:
                    canonical_table_sources.append(
                        ("specialist", replacement_by_structure[table.ordinal])
                    )
            already_selected = {
                ordinal
                for parser_name, ordinal in canonical_table_sources
                if parser_name == "specialist"
            }
            canonical_table_sources.extend(
                ("specialist", ordinal)
                for ordinal in sorted(
                    selected_specialist
                    - already_selected
                    - payload_overridden_specialist_tables
                )
            )
            canonical_grobid_table_ordinals = {
                source_ordinal: canonical_ordinal
                for canonical_ordinal, (parser_name, source_ordinal) in enumerate(
                    canonical_table_sources
                )
                if parser_name == "grobid"
            }
            canonical_specialist_table_ordinals = {
                source_ordinal: canonical_ordinal
                for canonical_ordinal, (parser_name, source_ordinal) in enumerate(
                    canonical_table_sources
                )
                if parser_name == "specialist"
            }
            for table in layout.tables:
                cells = [cell.model_dump() for cell in table.cells]
                structured_json = table_structure(table)
                verdict = table_verdicts[table.ordinal]
                layout_records.append(
                    {
                        "table": table,
                        "cells_json": canonical_json(cells),
                        "structured_json": structured_json,
                        "structure_sha256": hashlib.sha256(structured_json.encode()).hexdigest(),
                        "source_region_id": new_id("source_region"),
                        "region_extraction_id": new_id("region_extraction"),
                        "verdict": verdict.verdict,
                        "recommended_payload": verdict.details.get(
                            "recommended_payload"
                        ),
                    }
                )
            for formula in layout.formulas:
                structured_json = canonical_json(formula.model_dump())
                verdict = formula_verdicts[formula.ordinal]
                formula_records.append(
                    {
                        "formula": formula,
                        "structured_json": structured_json,
                        "content_sha256": hashlib.sha256(structured_json.encode()).hexdigest(),
                        "source_region_id": new_id("source_region"),
                        "region_extraction_id": new_id("region_extraction"),
                        "symbol_tokens": formula_tokens(formula),
                        "verdict": verdict.verdict,
                    }
                )
            for figure in layout.figures:
                structured_json = canonical_json(figure.model_dump())
                figure_records.append(
                    {
                        "figure": figure,
                        "structured_json": structured_json,
                        "content_sha256": hashlib.sha256(structured_json.encode()).hexdigest(),
                        "source_region_id": new_id("source_region"),
                        "region_extraction_id": new_id("region_extraction"),
                    }
                )
            layout_components = {
                "layout": (
                    new_id("parser_component"),
                    hashlib.sha256(layout.raw_json).hexdigest(),
                ),
                "table": (
                    new_id("parser_component"),
                    hashlib.sha256(
                        canonical_json([record["structured_json"] for record in layout_records]).encode()
                    ).hexdigest(),
                ),
                "formula": (
                    new_id("parser_component"),
                    hashlib.sha256(
                        canonical_json([record["structured_json"] for record in formula_records]).encode()
                    ).hexdigest(),
                ),
                "markdown": (
                    new_id("parser_component"),
                    hashlib.sha256(layout.markdown.encode("utf-8")).hexdigest(),
                ),
            }
        page_counts = Counter(
            box.page for chunk in parsed.chunks for box in chunk.boxes
        )
        markdown_cross_check: dict[str, object] | None = None
        if layout is not None:
            grobid_tokens = Counter(
                re.findall(
                    r"\w+",
                    "\n".join(chunk.text for chunk in parsed.chunks).casefold(),
                    flags=re.UNICODE,
                )
            )
            markdown_tokens = Counter(
                re.findall(r"\w+", layout.markdown.casefold(), flags=re.UNICODE)
            )
            shared = sum(
                min(count, markdown_tokens[token])
                for token, count in grobid_tokens.items()
            )
            total = sum(grobid_tokens.values())
            markdown_cross_check = {
                "policy_version": "machine-markdown-cross-check-v1",
                "authoritative": False,
                "grobid_token_recall": round(shared / total, 6) if total else None,
                "grobid_token_count": total,
                "markdown_token_count": sum(markdown_tokens.values()),
            }
        grobid_coordinate_candidates = grobid_coordinate_review_candidates(
            parsed
        )
        grobid_review_identity_manifest = review_identity_manifest(
            grobid_coordinate_candidates
        )
        parser_review_items = production_review_items(
            grobid_coordinate_candidates
        )
        if layout_failure is not None:
            parser_review_items.append(
                {
                    "object_kind": "document",
                    "object_key": "specialist-extraction",
                    "reason_code": "specialist_degraded_to_grobid",
                    "severity": "high",
                    "recommended_action": "retry_extraction",
                    "source_region_id": None,
                    "evidence": layout_failure,
                }
            )
        if probable_versions:
            parser_review_items.append(
                {
                    "object_kind": "metadata",
                    "object_key": "document-identity",
                    "reason_code": "probable_document_version_match",
                    "severity": "high",
                    "recommended_action": "confirm_metadata",
                    "source_region_id": None,
                    "evidence": {
                        "parsed_title": parsed_title,
                        "parsed_doi": parsed_doi,
                        "probable_versions": probable_versions,
                    },
                }
            )
        if layout is not None:
            formula_ambiguity_pages: set[int] = set()
            visual_ambiguity_pages: set[int] = set()
            for relationship in layout.formula_relationships:
                parser_review_items.append(
                    {
                        "object_kind": "formula",
                        "object_key": relationship.relationship_key,
                        "reason_code": (
                            "formula_split_merge_relationship_resolved"
                        ),
                        "severity": "low",
                        "queue_disposition": "telemetry",
                        "recommended_action": "inspect_relationship",
                        "source_region_id": None,
                        "evidence": {
                            **relationship.model_dump(),
                            "review_dimension": "object_detection",
                            "target_scope": "formula_relationship",
                        },
                    }
                )
            for diagnostic in layout.item_diagnostics:
                if not diagnostic.get("requires_review"):
                    continue
                parser_review_items.append(
                    {
                        "object_kind": str(diagnostic.get("kind") or "document"),
                        "object_key": (
                            f"docling-raw:{diagnostic.get('raw_ordinal', 'unknown')}"
                        ),
                        "reason_code": str(
                            diagnostic.get("reason_code")
                            or "specialist_item_quarantined"
                        ),
                        "severity": (
                            "high"
                            if diagnostic.get("status") == "quarantined"
                            else "medium"
                        ),
                        "queue_disposition": "active",
                        "recommended_action": (
                            "retry_extraction"
                            if diagnostic.get("status") == "quarantined"
                            else "correct_transcription"
                        ),
                        "source_region_id": None,
                        "evidence": {
                            **diagnostic,
                            "review_dimension": "object_detection",
                            "target_scope": "specialist_raw_object",
                        },
                    }
                )
            layout_record_by_ordinal = {
                record["table"].ordinal: record for record in layout_records
            }
            for decision in table_reconciliations:
                assessment = decision.details.get("omission_assessment", {})
                if decision.verdict != "material_conflict" and not assessment.get(
                    "review_recommended"
                ):
                    continue
                hard_veto = bool(assessment.get("hard_veto"))
                parser_review_items.append(
                    {
                        "object_kind": "table",
                        "object_key": f"specialist:{decision.specialist_ordinal}",
                        "reason_code": (
                            "table_material_omission_veto"
                            if hard_veto
                            else "table_soft_omission_or_conflict"
                        ),
                        "severity": "high" if hard_veto else "medium",
                        "queue_disposition": (
                            "active" if hard_veto else "telemetry"
                        ),
                        "recommended_action": "compare_payloads",
                        "source_region_id": layout_record_by_ordinal[
                            decision.specialist_ordinal
                        ]["source_region_id"],
                        "evidence": {
                            "review_dimension": "content_fidelity",
                            "target_scope": "canonical_object",
                            "verdict": decision.verdict,
                            "selected_payload": decision.details.get(
                                "recommended_payload"
                            ),
                            "overlap": decision.overlap,
                            "omission_assessment": assessment,
                            "boxes": [
                                box.model_dump()
                                for box in layout_record_by_ordinal[
                                    decision.specialist_ordinal
                                ]["table"].boxes
                            ],
                        },
                    }
                )
            formula_record_by_ordinal = {
                record["formula"].ordinal: record for record in formula_records
            }
            for decision in formula_reconciliations:
                if decision.verdict not in {"material_conflict", "insufficient"}:
                    continue
                formula = formula_record_by_ordinal[
                    decision.specialist_ordinal
                ]["formula"]
                formula_symbols = formula_tokens(formula)
                risk_signals = []
                if decision.structure_ordinal is None:
                    risk_signals.append(
                        "parser_disagreement_unaligned_formula"
                    )
                if formula.equation_label:
                    risk_signals.append("equation_label_present")
                if len(formula_symbols) >= 5:
                    risk_signals.append("substantive_symbol_sequence")
                if any(
                    token
                    in {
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
                    }
                    for token in formula_symbols
                ):
                    risk_signals.append("mathematical_operator_present")
                symbol_f1 = float(decision.details.get("symbol_f1") or 0.0)
                for metric, signal, minimum_symbol_f1 in (
                    (
                        "signed_number_f1",
                        "signed_number_conflict",
                        0.70,
                    ),
                    ("number_f1", "numeric_conflict", 0.70),
                    ("operator_f1", "operator_conflict", 0.75),
                ):
                    if (
                        decision.details.get(metric) not in {None, 1}
                        and symbol_f1 >= minimum_symbol_f1
                    ):
                        risk_signals.append(signal)
                critical_conflict = (
                    decision.verdict == "material_conflict"
                    and any(
                        signal in risk_signals
                        for signal in (
                            "signed_number_conflict",
                            "numeric_conflict",
                            "operator_conflict",
                        )
                    )
                )
                parser_review_items.append(
                    {
                        "object_kind": "formula",
                        "object_key": f"specialist:{decision.specialist_ordinal}",
                        "reason_code": f"formula_{decision.verdict}",
                        "severity": (
                            "critical"
                            if critical_conflict
                            else "high"
                            if (
                                decision.verdict == "material_conflict"
                                or len(risk_signals) >= 2
                            )
                            else "medium"
                        ),
                        "queue_disposition": "active",
                        "recommended_action": "correct_transcription",
                        "source_region_id": formula_record_by_ordinal[
                            decision.specialist_ordinal
                        ]["source_region_id"],
                        "evidence": {
                            "review_dimension": (
                                "object_detection"
                                if decision.verdict == "insufficient"
                                else "content_fidelity"
                            ),
                            "target_scope": "canonical_object",
                            "verdict": decision.verdict,
                            "overlap": decision.overlap,
                            "details": decision.details,
                            "risk_signals": risk_signals,
                            "boxes": [
                                box.model_dump() for box in formula.boxes
                            ],
                        },
                    }
                )
                symbol_precision = float(
                    decision.details.get("symbol_precision") or 0.0
                )
                symbol_recall = float(
                    decision.details.get("symbol_recall") or 0.0
                )
                operator_f1 = float(
                    decision.details.get("operator_f1") or 0.0
                )
                if (
                    decision.verdict == "material_conflict"
                    and decision.structure_ordinal is not None
                    and (
                        abs(symbol_precision - symbol_recall) >= 0.25
                        or operator_f1 < 0.50
                    )
                ):
                    formula_ambiguity_pages.update(
                        box.page for box in formula.boxes
                    )
                if (
                    decision.structure_ordinal is not None
                    and decision.overlap < 0.50
                ):
                    parser_review_items.append(
                        {
                            "object_kind": "formula",
                            "object_key": (
                                f"specialist:{decision.specialist_ordinal}"
                            ),
                            "reason_code": (
                                "formula_coordinate_disagreement"
                            ),
                            "severity": "high",
                            "queue_disposition": "active",
                            "recommended_action": "compare_payloads",
                            "source_region_id": formula_record_by_ordinal[
                                decision.specialist_ordinal
                            ]["source_region_id"],
                            "evidence": {
                                "review_dimension": "coordinate_fidelity",
                                "target_scope": "canonical_object",
                                "structure_ordinal": (
                                    decision.structure_ordinal
                                ),
                                "bbox_containment": decision.overlap,
                                "boxes": [
                                    box.model_dump()
                                    for box in formula.boxes
                                ],
                            },
                        }
                    )
            figure_record_by_ordinal = {
                record["figure"].ordinal: record for record in figure_records
            }
            for specialist_ordinal, structure_ordinal in (
                conditional_selection.figure_grobid_payload_by_specialist.items()
            ):
                parser_review_items.append(
                    {
                        "object_kind": figure_record_by_ordinal[
                            specialist_ordinal
                        ]["figure"].kind,
                        "object_key": f"specialist:{specialist_ordinal}",
                        "reason_code": "figure_payload_fallback",
                        "severity": "medium",
                        "queue_disposition": "active",
                        "recommended_action": "compare_payloads",
                        "source_region_id": figure_record_by_ordinal[
                            specialist_ordinal
                        ]["source_region_id"],
                        "evidence": {
                            "review_dimension": "content_fidelity",
                            "target_scope": "canonical_object",
                            "selected_payload": "structure",
                            "structure_ordinal": structure_ordinal,
                            "boxes": [
                                box.model_dump()
                                for box in figure_record_by_ordinal[
                                    specialist_ordinal
                                ]["figure"].boxes
                            ],
                        },
                    }
                )
                visual_ambiguity_pages.update(
                    box.page
                    for box in figure_record_by_ordinal[
                        specialist_ordinal
                    ]["figure"].boxes
                )
            formula_pages = {
                box.page
                for formula in layout.formulas
                for box in formula.boxes
            }
            visual_pages = {
                box.page
                for figure in layout.figures
                for box in figure.boxes
            }
            structure_formula_counts = Counter(
                page
                for formula in parsed.formulas
                for page in {box.page for box in formula.boxes}
            )
            specialist_formula_counts = Counter(
                page
                for formula in layout.formulas
                for page in {box.page for box in formula.boxes}
            )
            structure_visual_counts = Counter(
                page
                for figure in parsed.figures
                for page in {box.page for box in figure.boxes}
            )
            specialist_visual_counts = Counter(
                page
                for figure in layout.figures
                for page in {box.page for box in figure.boxes}
            )
            for page in routing.pages:
                reasons = set(routing.reasons.get(page, []))
                allowed = set(routing.allowed_kinds.get(page, []))
                if page in formula_ambiguity_pages:
                    parser_review_items.append(
                        {
                            "object_kind": "formula",
                            "object_key": f"page:{page}",
                            "reason_code": "formula_region_ambiguity",
                            "severity": "high",
                            "queue_disposition": "active",
                            "recommended_action": "confirm_selection",
                            "source_region_id": None,
                            "evidence": {
                                "review_dimension": "object_detection",
                                "target_scope": "missing_object_page",
                                "pages": [page],
                                "routing_reasons": sorted(reasons),
                                "basis": (
                                    "aligned_formula_symbol_or_operator_asymmetry"
                                ),
                            },
                        }
                    )
                if page in visual_ambiguity_pages:
                    parser_review_items.append(
                        {
                            "object_kind": "figure",
                            "object_key": f"page:{page}",
                            "reason_code": "visual_region_ambiguity",
                            "severity": "high",
                            "queue_disposition": "active",
                            "recommended_action": "confirm_selection",
                            "source_region_id": None,
                            "evidence": {
                                "review_dimension": "object_detection",
                                "target_scope": "missing_object_page",
                                "pages": [page],
                                "routing_reasons": sorted(reasons),
                                "basis": (
                                    "specialist_region_with_structure_payload_fallback"
                                ),
                            },
                        }
                    )
                formula_coverage_gap = (
                    "formula" in allowed
                    and structure_formula_counts[page]
                    > specialist_formula_counts[page]
                )
                if formula_coverage_gap:
                    parser_review_items.append(
                        {
                            "object_kind": "formula",
                            "object_key": f"page:{page}",
                            "reason_code": "formula_coverage_gap",
                            "severity": "high",
                            "queue_disposition": "active",
                            "recommended_action": "confirm_selection",
                            "source_region_id": None,
                            "evidence": {
                                "review_dimension": "object_detection",
                                "target_scope": "missing_object_page",
                                "pages": [page],
                                "routing_reasons": sorted(reasons),
                                "structure_formula_count": (
                                    structure_formula_counts[page]
                                ),
                                "specialist_formula_count": (
                                    specialist_formula_counts[page]
                                ),
                            },
                        }
                    )
                elif (
                    "formula" in allowed
                    and page not in formula_pages
                    and reasons.intersection(
                        {
                            "equation_caption_text_region",
                            "mathematical_text_region",
                            "pdf_scan_likelihood",
                        }
                    )
                ):
                    parser_review_items.append(
                        {
                            "object_kind": "formula",
                            "object_key": f"page:{page}",
                            "reason_code": "formula_candidate_absent",
                            "severity": "high",
                            "queue_disposition": "active",
                            "recommended_action": "confirm_selection",
                            "source_region_id": None,
                            "evidence": {
                                "review_dimension": "object_detection",
                                "target_scope": "missing_object_page",
                                "pages": [page],
                                "routing_reasons": sorted(reasons),
                                "specialist_formula_count": 0,
                            },
                        }
                    )
                visual_coverage_gap = (
                    bool(allowed.intersection({"figure", "chart"}))
                    and structure_visual_counts[page]
                    > specialist_visual_counts[page]
                )
                if visual_coverage_gap:
                    parser_review_items.append(
                        {
                            "object_kind": "figure",
                            "object_key": f"page:{page}",
                            "reason_code": "visual_coverage_gap",
                            "severity": "high",
                            "queue_disposition": "active",
                            "recommended_action": "confirm_selection",
                            "source_region_id": None,
                            "evidence": {
                                "review_dimension": "object_detection",
                                "target_scope": "missing_object_page",
                                "pages": [page],
                                "routing_reasons": sorted(reasons),
                                "structure_visual_count": (
                                    structure_visual_counts[page]
                                ),
                                "specialist_visual_count": (
                                    specialist_visual_counts[page]
                                ),
                            },
                        }
                    )
                elif (
                    allowed.intersection({"figure", "chart"})
                    and page not in visual_pages
                    and reasons.intersection(
                        {
                            "figure_caption_text_region",
                            "pdf_image_coverage",
                            "pdf_scan_likelihood",
                        }
                    )
                ):
                    parser_review_items.append(
                        {
                            "object_kind": "figure",
                            "object_key": f"page:{page}",
                            "reason_code": "visual_candidate_absent",
                            "severity": "medium",
                            "queue_disposition": "telemetry",
                            "recommended_action": "confirm_selection",
                            "source_region_id": None,
                            "evidence": {
                                "review_dimension": "object_detection",
                                "target_scope": "missing_object_page",
                                "pages": [page],
                                "routing_reasons": sorted(reasons),
                                "specialist_visual_count": 0,
                            },
                        }
                    )
        page_map = {
            "coordinate_system": COORDINATE_SYSTEM,
            "pages": [page.model_dump() for page in parsed.pages],
            "anchored_chunks_by_page": dict(sorted(page_counts.items())),
            "specialist_routing": routing.model_dump(),
            "prose_fidelity_policy": PROSE_FIDELITY_POLICY,
            "tei_feature_audit": parsed.tei_feature_audit,
            "machine_markdown_cross_check": markdown_cross_check,
            "review_identity_manifest": grobid_review_identity_manifest,
        }

        def persist(connection: sqlite3.Connection) -> None:
            connection.execute(
                """
                INSERT INTO document_parses (
                  parse_id, paper_id, document_version_id, run_id, parser_name,
                  parser_version, tei_path, tei_sha256, page_count, page_map_json,
                  metadata_json, status, created_at, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'staged', ?, ?)
                """,
                (
                    parse_id,
                    claim.paper_id,
                    claim.document_version_id,
                    claim.run_id,
                    parsed.parser_name,
                    parsed.parser_version,
                    relative_tei_path,
                    tei_sha256,
                    len(parsed.pages),
                    canonical_json(page_map),
                    canonical_json(
                        {
                            **parsed.metadata.model_dump(),
                            "reconciliation": metadata_reconciliation,
                        }
                    ),
                    created_at,
                    created_at,
                ),
            )
            connection.execute(
                "UPDATE papers SET aliases_json = ? WHERE paper_id = ?",
                (canonical_json(parsed_aliases), claim.paper_id),
            )
            if layout is not None:
                for artifact_kind, artifact_uri, checksum in (
                    (
                        "docling_json",
                        relative_docling_path,
                        layout_components["layout"][1],
                    ),
                    (
                        "machine_markdown",
                        relative_markdown_path,
                        layout_components["markdown"][1],
                    ),
                ):
                    connection.execute(
                        """
                        INSERT INTO run_artifacts (
                          artifact_id, run_id, artifact_kind, store_kind, artifact_uri,
                          checksum, status, metadata_json, created_at
                        ) VALUES (?, ?, ?, 'filesystem', ?, ?, 'verified', ?, ?)
                        """,
                        (
                            new_id("artifact"), claim.run_id, artifact_kind, artifact_uri,
                            checksum,
                            canonical_json(
                                {
                                    "parse_id": parse_id,
                                    "parser": layout.parser_name,
                                    "parser_version": layout.parser_version,
                                    "human_authority": False,
                                }
                            ),
                            created_at,
                        ),
                    )
            for component_id, component_role, output_sha256 in (
                (structure_component_id, "structure", tei_sha256),
                (table_component_id, "table", table_component_sha256),
            ):
                connection.execute(
                    """
                    INSERT INTO parser_components (
                      parser_component_id, parse_id, document_version_id,
                      component_role, parser_name, parser_version, config_json,
                      output_sha256, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'verified', ?)
                    """,
                    (
                        component_id,
                        parse_id,
                        claim.document_version_id,
                        component_role,
                        parsed.parser_name,
                        parsed.parser_version,
                        canonical_json(
                            {
                                "coordinate_system": COORDINATE_SYSTEM,
                                "tei_coordinates": list(COORDINATE_ELEMENTS),
                                "prose_fidelity_policy": PROSE_FIDELITY_POLICY,
                                "tei_feature_audit": parsed.tei_feature_audit,
                            }
                        ),
                        output_sha256,
                        created_at,
                    ),
                )
            if layout is not None:
                for component_role, (component_id, output_sha256) in layout_components.items():
                    connection.execute(
                        """
                        INSERT INTO parser_components (
                          parser_component_id, parse_id, document_version_id,
                          component_role, parser_name, parser_version, config_json,
                          output_sha256, status, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'verified', ?)
                        """,
                        (
                            component_id,
                            parse_id,
                            claim.document_version_id,
                            component_role,
                            layout.parser_name,
                            layout.parser_version,
                            canonical_json(
                                {
                                    "coordinate_system": COORDINATE_SYSTEM,
                                    "remote_services": False,
                                    "external_plugins": False,
                                    "table_mode": "accurate",
                                    "artifact_is_authority": False,
                                    "routed_pages": routing.pages,
                                    "routing_reasons": routing.reasons,
                                }
                            ),
                            output_sha256,
                            created_at,
                        ),
                    )
            for page in parsed.pages:
                connection.execute(
                    """
                    INSERT INTO document_pages (
                      parse_id, document_version_id, page_number, width, height,
                      anchored_chunk_count, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        parse_id,
                        claim.document_version_id,
                        page.page,
                        page.width,
                        page.height,
                        page_counts[page.page],
                        created_at,
                    ),
                )
            char_cursor = 0
            for chunk in parsed.chunks:
                char_start = char_cursor
                char_end = char_start + len(chunk.text)
                char_cursor = char_end + 2
                pages = [box.page for box in chunk.boxes]
                connection.execute(
                    """
                    INSERT INTO document_chunks (
                      chunk_id, parse_id, run_id, paper_id, document_version_id,
                      ordinal, section, text_content, page_start, page_end,
                      char_start, char_end, bbox_json, source_kind,
                      normalized_text, structure_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("chunk"),
                        parse_id,
                        claim.run_id,
                        claim.paper_id,
                        claim.document_version_id,
                        chunk.ordinal,
                        chunk.section,
                        chunk.text,
                        min(pages),
                        max(pages),
                        char_start,
                        char_end,
                        canonical_json([box.model_dump() for box in chunk.boxes]),
                        chunk.source_kind,
                        chunk.normalized_text,
                        canonical_json(
                            {
                                "policy_version": PROSE_FIDELITY_POLICY,
                                "block_kind": chunk.block_kind,
                                "section_path": chunk.section_path,
                                "tei_id": chunk.tei_id,
                                "ref_targets": chunk.ref_targets,
                                "sentences": [
                                    sentence.model_dump()
                                    for sentence in chunk.sentences
                                ],
                            }
                        ),
                        created_at,
                    ),
                )
            for note in parsed.notes:
                pages = sorted({box.page for box in note.boxes})
                connection.execute(
                    """
                    INSERT INTO document_notes (
                      note_id, parse_id, ordinal, note_kind, text_content,
                      normalized_text, page_start, page_end, bbox_json,
                      structure_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("note"),
                        parse_id,
                        note.ordinal,
                        note.note_kind,
                        note.text,
                        note.normalized_text,
                        min(pages) if pages else None,
                        max(pages) if pages else None,
                        canonical_json(
                            [box.model_dump() for box in note.boxes]
                        ),
                        canonical_json(
                            {
                                "policy_version": PROSE_FIDELITY_POLICY,
                                "tei_id": note.tei_id,
                                "ref_targets": note.ref_targets,
                            }
                        ),
                        created_at,
                    ),
                )
            for record in table_records:
                table = record["table"]
                pages = [box.page for box in table.boxes]
                bbox_json = canonical_json(
                    [box.model_dump() for box in table.boxes]
                )
                connection.execute(
                    """
                    INSERT INTO source_regions (
                      source_region_id, parse_id, document_version_id,
                      detector_component_id, region_kind, ordinal, page_start,
                      page_end, bbox_json, coordinate_system, created_at
                    ) VALUES (?, ?, ?, ?, 'table', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["source_region_id"],
                        parse_id,
                        claim.document_version_id,
                        table_component_id,
                        table.ordinal,
                        min(pages),
                        max(pages),
                        bbox_json,
                        COORDINATE_SYSTEM,
                        created_at,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO region_extractions (
                      region_extraction_id, source_region_id, parse_id,
                      document_version_id, parser_component_id, structured_json,
                      display_text, content_sha256, confidence,
                      extraction_status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, 'structured', ?)
                    """,
                    (
                        record["region_extraction_id"],
                        record["source_region_id"],
                        parse_id,
                        claim.document_version_id,
                        table_component_id,
                        record["structured_json"],
                        table.linearized_text,
                        record["structure_sha256"],
                        created_at,
                    ),
                )
                selected_grobid_tables = (
                    set(conditional_selection.grobid_table_ordinals)
                    | set(
                        conditional_selection.table_grobid_payload_by_specialist.values()
                    )
                    if conditional_selection is not None
                    else set()
                )
                if layout is None or table.ordinal in selected_grobid_tables:
                    reconciliation_status = "unreviewed"
                    if table.ordinal in table_reconciliation_by_structure:
                        reconciliation_status = table_reconciliation_by_structure[
                            table.ordinal
                        ].verdict
                    connection.execute(
                        """
                        INSERT INTO parsed_tables (
                          table_id, parse_id, document_version_id, ordinal, page_start,
                          page_end, bbox_json, caption, linearized_text, cells_json,
                          extraction_status, created_at, source_region_id,
                          structure_sha256, reconciliation_status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'structured', ?, ?, ?, ?)
                        """,
                        (
                            new_id("table"),
                            parse_id,
                            claim.document_version_id,
                            canonical_grobid_table_ordinals.get(
                                table.ordinal, table.ordinal
                            ),
                            min(pages),
                            max(pages),
                            bbox_json,
                            table.caption,
                            table.linearized_text,
                            record["cells_json"],
                            created_at,
                            record["source_region_id"],
                            record["structure_sha256"],
                            reconciliation_status,
                        ),
                    )
            for record in grobid_formula_records:
                formula = record["formula"]
                pages = [box.page for box in formula.boxes]
                bbox_json = canonical_json([box.model_dump() for box in formula.boxes])
                content_sha256 = hashlib.sha256(
                    record["structured_json"].encode()
                ).hexdigest()
                extraction_status = (
                    "structured"
                    if layout is None
                    or formula.ordinal
                    in canonical_grobid_formula_payload_ordinals
                    else "partial"
                )
                connection.execute(
                    """
                    INSERT INTO source_regions (
                      source_region_id, parse_id, document_version_id,
                      detector_component_id, region_kind, ordinal, page_start,
                      page_end, bbox_json, coordinate_system, created_at
                    ) VALUES (?, ?, ?, ?, 'formula', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["source_region_id"], parse_id, claim.document_version_id,
                        structure_component_id, formula.ordinal, min(pages), max(pages),
                        bbox_json, COORDINATE_SYSTEM, created_at,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO region_extractions (
                      region_extraction_id, source_region_id, parse_id,
                      document_version_id, parser_component_id, structured_json,
                      display_text, content_sha256, confidence,
                      extraction_status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["region_extraction_id"], record["source_region_id"], parse_id,
                        claim.document_version_id, structure_component_id,
                        record["structured_json"], formula.latex or formula.mathml,
                        content_sha256, formula.confidence, extraction_status,
                        created_at,
                    ),
                )
            for record in grobid_figure_records:
                figure = record["figure"]
                pages = [box.page for box in figure.boxes]
                bbox_json = canonical_json([box.model_dump() for box in figure.boxes])
                content_sha256 = hashlib.sha256(
                    record["structured_json"].encode()
                ).hexdigest()
                extraction_status = (
                    "structured"
                    if layout is None
                    or figure.ordinal
                    in canonical_grobid_figure_payload_ordinals
                    else "partial"
                )
                connection.execute(
                    """
                    INSERT INTO source_regions (
                      source_region_id, parse_id, document_version_id,
                      detector_component_id, region_kind, ordinal, page_start,
                      page_end, bbox_json, coordinate_system, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["source_region_id"], parse_id, claim.document_version_id,
                        structure_component_id, figure.kind, figure.ordinal,
                        min(pages), max(pages), bbox_json, COORDINATE_SYSTEM, created_at,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO region_extractions (
                      region_extraction_id, source_region_id, parse_id,
                      document_version_id, parser_component_id, structured_json,
                      display_text, content_sha256, confidence,
                      extraction_status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (
                        record["region_extraction_id"], record["source_region_id"], parse_id,
                        claim.document_version_id, structure_component_id,
                        record["structured_json"], figure.caption, content_sha256,
                        extraction_status, created_at,
                    ),
                )
            if layout is not None:
                layout_component_id = layout_components["layout"][0]
                specialist_table_component_id = layout_components["table"][0]
                formula_component_id = layout_components["formula"][0]
                for record in layout_records:
                    table = record["table"]
                    pages = [box.page for box in table.boxes]
                    bbox_json = canonical_json([box.model_dump() for box in table.boxes])
                    connection.execute(
                        """
                        INSERT INTO source_regions (
                          source_region_id, parse_id, document_version_id,
                          detector_component_id, region_kind, ordinal, page_start,
                          page_end, bbox_json, coordinate_system, created_at
                        ) VALUES (?, ?, ?, ?, 'table', ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record["source_region_id"], parse_id, claim.document_version_id,
                            layout_component_id, table.ordinal, min(pages), max(pages),
                            bbox_json, COORDINATE_SYSTEM, created_at,
                        ),
                    )
                    extraction_status = (
                        "partial"
                        if record["verdict"] == "material_conflict"
                        and record["recommended_payload"] != "specialist"
                        else "structured"
                    )
                    connection.execute(
                        """
                        INSERT INTO region_extractions (
                          region_extraction_id, source_region_id, parse_id,
                          document_version_id, parser_component_id, structured_json,
                          display_text, content_sha256, confidence,
                          extraction_status, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                        """,
                        (
                            record["region_extraction_id"], record["source_region_id"], parse_id,
                            claim.document_version_id, specialist_table_component_id,
                            record["structured_json"], table.linearized_text,
                            record["structure_sha256"], extraction_status,
                            created_at,
                        ),
                    )
                    if table.ordinal in canonical_specialist_table_ordinals:
                        connection.execute(
                            """
                            INSERT INTO parsed_tables (
                              table_id, parse_id, document_version_id, ordinal,
                              page_start, page_end, bbox_json, caption,
                              linearized_text, cells_json, extraction_status,
                              created_at, source_region_id, structure_sha256,
                              reconciliation_status
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                new_id("table"), parse_id,
                                claim.document_version_id,
                                canonical_specialist_table_ordinals[table.ordinal],
                                min(pages), max(pages), bbox_json, table.caption,
                                table.linearized_text, record["cells_json"],
                                (
                                    "failed"
                                    if record["verdict"] == "material_conflict"
                                    and record["recommended_payload"] != "specialist"
                                    else "structured"
                                ),
                                created_at, record["source_region_id"],
                                record["structure_sha256"], record["verdict"],
                            ),
                        )
                for record in formula_records:
                    formula = record["formula"]
                    pages = [box.page for box in formula.boxes]
                    bbox_json = canonical_json([box.model_dump() for box in formula.boxes])
                    extraction_status = {
                        "exact": "structured",
                        "normalized_equivalent": "structured",
                        "material_conflict": "partial",
                        "insufficient": "partial",
                    }[record["verdict"]]
                    if formula.ordinal not in canonical_specialist_formula_ordinals:
                        extraction_status = "partial"
                    if (
                        formula.ordinal
                        in conditional_selection.formula_grobid_payload_by_specialist
                    ):
                        extraction_status = "partial"
                    connection.execute(
                        """
                        INSERT INTO source_regions (
                          source_region_id, parse_id, document_version_id,
                          detector_component_id, region_kind, ordinal, page_start,
                          page_end, bbox_json, coordinate_system, created_at
                        ) VALUES (?, ?, ?, ?, 'formula', ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record["source_region_id"], parse_id, claim.document_version_id,
                            layout_component_id, formula.ordinal, min(pages), max(pages),
                            bbox_json, COORDINATE_SYSTEM, created_at,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO region_extractions (
                          region_extraction_id, source_region_id, parse_id,
                          document_version_id, parser_component_id, structured_json,
                          display_text, content_sha256, confidence,
                          extraction_status, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record["region_extraction_id"], record["source_region_id"], parse_id,
                            claim.document_version_id, formula_component_id,
                            record["structured_json"], formula.latex or formula.mathml,
                            record["content_sha256"], formula.confidence,
                            extraction_status, created_at,
                        ),
                    )
                for record in figure_records:
                    figure = record["figure"]
                    pages = [box.page for box in figure.boxes]
                    bbox_json = canonical_json([box.model_dump() for box in figure.boxes])
                    extraction_status = (
                        "structured"
                        if figure.ordinal in canonical_specialist_figure_ordinals
                        and figure.ordinal
                        not in conditional_selection.figure_grobid_payload_by_specialist
                        else "partial"
                    )
                    connection.execute(
                        """
                        INSERT INTO source_regions (
                          source_region_id, parse_id, document_version_id,
                          detector_component_id, region_kind, ordinal, page_start,
                          page_end, bbox_json, coordinate_system, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record["source_region_id"], parse_id, claim.document_version_id,
                            layout_component_id, figure.kind, figure.ordinal, min(pages),
                            max(pages), bbox_json, COORDINATE_SYSTEM, created_at,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO region_extractions (
                          region_extraction_id, source_region_id, parse_id,
                          document_version_id, parser_component_id, structured_json,
                          display_text, content_sha256, confidence,
                          extraction_status, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                        """,
                        (
                            record["region_extraction_id"], record["source_region_id"], parse_id,
                            claim.document_version_id, layout_component_id,
                            record["structured_json"], figure.caption,
                            record["content_sha256"], extraction_status,
                            created_at,
                        ),
                    )
                grobid_by_ordinal = {record["table"].ordinal: record for record in table_records}
                layout_by_ordinal = {record["table"].ordinal: record for record in layout_records}
                for decision in table_reconciliations:
                    if decision.structure_ordinal is None:
                        continue
                    left = grobid_by_ordinal[decision.structure_ordinal]
                    right = layout_by_ordinal[decision.specialist_ordinal]
                    connection.execute(
                        """
                        INSERT INTO parser_reconciliations (
                          reconciliation_id, parse_id, source_region_id,
                          left_region_extraction_id, right_region_extraction_id,
                          verdict, policy_version, details_json, decided_by, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'deterministic', ?)
                        """,
                        (
                            new_id("reconciliation"), parse_id, right["source_region_id"],
                            left["region_extraction_id"], right["region_extraction_id"],
                            decision.verdict, RECONCILIATION_POLICY,
                            canonical_json({**decision.details, "bbox_iou": decision.overlap}),
                            created_at,
                        ),
                    )
                grobid_formulas_by_ordinal = {
                    record["formula"].ordinal: record
                    for record in grobid_formula_records
                }
                layout_formulas_by_ordinal = {
                    record["formula"].ordinal: record for record in formula_records
                }
                for decision in formula_reconciliations:
                    if decision.structure_ordinal is None:
                        continue
                    left = grobid_formulas_by_ordinal[decision.structure_ordinal]
                    right = layout_formulas_by_ordinal[decision.specialist_ordinal]
                    connection.execute(
                        """
                        INSERT INTO parser_reconciliations (
                          reconciliation_id, parse_id, source_region_id,
                          left_region_extraction_id, right_region_extraction_id,
                          verdict, policy_version, details_json, decided_by, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'deterministic', ?)
                        """,
                        (
                            new_id("reconciliation"), parse_id,
                            right["source_region_id"], left["region_extraction_id"],
                            right["region_extraction_id"], decision.verdict,
                            FORMULA_RECONCILIATION_POLICY,
                            canonical_json(
                                {**decision.details, "bbox_overlap": decision.overlap}
                            ),
                            created_at,
                        ),
                    )
                for review_item in parser_review_items:
                    if review_item.get(
                        "queue_disposition", "active"
                    ) != "active":
                        continue
                    insert_parser_review_item(
                        connection,
                        run_id=claim.run_id,
                        parse_id=parse_id,
                        document_version_id=claim.document_version_id,
                        object_kind=str(review_item["object_kind"]),
                        object_key=str(review_item["object_key"]),
                        reason_code=str(review_item["reason_code"]),
                        severity=str(review_item["severity"]),
                        recommended_action=str(
                            review_item["recommended_action"]
                        ),
                        evidence=dict(review_item["evidence"]),
                        source_region_id=review_item["source_region_id"],
                        created_at=created_at,
                    )
            elif parser_review_items:
                for review_item in parser_review_items:
                    if review_item.get(
                        "queue_disposition", "active"
                    ) != "active":
                        continue
                    insert_parser_review_item(
                        connection,
                        run_id=claim.run_id,
                        parse_id=parse_id,
                        document_version_id=claim.document_version_id,
                        object_kind=str(review_item["object_kind"]),
                        object_key=str(review_item["object_key"]),
                        reason_code=str(review_item["reason_code"]),
                        severity=str(review_item["severity"]),
                        recommended_action=str(
                            review_item["recommended_action"]
                        ),
                        evidence=dict(review_item["evidence"]),
                        source_region_id=None,
                        created_at=created_at,
                    )
            for reference in parsed.references:
                connection.execute(
                    """
                    INSERT INTO parsed_references (
                      reference_id, parse_id, ordinal, raw_text, title, doi,
                      authors_json, year, bbox_json, reference_metadata_json,
                      created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("reference"),
                        parse_id,
                        reference.ordinal,
                        reference.raw_text,
                        reference.title,
                        reference.doi,
                        canonical_json(reference.authors),
                        reference.year,
                        canonical_json([box.model_dump() for box in reference.boxes])
                        if reference.boxes
                        else None,
                        canonical_json(
                            {
                                "identifiers": reference.identifiers,
                                "venue": reference.venue,
                                "volume": reference.volume,
                                "issue": reference.issue,
                                "pages": reference.pages,
                                "publisher": reference.publisher,
                            }
                        ),
                        created_at,
                    ),
                )
            connection.execute(
                """
                INSERT INTO run_artifacts (
                  artifact_id, run_id, artifact_kind, store_kind, artifact_uri,
                  checksum, status, metadata_json, created_at
                ) VALUES (?, ?, 'grobid_tei', 'filesystem', ?, ?, 'verified', ?, ?)
                """,
                (
                    new_id("artifact"),
                    claim.run_id,
                    relative_tei_path,
                    tei_sha256,
                    canonical_json({"parse_id": parse_id, "parser": parsed.parser_name}),
                    created_at,
                ),
            )

        with self.database.connection() as connection:
            parse_policy_fingerprint = stage_policy_fingerprint(
                connection,
                self.settings,
                config_version=claim.config_version,
                stage_name="I1_parse",
                policy_versions={
                    "figure_content": FIGURE_CONTENT_POLICY,
                    "formula_reconciliation": (
                        FORMULA_RECONCILIATION_POLICY
                        if layout is not None
                        else "disabled"
                    ),
                    "prose_fidelity": PROSE_FIDELITY_POLICY,
                    "routing": routing.policy_version,
                    "selection": (
                        conditional_selection.policy_version
                        if conditional_selection is not None
                        else "grobid-only"
                    ),
                    "table_reconciliation": (
                        RECONCILIATION_POLICY
                        if layout is not None
                        else "disabled"
                    ),
                },
            )
            routing_runtime_profile = _historical_routing_profile(connection)

        return StepOutcome(
            next_step="I2_extract",
            target_status="queued",
            artifact_manifest={
                "parse_id": parse_id,
                "tei_path": relative_tei_path,
                "tei_sha256": tei_sha256,
                "page_count": len(parsed.pages),
                "chunk_count": len(parsed.chunks),
                "note_count": len(parsed.notes),
                "prose_fidelity_policy": PROSE_FIDELITY_POLICY,
                "tei_feature_audit": parsed.tei_feature_audit,
                "policy_fingerprint": parse_policy_fingerprint,
                "routed_pages": routing.pages,
                "tei_bytes": len(parsed.tei_xml),
                "docling_bytes": len(layout.raw_json) if layout is not None else 0,
                "isolated_process_usage": (
                    layout.resource_usage if layout is not None else {}
                ),
                "markdown_bytes": (
                    len(layout.markdown.encode("utf-8"))
                    if layout is not None
                    else 0
                ),
                "table_count": len(parsed.tables),
                "specialist_table_count": len(layout.tables) if layout is not None else 0,
                "specialist_routed_pages": routing.pages,
                "specialist_routing_policy": routing.policy_version,
                "specialist_routing_reasons": routing.reasons,
                "specialist_routing_allowed_kinds": routing.allowed_kinds,
                "specialist_routing_runtime_profile": routing_runtime_profile,
                "specialist_routing_filter": (
                    layout.routing_filter if layout is not None else {}
                ),
                "specialist_status": (
                    "completed"
                    if layout is not None
                    else (
                        "degraded_to_grobid"
                        if layout_failure is not None
                        else "not_invoked"
                    )
                ),
                "specialist_failure": layout_failure,
                "specialist_item_diagnostics": (
                    layout.item_diagnostics if layout is not None else []
                ),
                "specialist_formula_relationships": (
                    [
                        relationship.model_dump()
                        for relationship in layout.formula_relationships
                    ]
                    if layout is not None
                    else []
                ),
                "docling_segment_directory": (
                    docling_segment_directory.relative_to(data_root).as_posix()
                    if docling_segment_directory.is_dir()
                    else None
                ),
                "conditional_selection_policy": (
                    conditional_selection.policy_version
                    if conditional_selection is not None
                    else None
                ),
                "effective_table_count": (
                    len(conditional_selection.grobid_table_ordinals)
                    + len(conditional_selection.specialist_table_ordinals)
                    if conditional_selection is not None
                    else len(parsed.tables)
                ),
                "effective_formula_count": (
                    len(conditional_selection.grobid_formula_ordinals)
                    + len(conditional_selection.specialist_formula_ordinals)
                    if conditional_selection is not None
                    else len(parsed.formulas)
                ),
                "effective_figure_count": (
                    len(conditional_selection.grobid_figure_ordinals)
                    + len(conditional_selection.specialist_figure_ordinals)
                    if conditional_selection is not None
                    else len(parsed.figures)
                ),
                "formula_count": len(layout.formulas) if layout is not None else 0,
                "figure_count": len(layout.figures) if layout is not None else 0,
                "table_conflict_count": sum(
                    decision.verdict == "material_conflict"
                    for decision in table_reconciliations
                ),
                "formula_symbol_verified_count": sum(
                    decision.verdict in {"exact", "normalized_equivalent"}
                    for decision in formula_reconciliations
                ),
                "formula_conflict_count": sum(
                    decision.verdict == "material_conflict"
                    for decision in formula_reconciliations
                ),
                "formula_unverified_count": sum(
                    decision.verdict == "insufficient"
                    for decision in formula_reconciliations
                ),
                "formula_reconciliation_policy": (
                    FORMULA_RECONCILIATION_POLICY
                    if layout is not None
                    else None
                ),
                "figure_content_policy": FIGURE_CONTENT_POLICY,
                "figure_label_count": sum(
                    len(figure.labels)
                    for figure in (
                        layout.figures if layout is not None else parsed.figures
                    )
                ),
                "docling_path": relative_docling_path,
                "machine_markdown_path": relative_markdown_path,
                "reference_count": len(parsed.references),
                "parser_review_queue_count": sum(
                    item.get("queue_disposition", "active") == "active"
                    for item in parser_review_items
                ),
                "parser_review_telemetry_count": sum(
                    item.get("queue_disposition") == "telemetry"
                    for item in parser_review_items
                ),
                "parser_review_policy": "review-aware-quality-v2",
                "review_identity_policy": (
                    grobid_review_identity_manifest["policy_version"]
                ),
                "review_identity_manifest_sha256": (
                    grobid_review_identity_manifest["manifest_sha256"]
                ),
            },
            persist=persist,
        )
