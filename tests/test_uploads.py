from __future__ import annotations

import sqlite3
from io import BytesIO
from pathlib import Path

import pytest

from conftest import make_pdf
from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.uploads import (
    DuplicateDocument,
    InvalidPdf,
    PdfPageLimitExceeded,
    ProbableDuplicate,
    UploadService,
    UploadTooLarge,
)


def test_valid_pdf_registers_pending_document_and_i0_checkpoint(
    database: Database, settings: Settings
) -> None:
    service = UploadService(database, settings)
    payload = make_pdf(marker="first")
    result = service.register_pdf(
        BytesIO(payload),
        filename="../../unsafe paper.pdf",
        content_type="application/pdf",
        title="A Verified Result",
        authors=["A. Researcher"],
        doi="https://doi.org/10.1000/TEST",
    )

    stored_path = settings.data_dir.resolve() / Path(result.stored_path)
    assert stored_path.exists()
    assert stored_path.read_bytes() == payload
    assert stored_path.name == f"{result.document_version_id}.pdf"
    assert stored_path.parent.name == result.paper_id
    assert not Path(result.stored_path).is_absolute()
    assert result.original_filename == "unsafe paper.pdf"

    with database.connection() as connection:
        paper = connection.execute(
            "SELECT * FROM papers WHERE paper_id = ?", (result.paper_id,)
        ).fetchone()
        document = connection.execute(
            "SELECT * FROM document_versions WHERE document_version_id = ?",
            (result.document_version_id,),
        ).fetchone()
        run = connection.execute(
            "SELECT * FROM pipeline_runs WHERE run_id = ?", (result.run_id,)
        ).fetchone()
        step = connection.execute(
            "SELECT * FROM pipeline_steps WHERE run_id = ?", (result.run_id,)
        ).fetchone()

    assert paper["status"] == "pending"
    assert paper["active_run_id"] is None
    assert paper["doi"] == "10.1000/test"
    assert document["source_sha256"] == result.source_sha256
    assert document["pdf_path"] == result.stored_path.replace("\\", "/")
    assert document["page_count"] == 1
    assert run["status"] == "queued"
    assert run["current_step"] == "I1_parse"
    assert step["step_name"] == "I0_validate"
    assert step["status"] == "completed"


def test_exact_duplicate_is_rejected_without_partial_records(
    database: Database, settings: Settings
) -> None:
    service = UploadService(database, settings)
    payload = make_pdf(marker="same bytes")
    first = service.register_pdf(
        BytesIO(payload), filename="first.pdf", content_type="application/pdf", title="First"
    )

    with pytest.raises(DuplicateDocument) as raised:
        service.register_pdf(
            BytesIO(payload), filename="second.pdf", content_type="application/pdf", title="Second"
        )

    assert raised.value.paper_id == first.paper_id
    with database.connection() as connection:
        assert connection.execute("SELECT count(*) FROM papers").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM document_versions").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM pipeline_runs").fetchone()[0] == 1
    assert len(list(settings.pdf_dir.rglob("*.pdf"))) == 1
    assert list(settings.staged_upload_dir.glob("*.upload")) == []


def test_probable_title_duplicate_requires_explicit_override(
    database: Database, settings: Settings
) -> None:
    service = UploadService(database, settings)
    service.register_pdf(
        BytesIO(make_pdf(marker="v1")),
        filename="one.pdf",
        content_type="application/pdf",
        title="A  Study: of Evidence",
    )
    with pytest.raises(ProbableDuplicate) as raised:
        service.register_pdf(
            BytesIO(make_pdf(marker="v2")),
            filename="two.pdf",
            content_type="application/pdf",
            title="a study of evidence",
        )
    assert raised.value.candidates[0]["reason"] == "title"

    second = service.register_pdf(
        BytesIO(make_pdf(marker="v2")),
        filename="two.pdf",
        content_type="application/pdf",
        title="a study of evidence",
        allow_probable_duplicate=True,
    )
    assert second.status == "queued"


def test_probable_doi_duplicate_cannot_create_a_second_paper(
    database: Database, settings: Settings
) -> None:
    service = UploadService(database, settings)
    service.register_pdf(
        BytesIO(make_pdf(marker="doi v1")),
        filename="one.pdf",
        content_type="application/pdf",
        title="First title",
        doi="10.1000/same",
    )
    with pytest.raises(ProbableDuplicate) as raised:
        service.register_pdf(
            BytesIO(make_pdf(marker="doi v2")),
            filename="two.pdf",
            content_type="application/pdf",
            title="Revised title",
            doi="https://doi.org/10.1000/SAME",
            allow_probable_duplicate=True,
        )
    assert raised.value.can_override is False


def test_schema_rejects_claim_evidence_from_another_document(
    database: Database, settings: Settings
) -> None:
    service = UploadService(database, settings)
    first = service.register_pdf(
        BytesIO(make_pdf(marker="source one")),
        filename="one.pdf",
        content_type="application/pdf",
        title="One",
    )
    second = service.register_pdf(
        BytesIO(make_pdf(marker="source two")),
        filename="two.pdf",
        content_type="application/pdf",
        title="Two",
    )

    with database.connection() as connection, connection:
        config_version = connection.execute(
            "SELECT active_config_version FROM configuration_state"
        ).fetchone()[0]
        connection.execute(
            """
            INSERT INTO document_parses (
              parse_id, paper_id, document_version_id, run_id, parser_name,
              parser_version, tei_path, tei_sha256, page_count, page_map_json,
              created_at
            ) VALUES ('dp-one', ?, ?, ?, 'test', '1', 'staged/one.xml', ?, 1, '{}',
                      '2026-01-01T00:00:00Z')
            """,
            (first.paper_id, first.document_version_id, first.run_id, "a" * 64),
        )
        connection.execute(
            """
            INSERT INTO document_parses (
              parse_id, paper_id, document_version_id, run_id, parser_name,
              parser_version, tei_path, tei_sha256, page_count, page_map_json,
              created_at
            ) VALUES ('dp-two', ?, ?, ?, 'test', '1', 'staged/two.xml', ?, 1, '{}',
                      '2026-01-01T00:00:00Z')
            """,
            (second.paper_id, second.document_version_id, second.run_id, "b" * 64),
        )
        connection.execute(
            """
            INSERT INTO extractions (
              extraction_id, paper_id, document_version_id, run_id, prompt_version,
              model_config_version, created_at, parse_id
            ) VALUES ('e-one', ?, ?, ?, 'v1', ?, '2026-01-01T00:00:00Z', 'dp-one')
            """,
            (first.paper_id, first.document_version_id, first.run_id, config_version),
        )
        connection.execute(
            """
            INSERT INTO claims (
              claim_id, lineage_id, extraction_id, paper_id, claim_kind, claim_text,
              hedges, verification_status, created_at
            ) VALUES ('cl-one', 'lineage-one', 'e-one', ?, 'key_result', 'Result',
                      '', 'proposed', '2026-01-01T00:00:00Z')
            """,
            (first.paper_id,),
        )
        connection.execute(
            """
            INSERT INTO document_chunks (
              chunk_id, parse_id, run_id, paper_id, document_version_id, ordinal,
              text_content, page_start, page_end, char_start, char_end, bbox_json,
              source_kind, created_at
            ) VALUES ('chunk-two', 'dp-two', ?, ?, ?, 0, 'Quote', 1, 1, 0, 5,
                      '[{"page":1,"x":1,"y":1,"width":10,"height":10}]', 'text',
                      '2026-01-01T00:00:00Z')
            """,
            (second.run_id, second.paper_id, second.document_version_id),
        )
        connection.execute(
            """
                INSERT INTO evidence_spans (
                  span_id, document_version_id, chunk_id, quote_text, normalized_quote_hash,
                  page_start, page_end, source_kind, created_at, parse_id,
                  source_locator_kind, source_locator_id
                ) VALUES ('sp-wrong', ?, 'chunk-two', 'Quote', 'hash', 1, 1, 'text',
                          '2026-01-01T00:00:00Z', 'dp-two', 'chunk', 'chunk-two')
            """,
            (second.document_version_id,),
        )
        with pytest.raises(sqlite3.IntegrityError, match="claim evidence must use"):
            connection.execute(
                "INSERT INTO claim_evidence(claim_id, span_id) VALUES ('cl-one', 'sp-wrong')"
            )


@pytest.mark.parametrize(
    ("payload", "content_type", "error_type"),
    [
        (b"not a pdf", "application/pdf", InvalidPdf),
        (b"%PDF-fake", "text/plain", InvalidPdf),
        (b"", "application/pdf", InvalidPdf),
    ],
)
def test_invalid_uploads_leave_no_records_or_files(
    database: Database,
    settings: Settings,
    payload: bytes,
    content_type: str,
    error_type: type[Exception],
) -> None:
    service = UploadService(database, settings)
    with pytest.raises(error_type):
        service.register_pdf(BytesIO(payload), filename="bad.pdf", content_type=content_type)

    with database.connection() as connection:
        assert connection.execute("SELECT count(*) FROM papers").fetchone()[0] == 0
    assert list(settings.pdf_dir.rglob("*.pdf")) == []
    assert list(settings.staged_upload_dir.glob("*.upload")) == []


def test_size_and_page_limits_are_enforced(tmp_path: Path) -> None:
    payload = make_pdf(page_count=2)
    size_settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "size",
        max_upload_bytes=len(payload) - 1,
        max_pdf_pages=5,
        upload_chunk_bytes=4096,
    )
    size_db = Database(size_settings)
    size_db.initialize()
    with pytest.raises(UploadTooLarge):
        UploadService(size_db, size_settings).register_pdf(
            BytesIO(payload), filename="large.pdf", content_type="application/pdf"
        )

    page_settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "pages",
        max_upload_bytes=2 * 1024 * 1024,
        max_pdf_pages=1,
        upload_chunk_bytes=4096,
    )
    page_db = Database(page_settings)
    page_db.initialize()
    with pytest.raises(PdfPageLimitExceeded):
        UploadService(page_db, page_settings).register_pdf(
            BytesIO(payload), filename="many.pdf", content_type="application/pdf"
        )
