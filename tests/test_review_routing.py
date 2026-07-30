from __future__ import annotations

from verified_rag.parsing import (
    PageSurface,
    ParsedChunk,
    ParsedDocument,
    ParsedMetadata,
    SourceBox,
)
from verified_rag.review_routing import (
    grobid_coordinate_review_candidates,
    production_review_items,
    review_identity_manifest,
)


def _box(page: int, y: float = 10) -> SourceBox:
    return SourceBox(
        page=page,
        x=10,
        y=y,
        width=100,
        height=20,
    )


def _document() -> ParsedDocument:
    return ParsedDocument(
        parser_name="grobid",
        parser_version="0.9.0",
        tei_xml=b"<TEI/>",
        pages=[
            PageSurface(page=page, width=612, height=792)
            for page in range(1, 5)
        ],
        metadata=ParsedMetadata(
            title="Example",
            authors=["Ada Lovelace"],
            affiliations=["Analytical Engine Lab"],
            emails=["ada@example.test"],
            keywords=["verification"],
        ),
        chunks=[
            ParsedChunk(
                ordinal=0,
                text="Example",
                boxes=[_box(1)],
                block_kind="metadata",
            ),
            ParsedChunk(
                ordinal=1,
                section="Introduction",
                text="Opening text continues.",
                boxes=[_box(1, 700), _box(2, 20)],
            ),
            ParsedChunk(
                ordinal=2,
                section="Methods",
                text="Footnote-bearing paragraph.",
                boxes=[_box(2, 700)],
                ref_targets=["#foot_1"],
            ),
            ParsedChunk(
                ordinal=3,
                section="Methods",
                text="Continuation after the footnote.",
                boxes=[_box(2, 740), _box(3, 20)],
            ),
            ParsedChunk(
                ordinal=4,
                section="Results",
                text="Ordinary continuation.",
                boxes=[_box(3, 740), _box(4, 20)],
            ),
        ],
        references=[],
    )


def test_grobid_coordinate_candidates_separate_active_risk_and_telemetry() -> None:
    candidates = grobid_coordinate_review_candidates(_document())
    by_key = {str(item["object_key"]): item for item in candidates}

    assert by_key["grobid-metadata:identity"]["queue_disposition"] == "active"
    assert by_key["grobid-metadata:keywords"]["queue_disposition"] == "active"
    assert by_key["grobid-chunk:1"]["queue_disposition"] == "active"
    assert by_key["grobid-chunk:3"]["queue_disposition"] == "telemetry"
    assert by_key["grobid-chunk:4"]["queue_disposition"] == "telemetry"
    span = by_key["grobid-span:2-3"]
    assert span["queue_disposition"] == "active"
    assert span["pages"] == [2, 3]
    assert span["evidence"]["footnote_targets"] == ["#foot_1"]
    assert span["review_batch_key"].endswith(
        "page-boundary:pages-2-3"
    )


def test_review_identity_manifest_and_production_adapter_are_deterministic() -> None:
    candidates = grobid_coordinate_review_candidates(_document())
    first = review_identity_manifest(candidates)
    second = review_identity_manifest(candidates)

    assert first == second
    assert first["object_count"] == len(candidates)
    assert first["active_object_count"] == 4
    assert len(first["manifest_sha256"]) == 64

    items = production_review_items(candidates)
    identity = next(
        item
        for item in items
        if item["object_key"] == "grobid-metadata:identity"
    )
    assert identity["recommended_action"] == "confirm_coordinates"
    assert identity["source_region_id"] is None
    assert identity["evidence"]["review_dimension"] == (
        "coordinate_fidelity"
    )
    assert identity["evidence"]["review_batch_key"].endswith(
        "front-matter:pages-1"
    )
