from __future__ import annotations

import json
import tempfile
from pathlib import Path

from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.isolated_process import IsolationError, run_isolated_python


class PdfRenderError(RuntimeError):
    def __init__(self, message: str, *, page_not_found: bool = False):
        super().__init__(message)
        self.page_not_found = page_not_found


def render_pdf_page_isolated(
    path: Path,
    page_number: int,
    settings: Settings,
    *,
    scale: float = 1.6,
) -> bytes:
    render_dir = settings.staged_run_dir / "page-renders"
    render_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix="page-", suffix=".png", dir=render_dir, delete=False
    ) as temporary:
        output_path = Path(temporary.name)
    try:
        try:
            result = run_isolated_python(
                Path(__file__).with_name("pdf_render.py"),
                [
                    str(path.resolve()),
                    str(page_number),
                    str(scale),
                    str(settings.pdf_render_max_pixels),
                    str(settings.pdf_render_max_output_bytes),
                    str(output_path.resolve()),
                ],
                timeout_seconds=settings.pdf_render_timeout_seconds,
                memory_bytes=settings.pdf_render_memory_mb * 1024 * 1024,
                max_output_bytes=settings.pdf_render_max_output_bytes,
            )
        except IsolationError as exc:
            raise PdfRenderError(f"The PDF page could not be rendered safely: {exc}") from exc
        try:
            payload = json.loads(result.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PdfRenderError("The isolated PDF renderer returned an invalid response") from exc
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise PdfRenderError(
                str(payload.get("message") or "The stored PDF page could not be rendered"),
                page_not_found=payload.get("code") == "page_not_found",
            )
        image = output_path.read_bytes()
        if (
            not image.startswith(b"\x89PNG\r\n\x1a\n")
            or len(image) != payload.get("output_bytes")
            or len(image) > settings.pdf_render_max_output_bytes
        ):
            raise PdfRenderError("The isolated renderer produced an invalid PNG artifact")
        return image
    finally:
        output_path.unlink(missing_ok=True)


def render_source_region_isolated(
    database: Database,
    source_region_id: str,
    settings: Settings,
    *,
    scale: float = 2.0,
) -> bytes:
    """Render one immutable source region only when a consumer requests it."""

    with database.connection() as connection:
        row = connection.execute(
            """
            SELECT sr.page_start, sr.bbox_json, dv.pdf_path
            FROM source_regions sr
            JOIN document_versions dv
              ON dv.document_version_id = sr.document_version_id
            WHERE sr.source_region_id = ?
            """,
            (source_region_id,),
        ).fetchone()
    if row is None:
        raise PdfRenderError("The requested source region does not exist")
    try:
        boxes = json.loads(row["bbox_json"])
        page_boxes = [
            box
            for box in boxes
            if isinstance(box, dict)
            and int(box.get("page") or 0) == int(row["page_start"])
        ]
        if not page_boxes:
            raise ValueError("source region has no box on its first page")
        x0 = min(float(box["x"]) for box in page_boxes)
        y0 = min(float(box["y"]) for box in page_boxes)
        x1 = max(float(box["x"]) + float(box["width"]) for box in page_boxes)
        y1 = max(float(box["y"]) + float(box["height"]) for box in page_boxes)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise PdfRenderError("The source region coordinates are invalid") from exc

    data_root = settings.data_dir.resolve()
    pdf_path = (data_root / row["pdf_path"]).resolve()
    if not pdf_path.is_relative_to(data_root):
        raise PdfRenderError("The source PDF path escapes the data root")
    render_dir = settings.staged_run_dir / "region-renders"
    render_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix="region-", suffix=".png", dir=render_dir, delete=False
    ) as temporary:
        output_path = Path(temporary.name)
    try:
        try:
            result = run_isolated_python(
                Path(__file__).with_name("pdf_render.py"),
                [
                    str(pdf_path),
                    str(row["page_start"]),
                    str(scale),
                    str(settings.pdf_render_max_pixels),
                    str(settings.pdf_render_max_output_bytes),
                    str(output_path.resolve()),
                    json.dumps([x0, y0, x1, y1]),
                ],
                timeout_seconds=settings.pdf_render_timeout_seconds,
                memory_bytes=settings.pdf_render_memory_mb * 1024 * 1024,
                max_output_bytes=settings.pdf_render_max_output_bytes,
            )
        except IsolationError as exc:
            raise PdfRenderError(
                f"The source region could not be rendered safely: {exc}"
            ) from exc
        try:
            payload = json.loads(result.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PdfRenderError(
                "The isolated source-region renderer returned an invalid response"
            ) from exc
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise PdfRenderError(
                str(payload.get("message") or "The source region could not be rendered")
            )
        image = output_path.read_bytes()
        if (
            not image.startswith(b"\x89PNG\r\n\x1a\n")
            or len(image) != payload.get("output_bytes")
        ):
            raise PdfRenderError(
                "The isolated source-region renderer produced an invalid PNG"
            )
        return image
    finally:
        output_path.unlink(missing_ok=True)
