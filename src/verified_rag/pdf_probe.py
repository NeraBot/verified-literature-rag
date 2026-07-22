from __future__ import annotations

import json
import sys
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError


def inspect_pdf(path: Path, *, max_pages: int) -> dict[str, object]:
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
    return {"ok": True, "page_count": page_count}


def main() -> int:
    if len(sys.argv) != 3:
        print(json.dumps({"ok": False, "code": "probe_usage", "message": "Invalid probe arguments."}))
        return 2
    result = inspect_pdf(Path(sys.argv[1]), max_pages=int(sys.argv[2]))
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0 if result["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
