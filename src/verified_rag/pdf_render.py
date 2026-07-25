from __future__ import annotations

import json
import sys
from pathlib import Path

import pymupdf


def render_pdf_page(
    pdf_path: Path,
    *,
    page_number: int,
    scale: float,
    max_pixels: int,
    max_output_bytes: int,
    output_path: Path,
    clip: tuple[float, float, float, float] | None = None,
) -> dict[str, object]:
    try:
        with pymupdf.open(pdf_path) as document:
            if page_number < 1 or page_number > document.page_count:
                return {"ok": False, "code": "page_not_found"}
            page = document.load_page(page_number - 1)
            clip_rect = pymupdf.Rect(*clip) & page.rect if clip else page.rect
            if clip_rect.is_empty:
                return {"ok": False, "code": "empty_region"}
            target_width = int(clip_rect.width * scale)
            target_height = int(clip_rect.height * scale)
            if target_width * target_height > max_pixels:
                return {"ok": False, "code": "pixel_limit"}
            pixmap = page.get_pixmap(
                matrix=pymupdf.Matrix(scale, scale),
                alpha=False,
                clip=clip_rect,
            )
            image = pixmap.tobytes("png")
            if len(image) > max_output_bytes:
                return {"ok": False, "code": "image_size_limit"}
            output_path.write_bytes(image)
            return {
                "ok": True,
                "width": pixmap.width,
                "height": pixmap.height,
                "output_bytes": len(image),
            }
    except (pymupdf.FileDataError, OSError, ValueError) as exc:
        return {"ok": False, "code": "render_failed", "message": str(exc)[:500]}


def main() -> int:
    if len(sys.argv) not in {7, 8}:
        print(json.dumps({"ok": False, "code": "render_usage"}))
        return 2
    result = render_pdf_page(
        Path(sys.argv[1]),
        page_number=int(sys.argv[2]),
        scale=float(sys.argv[3]),
        max_pixels=int(sys.argv[4]),
        max_output_bytes=int(sys.argv[5]),
        output_path=Path(sys.argv[6]),
        clip=(
            tuple(float(value) for value in json.loads(sys.argv[7]))
            if len(sys.argv) == 8
            else None
        ),
    )
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0 if result["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
