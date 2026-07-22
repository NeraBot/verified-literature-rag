from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfWriter

from verified_rag.config import Settings
from verified_rag.db import Database


def make_pdf(page_count: int = 1, *, marker: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=612, height=792)
    if marker is not None:
        writer.add_metadata({"/Subject": marker})
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        health_corpus_dir=tmp_path / "health-corpus",
        max_upload_bytes=2 * 1024 * 1024,
        max_pdf_pages=5,
        upload_chunk_bytes=4096,
    )


@pytest.fixture
def database(settings: Settings) -> Database:
    database = Database(settings)
    database.initialize()
    return database
