from __future__ import annotations

import hashlib
import json
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx

from verified_rag.config import canonical_json
from verified_rag.grobid_sidecar import (
    EXPECTED_GROBID_REVISION,
    EXPECTED_GROBID_VERSION,
)
from verified_rag.parsing import COORDINATE_ELEMENTS, ParsedDocument, parse_grobid_tei

PARITY_REPORT_FORMAT = "verified-rag-grobid-packaging-parity-v1"


class GrobidParityError(RuntimeError):
    """Raised when packaging parity cannot be evaluated safely."""


def _sha256_bytes(payload: bytes | str) -> str:
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _canonical_tei(payload: bytes) -> bytes:
    canonical = ET.canonicalize(
        xml_data=payload.decode("utf-8"),
        strip_text=False,
        with_comments=False,
    )
    return canonical.encode("utf-8")


def _application_payload(document: ParsedDocument) -> bytes:
    payload = document.model_dump(
        mode="json",
        exclude={"tei_xml", "parser_version"},
    )
    return canonical_json(payload).encode("utf-8")


def _document_counts(document: ParsedDocument) -> dict[str, int]:
    return {
        "pages": len(document.pages),
        "chunks": len(document.chunks),
        "tables": len(document.tables),
        "formulas": len(document.formulas),
        "figures": len(document.figures),
        "references": len(document.references),
        "notes": len(document.notes),
    }


def _version_contract(
    client: httpx.Client,
    base_url: str,
) -> tuple[str, str]:
    response = client.get(f"{base_url.rstrip('/')}/api/version")
    response.raise_for_status()
    try:
        payload = response.json()
    except json.JSONDecodeError as exc:
        raise GrobidParityError("GROBID returned invalid version JSON.") from exc
    if not isinstance(payload, dict):
        raise GrobidParityError("GROBID returned an invalid version payload.")
    return (
        str(payload.get("version", "")).strip(),
        str(payload.get("revision", "")).strip(),
    )


def _request_tei(
    client: httpx.Client,
    base_url: str,
    pdf_path: Path,
) -> bytes:
    with pdf_path.open("rb") as source:
        response = client.post(
            f"{base_url.rstrip('/')}/api/processFulltextDocument",
            files={"input": (pdf_path.name, source, "application/pdf")},
            data={
                "segmentSentences": "1",
                "includeRawCitations": "1",
                "teiCoordinates": list(COORDINATE_ELEMENTS),
            },
        )
    response.raise_for_status()
    return response.content


def _request_failure(exc: Exception) -> dict[str, Any]:
    failure: dict[str, Any] = {
        "type": type(exc).__name__,
        "message": str(exc)[:1000],
    }
    if isinstance(exc, httpx.HTTPStatusError):
        failure["http_status"] = exc.response.status_code
        failure["response_excerpt"] = exc.response.text[:1000]
    return failure


def _baseline_tei_path(
    baseline_run: Path,
    paper_id: str,
    source_sha256: str,
) -> Path:
    candidates = list(
        baseline_run.glob(
            f"case-*-{paper_id}-{source_sha256[:12]}/repeat-1/"
            "document.grobid.tei.xml"
        )
    )
    if len(candidates) != 1:
        raise GrobidParityError(
            "Expected exactly one baseline TEI for "
            f"{paper_id}, found {len(candidates)}."
        )
    return candidates[0]


def validate_grobid_packaging_parity(
    *,
    manifest_path: Path,
    source_directory: Path,
    baseline_run: Path,
    candidate_url: str,
    timeout_seconds: float = 300.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("status") != "frozen":
        raise GrobidParityError("The parser benchmark manifest is not frozen.")
    if manifest.get("source_authority") != "original_pdf_only":
        raise GrobidParityError("The parser manifest source authority is invalid.")

    expected_gold_hash = str(manifest.get("gold_sha256", "")).lower()
    gold_path = source_directory / str(manifest.get("gold_file", ""))
    actual_gold_hash = _sha256_file(gold_path)
    gold_valid = actual_gold_hash == expected_gold_hash
    started = time.perf_counter()
    paper_results: list[dict[str, Any]] = []

    with httpx.Client(timeout=timeout_seconds, transport=transport) as client:
        version, revision = _version_contract(client, candidate_url)
        version_valid = version == EXPECTED_GROBID_VERSION
        revision_valid = revision == EXPECTED_GROBID_REVISION

        for paper in manifest.get("papers", []):
            paper_id = str(paper["paper_id"])
            expected_source_hash = str(paper["sha256"]).lower()
            pdf_path = source_directory / str(paper["source_file"])
            actual_source_hash = _sha256_file(pdf_path)
            source_valid = actual_source_hash == expected_source_hash
            baseline_path = _baseline_tei_path(
                baseline_run,
                paper_id,
                expected_source_hash,
            )
            baseline_tei = baseline_path.read_bytes()
            request_started = time.perf_counter()
            try:
                candidate_tei = _request_tei(client, candidate_url, pdf_path)
            except (httpx.HTTPError, OSError) as exc:
                paper_results.append(
                    {
                        "paper_id": paper_id,
                        "source_file": pdf_path.name,
                        "source_sha256": actual_source_hash,
                        "source_integrity_passed": source_valid,
                        "baseline_tei_sha256": _sha256_bytes(baseline_tei),
                        "candidate_tei_sha256": None,
                        "raw_tei_equal": False,
                        "canonical_tei_equal": False,
                        "application_payload_equal": False,
                        "request_seconds": round(
                            time.perf_counter() - request_started,
                            6,
                        ),
                        "request_failure": _request_failure(exc),
                    }
                )
                break
            request_seconds = time.perf_counter() - request_started

            baseline_document = parse_grobid_tei(
                baseline_tei,
                parser_version=EXPECTED_GROBID_VERSION,
            )
            candidate_document = parse_grobid_tei(
                candidate_tei,
                parser_version=EXPECTED_GROBID_VERSION,
            )
            baseline_canonical = _canonical_tei(baseline_tei)
            candidate_canonical = _canonical_tei(candidate_tei)
            baseline_application = _application_payload(baseline_document)
            candidate_application = _application_payload(candidate_document)
            paper_results.append(
                {
                    "paper_id": paper_id,
                    "source_file": pdf_path.name,
                    "source_sha256": actual_source_hash,
                    "source_integrity_passed": source_valid,
                    "baseline_tei_sha256": _sha256_bytes(baseline_tei),
                    "candidate_tei_sha256": _sha256_bytes(candidate_tei),
                    "raw_tei_equal": baseline_tei == candidate_tei,
                    "canonical_tei_sha256": {
                        "baseline": _sha256_bytes(baseline_canonical),
                        "candidate": _sha256_bytes(candidate_canonical),
                    },
                    "canonical_tei_equal": (
                        baseline_canonical == candidate_canonical
                    ),
                    "application_payload_sha256": {
                        "baseline": _sha256_bytes(baseline_application),
                        "candidate": _sha256_bytes(candidate_application),
                    },
                    "application_payload_equal": (
                        baseline_application == candidate_application
                    ),
                    "counts": {
                        "baseline": _document_counts(baseline_document),
                        "candidate": _document_counts(candidate_document),
                    },
                    "request_seconds": round(request_seconds, 6),
                }
            )

    passed = (
        gold_valid
        and version_valid
        and revision_valid
        and len(paper_results) == len(manifest.get("papers", []))
        and all(
            result["source_integrity_passed"]
            and result["canonical_tei_equal"]
            and result["application_payload_equal"]
            for result in paper_results
        )
    )
    parity_basis = {
        "format": PARITY_REPORT_FORMAT,
        "benchmark_id": manifest.get("benchmark_id"),
        "gold_sha256": actual_gold_hash,
        "version": version,
        "revision": revision,
        "papers": [
            {
                "paper_id": result["paper_id"],
                "source_sha256": result["source_sha256"],
                "baseline_tei_sha256": result["baseline_tei_sha256"],
                "candidate_tei_sha256": result["candidate_tei_sha256"],
                "canonical_tei_equal": result["canonical_tei_equal"],
                "application_payload_equal": result[
                    "application_payload_equal"
                ],
            }
            for result in paper_results
        ],
    }
    validation_digest = _sha256_bytes(canonical_json(parity_basis))
    return {
        "format": PARITY_REPORT_FORMAT,
        "status": "passed" if passed else "failed",
        "parity_validation_id": f"grobid-parity-{validation_digest[:16]}",
        "validation_sha256": validation_digest,
        "candidate": {
            "url": candidate_url,
            "version": version,
            "revision": revision,
            "version_passed": version_valid,
            "revision_passed": revision_valid,
        },
        "benchmark": {
            "manifest": str(manifest_path.resolve()),
            "benchmark_id": manifest.get("benchmark_id"),
            "split": manifest.get("split"),
            "gold_sha256": actual_gold_hash,
            "gold_integrity_passed": gold_valid,
            "expected_paper_count": len(manifest.get("papers", [])),
            "attempted_paper_count": len(paper_results),
            "completed_paper_count": sum(
                result["candidate_tei_sha256"] is not None
                for result in paper_results
            ),
        },
        "gates": {
            "source_integrity": all(
                result["source_integrity_passed"] for result in paper_results
            ),
            "canonical_tei_exact": all(
                result["canonical_tei_equal"] for result in paper_results
            ),
            "application_payload_exact": all(
                result["application_payload_equal"] for result in paper_results
            ),
            "off_device_requests": 0,
        },
        "papers": paper_results,
        "wall_seconds": round(time.perf_counter() - started, 6),
        "scope": (
            "packaging parity against existing human-gold-v2 development "
            "baseline; not unseen promotion validation"
        ),
    }
