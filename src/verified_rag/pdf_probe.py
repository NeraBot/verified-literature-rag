from __future__ import annotations

import json
import sys
from pathlib import Path

import pymupdf
from pypdf import PdfReader
from pypdf.errors import PdfReadError


def _page_profile(path: Path) -> dict[str, object]:
    pages: list[dict[str, object]] = []
    with pymupdf.open(path) as document:
        for page_number, page in enumerate(document, start=1):
            width = float(page.rect.width)
            height = float(page.rect.height)
            area = max(width * height, 1.0)
            text_characters = len(page.get_text("text").strip())
            image_area = 0.0
            for image in page.get_images(full=True):
                for rect in page.get_image_rects(image):
                    clipped = rect & page.rect
                    image_area += max(0.0, clipped.width * clipped.height)
            image_coverage = min(1.0, image_area / area)
            text_density = text_characters / area * 1_000_000
            pages.append(
                {
                    "page": page_number,
                    "width": round(width, 3),
                    "height": round(height, 3),
                    "rotation": int(page.rotation),
                    "text_characters": text_characters,
                    "text_density_per_million": round(text_density, 3),
                    "image_coverage": round(image_coverage, 6),
                    "scan_likelihood": round(
                        min(
                            1.0,
                            (0.75 if text_characters < 20 else 0.0)
                            + 0.25 * image_coverage,
                        ),
                        6,
                    ),
                }
            )
    return {
        "policy_version": "pdf-handoff-signals-v1",
        "pages": pages,
        "scanned_page_count": sum(
            float(page["scan_likelihood"]) >= 0.75 for page in pages
        ),
        "rotated_page_count": sum(int(page["rotation"]) % 360 != 0 for page in pages),
    }


def inspect_pdf(
    path: Path, *, max_pages: int, include_profile: bool = False
) -> dict[str, object]:
    try:
        reader = PdfReader(path, strict=False)
        if reader.is_encrypted:
            return {"ok": False, "code": "encrypted", "message": "Encrypted PDFs are not supported."}
        page_count = len(reader.pages)
    except (PdfReadError, OSError, ValueError) as exc:
        return {
            "ok": False,
            "code": "invalid_structure",
            "message": f"The PDF structure could not be read: {str(exc)[:500]}",
        }
    if page_count < 1:
        return {"ok": False, "code": "no_pages", "message": "The PDF contains no pages."}
    if page_count > max_pages:
        return {
            "ok": False,
            "code": "page_limit",
            "message": f"PDF has {page_count} pages; the configured limit is {max_pages}.",
            "page_count": page_count,
        }
    result: dict[str, object] = {"ok": True, "page_count": page_count}
    if include_profile:
        try:
            result["pdf_profile"] = _page_profile(path)
        except (pymupdf.FileDataError, OSError, ValueError) as exc:
            return {
                "ok": False,
                "code": "profile_failure",
                "message": f"PDF page signals could not be inspected: {str(exc)[:500]}",
            }
    return result


def main() -> int:
    if len(sys.argv) != 3:
        print(json.dumps({"ok": False, "code": "probe_usage", "message": "Invalid probe arguments."}))
        return 2
    result = inspect_pdf(
        Path(sys.argv[1]), max_pages=int(sys.argv[2]), include_profile=True
    )
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0 if result["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
