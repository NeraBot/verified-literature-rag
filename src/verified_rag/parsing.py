from __future__ import annotations

import hashlib
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Iterable, Literal

import httpx
from pydantic import BaseModel, Field

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id
from verified_rag.worker import (
    PermanentStepFailure,
    RetryableStepFailure,
    RunClaim,
    StepOutcome,
)


TEI_NAMESPACE = "http://www.tei-c.org/ns/1.0"
NS = {"tei": TEI_NAMESPACE}
COORDINATE_ELEMENTS = ("p", "s", "head", "figure", "biblStruct", "note", "title")


class SourceBox(BaseModel):
    page: int = Field(gt=0)
    x: float = Field(ge=0)
    y: float = Field(ge=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)


class PageSurface(BaseModel):
    page: int = Field(gt=0)
    width: float = Field(gt=0)
    height: float = Field(gt=0)


class ParsedChunk(BaseModel):
    ordinal: int = Field(ge=0)
    section: str | None = None
    text: str = Field(min_length=1)
    boxes: list[SourceBox]
    source_kind: Literal["text", "ocr"] = "text"


class ParsedTable(BaseModel):
    ordinal: int = Field(ge=0)
    caption: str | None = None
    linearized_text: str | None = None
    cells: list[dict[str, object]] = Field(default_factory=list)
    boxes: list[SourceBox]


class ParsedReference(BaseModel):
    ordinal: int = Field(ge=0)
    raw_text: str = Field(min_length=1)
    title: str | None = None
    doi: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = Field(default=None, ge=1000, le=9999)
    boxes: list[SourceBox] = Field(default_factory=list)


class ParsedDocument(BaseModel):
    parser_name: str
    parser_version: str
    tei_xml: bytes
    pages: list[PageSurface]
    chunks: list[ParsedChunk]
    tables: list[ParsedTable] = Field(default_factory=list)
    references: list[ParsedReference] = Field(default_factory=list)


class SourceAnchorFailure(PermanentStepFailure):
    code = "source_anchor_failure"


class GrobidUnavailable(RetryableStepFailure):
    code = "grobid_unavailable"


class GrobidRejected(PermanentStepFailure):
    code = "grobid_rejected"


def _local_name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return " ".join("".join(element.itertext()).split())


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


def parse_grobid_tei(tei_xml: bytes, *, parser_version: str) -> ParsedDocument:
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

    chunks: list[ParsedChunk] = []
    body = root.find(".//tei:text/tei:body", NS)
    if body is not None:
        _collect_chunks(body, None, chunks)

    tables: list[ParsedTable] = []
    for figure in root.findall(".//tei:figure[@type='table']", NS):
        caption = _text(figure.find("./tei:figDesc", NS)) or _text(
            figure.find("./tei:head", NS)
        )
        table_node = figure.find("./tei:table", NS)
        structured_cells: list[dict[str, object]] = []
        if table_node is not None:
            for row_index, row in enumerate(table_node.findall("./tei:row", NS)):
                for column_index, cell in enumerate(row.findall("./tei:cell", NS)):
                    value = _text(cell)
                    if value:
                        structured_cells.append(
                            {
                                "row": row_index,
                                "column": column_index,
                                "text": value,
                                "role": cell.attrib.get("role"),
                                "coords": [box.model_dump() for box in _element_boxes(cell)],
                            }
                        )
        content = " | ".join(
            str(cell["text"]) for cell in structured_cells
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
        references.append(
            ParsedReference(
                ordinal=len(references),
                raw_text=raw,
                title=_text(title_node) or None,
                doi=_text(doi_node).lower() or None,
                authors=authors,
                year=year,
                boxes=_element_boxes(bibl),
            )
        )

    return ParsedDocument(
        parser_name="grobid",
        parser_version=parser_version.strip(),
        tei_xml=tei_xml,
        pages=sorted(pages, key=lambda item: item.page),
        chunks=chunks,
        tables=tables,
        references=references,
    )


def _collect_chunks(
    container: ET.Element, section: str | None, chunks: list[ParsedChunk]
) -> None:
    current_section = section
    for child in container:
        name = _local_name(child)
        if name == "head":
            current_section = _text(child) or current_section
        elif name == "p":
            content = _text(child)
            if content:
                chunks.append(
                    ParsedChunk(
                        ordinal=len(chunks),
                        section=current_section,
                        text=content,
                        boxes=_element_boxes(child),
                    )
                )
        elif name == "figure":
            continue
        else:
            _collect_chunks(child, current_section, chunks)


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
            if box.x + box.width > surface.width + 1 or box.y + box.height > surface.height + 1:
                raise SourceAnchorFailure(
                    f"{label} coordinates exceed page {box.page} dimensions"
                )


def _all_anchored_items(
    document: ParsedDocument,
) -> Iterable[tuple[str, list[SourceBox]]]:
    for chunk in document.chunks:
        yield f"chunk {chunk.ordinal}", chunk.boxes
    for table in document.tables:
        yield f"table {table.ordinal}", table.boxes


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
                with pdf_path.open("rb") as source:
                    response = client.post(
                        f"{base_url}/api/processFulltextDocument",
                        files={"input": (pdf_path.name, source, "application/pdf")},
                        data={
                            "segmentSentences": "1",
                            "includeRawCitations": "1",
                            "teiCoordinates": list(COORDINATE_ELEMENTS),
                        },
                    )
                response.raise_for_status()
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise GrobidUnavailable(f"GROBID is unreachable: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code >= 500:
                raise GrobidUnavailable(
                    f"GROBID returned {exc.response.status_code}"
                ) from exc
            raise GrobidRejected(f"GROBID rejected the PDF: HTTP {exc.response.status_code}") from exc
        return parse_grobid_tei(
            response.content, parser_version=version_response.text.strip()
        )


class I1ParseHandler:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        client: GrobidClient | None = None,
    ):
        self.database = database
        self.settings = settings
        self.client = client or GrobidClient(settings)

    def __call__(self, claim: RunClaim) -> StepOutcome:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT dv.pdf_path, dv.page_count
                FROM document_versions dv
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

        parsed = self.client.parse_pdf(pdf_path)
        validate_source_anchors(parsed, expected_page_count=row["page_count"])
        parse_id = new_id("parse")
        run_directory = self.settings.staged_run_dir / claim.run_id
        run_directory.mkdir(parents=True, exist_ok=True)
        tei_path = run_directory / "document.tei.xml"
        tei_path.write_bytes(parsed.tei_xml)
        relative_tei_path = tei_path.relative_to(data_root).as_posix()
        tei_sha256 = hashlib.sha256(parsed.tei_xml).hexdigest()
        created_at = utc_now()
        page_counts = Counter(
            box.page for chunk in parsed.chunks for box in chunk.boxes
        )
        page_map = {
            "coordinate_system": "pdf_units_top_left",
            "pages": [page.model_dump() for page in parsed.pages],
            "anchored_chunks_by_page": dict(sorted(page_counts.items())),
        }

        def persist(connection: sqlite3.Connection) -> None:
            connection.execute(
                """
                INSERT INTO document_parses (
                  parse_id, paper_id, document_version_id, run_id, parser_name,
                  parser_version, tei_path, tei_sha256, page_count, page_map_json,
                  status, created_at, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'staged', ?, ?)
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
                    created_at,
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
                      char_start, char_end, bbox_json, source_kind, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        created_at,
                    ),
                )
            for table in parsed.tables:
                pages = [box.page for box in table.boxes]
                connection.execute(
                    """
                    INSERT INTO parsed_tables (
                      table_id, parse_id, document_version_id, ordinal, page_start,
                      page_end, bbox_json, caption, linearized_text, cells_json,
                      extraction_status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'structured', ?)
                    """,
                    (
                        new_id("table"),
                        parse_id,
                        claim.document_version_id,
                        table.ordinal,
                        min(pages),
                        max(pages),
                        canonical_json([box.model_dump() for box in table.boxes]),
                        table.caption,
                        table.linearized_text,
                        canonical_json(table.cells),
                        created_at,
                    ),
                )
            for reference in parsed.references:
                connection.execute(
                    """
                    INSERT INTO parsed_references (
                      reference_id, parse_id, ordinal, raw_text, title, doi,
                      authors_json, year, bbox_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

        return StepOutcome(
            next_step="I2_extract",
            target_status="queued",
            artifact_manifest={
                "parse_id": parse_id,
                "tei_path": relative_tei_path,
                "tei_sha256": tei_sha256,
                "page_count": len(parsed.pages),
                "chunk_count": len(parsed.chunks),
                "table_count": len(parsed.tables),
                "reference_count": len(parsed.references),
            },
            persist=persist,
        )
