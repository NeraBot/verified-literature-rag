from __future__ import annotations

from pathlib import Path

from conftest import make_pdf

from verified_rag.pdf_probe import inspect_pdf
from verified_rag.pdf_render import render_pdf_page


def test_pdf_probe_logic_accepts_valid_pdf_and_enforces_page_limit(tmp_path: Path) -> None:
    path = tmp_path / "paper.pdf"
    path.write_bytes(make_pdf(page_count=2))
    assert inspect_pdf(path, max_pages=2) == {"ok": True, "page_count": 2}
    limited = inspect_pdf(path, max_pages=1)
    assert limited["ok"] is False
    assert limited["code"] == "page_limit"


def test_pdf_probe_emits_page_level_handoff_signals(tmp_path: Path) -> None:
    path = tmp_path / "paper.pdf"
    path.write_bytes(make_pdf(page_count=2))

    result = inspect_pdf(path, max_pages=2, include_profile=True)

    assert result["ok"] is True
    profile = result["pdf_profile"]
    assert profile["policy_version"] == "pdf-handoff-signals-v1"
    assert [page["page"] for page in profile["pages"]] == [1, 2]
    assert all("scan_likelihood" in page for page in profile["pages"])


def test_pdf_probe_logic_rejects_invalid_structure(tmp_path: Path) -> None:
    path = tmp_path / "invalid.pdf"
    path.write_bytes(b"%PDF-not-a-real-pdf")
    result = inspect_pdf(path, max_pages=5)
    assert result["ok"] is False
    assert result["code"] == "invalid_structure"


def test_pdf_render_logic_enforces_page_pixel_and_output_limits(tmp_path: Path) -> None:
    path = tmp_path / "paper.pdf"
    path.write_bytes(make_pdf())
    output = tmp_path / "page.png"
    rendered = render_pdf_page(
        path,
        page_number=1,
        scale=1.0,
        max_pixels=1_000_000,
        max_output_bytes=1_000_000,
        output_path=output,
    )
    assert rendered["ok"] is True
    assert output.read_bytes().startswith(b"\x89PNG")
    assert render_pdf_page(
        path,
        page_number=2,
        scale=1.0,
        max_pixels=1_000_000,
        max_output_bytes=1_000_000,
        output_path=output,
    )["code"] == "page_not_found"
    assert render_pdf_page(
        path,
        page_number=1,
        scale=2.0,
        max_pixels=10,
        max_output_bytes=1_000_000,
        output_path=output,
    )["code"] == "pixel_limit"
    assert render_pdf_page(
        path,
        page_number=1,
        scale=1.0,
        max_pixels=1_000_000,
        max_output_bytes=10,
        output_path=output,
    )["code"] == "image_size_limit"
