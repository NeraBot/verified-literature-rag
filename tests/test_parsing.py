from __future__ import annotations

import json
import sqlite3
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from conftest import make_pdf

from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.parsing import (
    GrobidClient,
    GrobidRejected,
    GrobidUnavailable,
    I1ParseHandler,
    PageSurface,
    ParsedFigure,
    ParserOutputLimitExceeded,
    SourceAnchorFailure,
    SourceBox,
    SpecialistRoutingFailure,
    normalize_pixel_box,
    normalize_prose_text,
    parse_grobid_tei,
    select_specialist_pages,
    validate_source_anchors,
)
from verified_rag.uploads import UploadService
from verified_rag.worker import PipelineWorker, WorkerRepository

VALID_TEI = b"""<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader><fileDesc><titleStmt><title>Example</title></titleStmt></fileDesc></teiHeader>
  <facsimile>
    <surface n="1" ulx="0" uly="0" lrx="612" lry="792"/>
  </facsimile>
  <text>
    <body>
      <div>
        <head coords="1,40,80,120,14">Methods</head>
        <p coords="1,40,110,500,40"><s coords="1,40,110,500,20">We tested the system.</s></p>
        <figure type="table" coords="1,50,200,400,120">
          <head>Table 1</head><figDesc>Primary results</figDesc>
          <table><row><cell>Accuracy</cell><cell>0.95</cell></row></table>
        </figure>
      </div>
    </body>
    <back>
      <listBibl>
        <biblStruct coords="1,40,500,500,30">
          <analytic><author><persName><forename>Ada</forename><surname>Lovelace</surname></persName></author>
          <title level="a">Prior Work</title></analytic>
          <monogr><imprint><date when="2024"/></imprint></monogr>
          <idno type="DOI">10.1000/XYZ</idno>
        </biblStruct>
      </listBibl>
    </back>
  </text>
</TEI>
"""


def grobid_transport(tei: bytes = VALID_TEI, *, status_code: int = 200):
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, text="0.9.0")
        if request.url.path == "/api/processFulltextDocument":
            body = request.read()
            assert b"segmentSentences" in body
            assert b"teiCoordinates" in body
            assert b"application/pdf" in body
            return httpx.Response(status_code, content=tei)
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def test_parse_grobid_tei_preserves_structure_and_coordinates() -> None:
    parsed = parse_grobid_tei(VALID_TEI, parser_version="0.9.0")
    validate_source_anchors(parsed, expected_page_count=1)

    assert parsed.parser_version == "0.9.0"
    assert parsed.pages[0].width == 612
    assert parsed.chunks[0].section == "Methods"
    assert parsed.chunks[0].text == "We tested the system."
    assert parsed.chunks[0].boxes[0].page == 1
    assert parsed.tables[0].caption == "Primary results"
    assert parsed.tables[0].linearized_text == "Accuracy | 0.95"
    assert parsed.references[0].title == "Prior Work"
    assert parsed.references[0].doi == "10.1000/xyz"
    assert parsed.references[0].year == 2024


def test_grobid_tei_preserves_metadata_sentences_refs_notes_and_feature_audit() -> None:
    enriched = b"""<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0"
     xmlns:mml="http://www.w3.org/1998/Math/MathML">
  <teiHeader>
    <fileDesc>
      <titleStmt>
        <title coords="1,40,20,400,20">Structured Paper</title>
        <author>Ada Lovelace</author>
        <affiliation>Analytical Engine Lab</affiliation>
      </titleStmt>
    </fileDesc>
    <profileDesc>
      <abstract><p coords="1,40,50,500,30">Line-
wrapped abstract.</p></abstract>
      <textClass><keywords><term>verification</term></keywords></textClass>
      <langUsage><language ident="en">English</language></langUsage>
    </profileDesc>
  </teiHeader>
  <facsimile>
    <surface n="1" ulx="0" uly="0" lrx="612" lry="792"/>
  </facsimile>
  <text>
    <body>
      <div>
        <head>Methods</head>
        <div>
          <head>Training</head>
          <p xml:id="p1" coords="1,40,110,500,40">
            <s xml:id="s1" coords="1,40,110,240,20">We used <ref target="#b1">prior work</ref>.</s>
            <s xml:id="s2" coords="1,280,110,260,20">Accuracy was 95%.</s>
          </p>
          <formula n="(1)" coords="1,60,180,180,24">
            <mml:math><mml:msub><mml:mi>x</mml:mi><mml:mi>i</mml:mi></mml:msub></mml:math>
          </formula>
          <figure coords="1,70,230,300,180">
            <figDesc>Figure 1. Model flow</figDesc>
            <label coords="1,90,260,80,12">Input</label>
            <label coords="1,250,260,80,12">Output</label>
          </figure>
          <note type="footnote" xml:id="n1" coords="1,40,740,500,20">
            Supplementary detail.
          </note>
        </div>
      </div>
    </body>
    <back>
      <listBibl>
        <biblStruct xml:id="b1" coords="1,40,600,500,25">
          <analytic><title level="a">Prior Work</title></analytic>
        </biblStruct>
      </listBibl>
    </back>
  </text>
</TEI>"""

    parsed = parse_grobid_tei(enriched, parser_version="0.9.0")

    assert parsed.metadata.model_dump() == {
        "title": "Structured Paper",
        "authors": ["Ada Lovelace"],
        "affiliations": ["Analytical Engine Lab"],
        "emails": [],
        "abstract": "Linewrapped abstract.",
        "keywords": ["verification"],
        "language": "en",
        "identifiers": {},
        "venue": None,
        "published_date": None,
    }
    assert parsed.chunks[0].block_kind == "metadata"
    assert parsed.chunks[1].block_kind == "abstract"
    assert parsed.chunks[1].text == "Line- wrapped abstract."
    assert parsed.chunks[1].normalized_text == "Linewrapped abstract."
    body = parsed.chunks[2]
    assert body.text == "We used prior work. Accuracy was 95%."
    assert body.section_path == ["Methods", "Training"]
    assert body.tei_id == "p1"
    assert body.ref_targets == ["#b1"]
    assert [sentence.tei_id for sentence in body.sentences] == ["s1", "s2"]
    assert parsed.notes[0].note_kind == "footnote"
    assert parsed.formulas[0].equation_label == "(1)"
    assert parsed.formulas[0].mathml is not None
    assert [label.text for label in parsed.figures[0].labels] == [
        "Input",
        "Output",
    ]
    assert parsed.tei_feature_audit["consumed"]["sentences"] == 2
    assert parsed.tei_feature_audit["consumed"]["reference_targets"] == 1


def test_grobid_metadata_uses_analytic_authors_affiliations_and_emails() -> None:
    tei = b"""<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader>
    <fileDesc>
      <titleStmt><title>Example</title></titleStmt>
      <sourceDesc>
        <biblStruct>
          <analytic>
            <author>
              <persName>
                <forename>Emily</forename>
                <forename type="middle">M</forename>
                <surname>Bender</surname>
              </persName>
              <email>ebender@example.edu</email>
              <affiliation>
                <orgName type="department">Linguistics</orgName>
                <orgName type="institution">Example University</orgName>
              </affiliation>
            </author>
          </analytic>
        </biblStruct>
      </sourceDesc>
    </fileDesc>
  </teiHeader>
  <text><body><div><p coords="1,40,80,400,20">Body.</p></div></body></text>
</TEI>"""

    parsed = parse_grobid_tei(tei, parser_version="0.9.0")

    assert parsed.metadata.authors == ["Emily M Bender"]
    assert parsed.metadata.affiliations == [
        "Linguistics Example University"
    ]
    assert parsed.metadata.emails == ["ebender@example.edu"]


def test_prose_normalization_only_repairs_layout_noise() -> None:
    assert normalize_prose_text("represen-\ntation  uses \u00adsoft hyphens") == (
        "representation uses soft hyphens"
    )
    assert normalize_prose_text("evidence-based result") == "evidence-based result"


def test_grobid_prose_preserves_spaces_between_segmented_sentences() -> None:
    tei = VALID_TEI.replace(
        b"We tested the system.</s>",
        (
            b"We tested the system.</s>"
            b'<s coords="1,40,132,500,20">It remained stable.</s>'
        ),
    )

    parsed = parse_grobid_tei(tei, parser_version="0.9.0")

    assert parsed.chunks[0].text == (
        "We tested the system. It remained stable."
    )
    assert parsed.chunks[0].normalized_text == (
        "We tested the system. It remained stable."
    )


def test_grobid_collects_anchored_appendix_content_from_tei_back() -> None:
    tei = VALID_TEI.replace(
        b"<listBibl>",
        (
            b'<div><head coords="1,40,440,300,14">Appendix A</head>'
            b'<p coords="1,40,460,500,30">Supplementary method.</p></div>'
            b"<listBibl>"
        ),
    )

    parsed = parse_grobid_tei(tei, parser_version="0.9.0")

    appendix = next(
        chunk for chunk in parsed.chunks if chunk.text == "Supplementary method."
    )
    assert appendix.section_path == ["Appendix A"]
    assert appendix.boxes[0].page == 1


def test_region_value_router_recognizes_inline_function_math() -> None:
    parsed = parse_grobid_tei(VALID_TEI, parser_version="0.9.0")
    inline_math = parsed.chunks[0].model_copy(
        update={
            "text": "We optimize log(softmax(CW T)) for classification.",
        }
    )
    routed_document = parsed.model_copy(update={"chunks": [inline_math]})

    routing = select_specialist_pages(
        routed_document,
        page_count=1,
        short_document_full_scan_pages=0,
        neighbor_pages=0,
        max_routed_pages=10,
        policy_version="region-value-v2",
    )

    assert "mathematical_text_region" in routing.reasons[1]
    assert "formula" in routing.allowed_kinds[1]


def test_grobid_flags_formula_and_chart_regions_for_specialist_routing() -> None:
    specialist_tei = VALID_TEI.replace(
        b"</div>",
        b"""
        <formula coords="1,60,350,180,24">E = mc^2</formula>
        <figure type="chart" coords="1,70,400,300,180">
          <figDesc>Graph 1. Accuracy by condition</figDesc>
        </figure>
        </div>
        """,
        1,
    )
    parsed = parse_grobid_tei(specialist_tei, parser_version="0.9.0")
    routing = select_specialist_pages(
        parsed,
        page_count=1,
        short_document_full_scan_pages=0,
        neighbor_pages=0,
        max_routed_pages=10,
    )

    assert parsed.formulas[0].latex == "E = mc^2"
    assert parsed.figures[0].kind == "chart"
    assert routing.pages == [1]
    assert routing.reasons[1] == ["grobid_chart", "grobid_formula", "grobid_table"]


def test_specialist_router_combines_text_sparse_and_neighbor_signals() -> None:
    parsed = parse_grobid_tei(VALID_TEI, parser_version="0.9.0")
    first = parsed.chunks[0].model_copy(
        update={"text": "Figure 2 reports p < 0.05."}
    )
    third = parsed.chunks[0].model_copy(
        update={
            "ordinal": 1,
            "text": "This page contains enough ordinary prose to be a body page. " * 3,
            "boxes": [SourceBox(page=3, x=40, y=100, width=500, height=40)],
        }
    )
    routed_document = parsed.model_copy(update={"chunks": [first, third]})
    routing = select_specialist_pages(
        routed_document,
        page_count=3,
        short_document_full_scan_pages=0,
        neighbor_pages=1,
        max_routed_pages=3,
    )

    assert routing.pages == [1, 2, 3]
    assert "caption_text_signal" in routing.reasons[1]
    assert "mathematical_text_signal" in routing.reasons[1]
    assert "sparse_grobid_body_text" in routing.reasons[2]
    assert "adjacent_to_specialist_page" in routing.reasons[3]

    with pytest.raises(SpecialistRoutingFailure, match="selected 3 pages"):
        select_specialist_pages(
            routed_document,
            page_count=3,
            short_document_full_scan_pages=0,
            neighbor_pages=1,
            max_routed_pages=2,
        )


def test_region_value_router_uses_object_kinds_without_blanket_neighbors() -> None:
    parsed = parse_grobid_tei(VALID_TEI, parser_version="0.9.0")
    page_two = PageSurface(page=2, width=612, height=792)
    page_three = PageSurface(page=3, width=612, height=792)
    ordinary = parsed.chunks[0].model_copy(
        update={
            "ordinal": 1,
            "text": "Ordinary prose without a specialist signal.",
            "boxes": [SourceBox(page=3, x=40, y=100, width=500, height=40)],
        }
    )
    document = parsed.model_copy(
        update={
            "pages": [*parsed.pages, page_two, page_three],
            "chunks": [ordinary],
            "figures": [
                ParsedFigure(
                    ordinal=0,
                    caption="Unnumbered image",
                    boxes=[SourceBox(page=2, x=40, y=100, width=500, height=300)],
                )
            ],
        }
    )

    routing = select_specialist_pages(
        document,
        page_count=3,
        short_document_full_scan_pages=0,
        neighbor_pages=1,
        max_routed_pages=3,
        policy_version="region-value-v2",
    )

    assert routing.policy_version == "region-value-v2"
    assert routing.pages == [1]
    assert routing.reasons == {1: ["grobid_table_region"]}
    assert routing.allowed_kinds == {1: ["table"]}


def test_source_anchor_validation_rejects_missing_coordinates() -> None:
    parsed = parse_grobid_tei(
        VALID_TEI.replace(b'<p coords="1,40,110,500,40">', b"<p>").replace(
            b'<s coords="1,40,110,500,20">', b"<s>"
        ),
        parser_version="0.9.0",
    )
    with pytest.raises(SourceAnchorFailure, match="has no PDF source coordinates"):
        validate_source_anchors(parsed, expected_page_count=1)


def test_source_anchor_validation_rejects_incomplete_page_map() -> None:
    parsed = parse_grobid_tei(VALID_TEI, parser_version="0.9.0")
    with pytest.raises(SourceAnchorFailure, match="Page map is incomplete"):
        validate_source_anchors(parsed, expected_page_count=2)


def test_pixel_coordinates_normalize_to_pdf_units() -> None:
    box = normalize_pixel_box(
        page=1,
        x=100,
        y=200,
        width=400,
        height=300,
        image_width=1200,
        image_height=1600,
        page_surface=PageSurface(page=1, width=600, height=800),
    )
    assert box.model_dump() == {
        "page": 1,
        "x": 50.0,
        "y": 100.0,
        "width": 200.0,
        "height": 150.0,
    }


def test_pixel_coordinates_reject_a_region_outside_the_page() -> None:
    with pytest.raises(SourceAnchorFailure, match="exceed page"):
        normalize_pixel_box(
            page=1,
            x=1100,
            y=0,
            width=200,
            height=100,
            image_width=1200,
            image_height=1600,
            page_surface=PageSurface(page=1, width=600, height=800),
        )


def test_tei_parser_rejects_oversized_or_dtd_output() -> None:
    with pytest.raises(ParserOutputLimitExceeded):
        parse_grobid_tei(VALID_TEI, parser_version="0.9.0", max_bytes=10)
    with pytest.raises(GrobidRejected, match="forbidden XML DTD"):
        parse_grobid_tei(
            b'<!DOCTYPE TEI [<!ENTITY bad "value">]>' + VALID_TEI,
            parser_version="0.9.0",
        )


def test_grobid_client_uses_versioned_coordinate_request(
    settings: Settings, tmp_path: Path
) -> None:
    pdf_path = tmp_path / "source.pdf"
    pdf_path.write_bytes(make_pdf())
    parsed = GrobidClient(settings, transport=grobid_transport()).parse_pdf(pdf_path)
    assert parsed.parser_version == "0.9.0"
    assert parsed.tei_xml == VALID_TEI


def test_i1_worker_persists_staged_parse_and_requeues_i2(
    database: Database, settings: Settings
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="parse success")),
        filename="paper.pdf",
        content_type="application/pdf",
        title="Parsed paper",
    )
    handler = I1ParseHandler(
        database,
        settings,
        client=GrobidClient(settings, transport=grobid_transport()),
    )
    worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="parser-worker",
        handlers={"I1_parse": handler},
    )

    claim = worker.run_once()
    assert claim is not None and claim.run_id == registration.run_id
    with database.connection() as connection:
        run = connection.execute(
            "SELECT * FROM pipeline_runs WHERE run_id = ?", (registration.run_id,)
        ).fetchone()
        parse = connection.execute(
            "SELECT * FROM document_parses WHERE run_id = ?", (registration.run_id,)
        ).fetchone()
        chunk = connection.execute(
            "SELECT * FROM document_chunks WHERE parse_id = ?", (parse["parse_id"],)
        ).fetchone()
        table_count = connection.execute(
            "SELECT count(*) FROM parsed_tables WHERE parse_id = ?", (parse["parse_id"],)
        ).fetchone()[0]
        components = connection.execute(
            """
            SELECT component_role, parser_name, parser_version, status
            FROM parser_components WHERE parse_id = ? ORDER BY component_role
            """,
            (parse["parse_id"],),
        ).fetchall()
        table_provenance = connection.execute(
            """
            SELECT pt.source_region_id, pt.structure_sha256,
                   sr.coordinate_system, re.extraction_status
            FROM parsed_tables pt
            JOIN source_regions sr ON sr.source_region_id = pt.source_region_id
            JOIN region_extractions re ON re.source_region_id = sr.source_region_id
            WHERE pt.parse_id = ?
            """,
            (parse["parse_id"],),
        ).fetchone()
        reference_count = connection.execute(
            "SELECT count(*) FROM parsed_references WHERE parse_id = ?", (parse["parse_id"],)
        ).fetchone()[0]
        document = connection.execute(
            "SELECT parser_version, page_map_json FROM document_versions WHERE document_version_id = ?",
            (registration.document_version_id,),
        ).fetchone()

    assert run["status"] == "queued"
    assert run["current_step"] == "I2_extract"
    assert parse["status"] == "staged"
    assert parse["parser_version"] == "0.9.0"
    assert not Path(parse["tei_path"]).is_absolute()
    assert (settings.data_dir.resolve() / parse["tei_path"]).read_bytes() == VALID_TEI
    assert chunk["text_content"] == "We tested the system."
    assert chunk["normalized_text"] == "We tested the system."
    assert json.loads(chunk["structure_json"]) == {
        "block_kind": "paragraph",
        "policy_version": "tei-prose-fidelity-v1",
        "ref_targets": [],
        "section_path": ["Methods"],
        "sentences": [
            {
                "boxes": [
                    {
                        "height": 20.0,
                        "page": 1,
                        "width": 500.0,
                        "x": 40.0,
                        "y": 110.0,
                    }
                ],
                "normalized_text": "We tested the system.",
                "ordinal": 0,
                "ref_targets": [],
                "tei_id": None,
                "text": "We tested the system.",
            }
        ],
        "tei_id": None,
    }
    assert json.loads(parse["metadata_json"])["title"] == "Example"
    assert chunk["page_start"] == 1
    assert table_count == 1
    assert [tuple(component) for component in components] == [
        ("structure", "grobid", "0.9.0", "verified"),
        ("table", "grobid", "0.9.0", "verified"),
    ]
    assert table_provenance["source_region_id"].startswith("sr-")
    assert len(table_provenance["structure_sha256"]) == 64
    assert table_provenance["coordinate_system"] == "pdf_units_top_left"
    assert table_provenance["extraction_status"] == "structured"
    assert reference_count == 1
    assert document["parser_version"] is None
    assert document["page_map_json"] is None

    with database.connection() as connection, pytest.raises(
        sqlite3.IntegrityError, match="immutable document parse"
    ):
        connection.execute(
            "UPDATE document_parses SET parser_version = 'changed' WHERE parse_id = ?",
            (parse["parse_id"],),
        )


def test_i1_grobid_outage_is_retryable(database: Database, settings: Settings) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="parse retry")),
        filename="retry.pdf",
        content_type="application/pdf",
        title="Retry paper",
    )
    handler = I1ParseHandler(
        database,
        settings,
        client=GrobidClient(settings, transport=grobid_transport(status_code=503)),
    )
    PipelineWorker(
        WorkerRepository(database, settings),
        owner="parser-worker",
        handlers={"I1_parse": handler},
    ).run_once()

    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, retry_count, error_code FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        assert connection.execute("SELECT count(*) FROM document_parses").fetchone()[0] == 0
    assert tuple(run) == ("retrying", 1, "grobid_unavailable")


def test_i1_grobid_protocol_disconnect_is_retryable(
    database: Database,
    settings: Settings,
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="protocol retry")),
        filename="protocol-retry.pdf",
        content_type="application/pdf",
        title="Protocol retry paper",
    )

    def disconnecting_transport(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, text="0.9.0")
        raise httpx.RemoteProtocolError(
            "Server disconnected without sending a response.",
            request=request,
        )

    client = GrobidClient(
        settings,
        transport=httpx.MockTransport(disconnecting_transport),
    )
    with pytest.raises(GrobidUnavailable, match="connection failed"):
        client.parse_pdf(settings.data_dir / registration.stored_path)

    class Runtime:
        def __init__(self) -> None:
            self.started = 0
            self.invalidated = 0
            self.stopped = 0

        def start(self) -> None:
            self.started += 1

        def invalidate(self) -> None:
            self.invalidated += 1

        def failure_context(self) -> str:
            return (
                "container_status=running; oom_killed=False; "
                "restart_count=1"
            )

        def stop(self) -> None:
            self.stopped += 1

    runtime = Runtime()
    PipelineWorker(
        WorkerRepository(database, settings),
        owner="parser-worker",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                client=client,
                runtime=runtime,
            ),
        },
    ).run_once()

    with database.connection() as connection:
        run = connection.execute(
            """
            SELECT status, retry_count, error_code, error_message
            FROM pipeline_runs WHERE run_id = ?
            """,
            (registration.run_id,),
        ).fetchone()
        parse_count = connection.execute(
            "SELECT count(*) FROM document_parses"
        ).fetchone()[0]

    assert tuple(run[:3]) == ("retrying", 1, "grobid_unavailable")
    assert "restart_count=1" in run["error_message"]
    assert parse_count == 0
    assert (runtime.started, runtime.invalidated, runtime.stopped) == (1, 1, 1)
