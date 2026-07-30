from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx

from verified_rag.grobid_parity import validate_grobid_packaging_parity

TEI = b"""<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader>
    <fileDesc><titleStmt><title>Parity fixture</title></titleStmt></fileDesc>
  </teiHeader>
  <facsimile>
    <surface n="1" ulx="0" uly="0" lrx="612" lry="792"/>
  </facsimile>
  <text><body><div><p coords="1,40,110,500,40">Fixture text.</p></div></body></text>
</TEI>
"""


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _fixture_paths(tmp_path: Path) -> tuple[Path, Path, Path]:
    source = tmp_path / "source"
    source.mkdir()
    pdf = source / "paper.pdf"
    pdf.write_bytes(b"%PDF parity fixture")
    gold = source / "gold.json"
    gold.write_bytes(b"[]")
    source_hash = _sha256(pdf.read_bytes())
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "status": "frozen",
                "source_authority": "original_pdf_only",
                "gold_sha256": _sha256(gold.read_bytes()),
                "gold_file": gold.name,
                "benchmark_id": "parity-fixture-v1",
                "split": "development",
                "papers": [
                    {
                        "paper_id": "fixture",
                        "source_file": pdf.name,
                        "sha256": source_hash,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    baseline = tmp_path / "baseline"
    output = (
        baseline
        / f"case-01-fixture-{source_hash[:12]}"
        / "repeat-1"
        / "document.grobid.tei.xml"
    )
    output.parent.mkdir(parents=True)
    output.write_bytes(TEI)
    return manifest, source, baseline


def _transport(*, processing_status: int = 200) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(
                200,
                json={"version": "0.9.0", "revision": "0.9.0"},
            )
        if request.url.path == "/api/processFulltextDocument":
            body = request.read()
            assert b"segmentSentences" in body
            assert b"teiCoordinates" in body
            return httpx.Response(processing_status, content=TEI)
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def test_packaging_parity_passes_exact_application_payload(tmp_path: Path) -> None:
    manifest, source, baseline = _fixture_paths(tmp_path)

    report = validate_grobid_packaging_parity(
        manifest_path=manifest,
        source_directory=source,
        baseline_run=baseline,
        candidate_url="http://127.0.0.1:8070",
        transport=_transport(),
    )

    assert report["status"] == "passed"
    assert report["benchmark"]["completed_paper_count"] == 1
    assert report["gates"]["canonical_tei_exact"] is True
    assert report["gates"]["application_payload_exact"] is True
    assert report["gates"]["off_device_requests"] == 0


def test_packaging_parity_records_processing_failure(tmp_path: Path) -> None:
    manifest, source, baseline = _fixture_paths(tmp_path)

    report = validate_grobid_packaging_parity(
        manifest_path=manifest,
        source_directory=source,
        baseline_run=baseline,
        candidate_url="http://127.0.0.1:8070",
        transport=_transport(processing_status=500),
    )

    assert report["status"] == "failed"
    assert report["benchmark"]["attempted_paper_count"] == 1
    assert report["benchmark"]["completed_paper_count"] == 0
    assert report["papers"][0]["request_failure"]["http_status"] == 500
