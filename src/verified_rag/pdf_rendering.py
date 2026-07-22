from __future__ import annotations

import json
import tempfile
from pathlib import Path

from verified_rag.config import Settings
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
