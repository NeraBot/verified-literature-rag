from __future__ import annotations

import json
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 8:
        print("Invalid Docling worker invocation", file=sys.stderr)
        return 64
    source = Path(sys.argv[1]).resolve()
    output = Path(sys.argv[2]).resolve()
    document_timeout = float(sys.argv[3])
    max_pages = int(sys.argv[4])
    max_file_bytes = int(sys.argv[5])
    max_output_bytes = int(sys.argv[6])
    try:
        selected_pages = json.loads(sys.argv[7])
        if (
            not isinstance(selected_pages, list)
            or not selected_pages
            or any(not isinstance(page, int) or page < 1 for page in selected_pages)
            or selected_pages != sorted(set(selected_pages))
            or len(selected_pages) > max_pages
        ):
            raise ValueError
    except (json.JSONDecodeError, ValueError):
        print("Invalid routed page selection", file=sys.stderr)
        return 64
    worker_directory = Path(__file__).resolve().parent
    sys.path = [
        entry
        for entry in sys.path
        if Path(entry or ".").resolve() != worker_directory
    ]
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except (ImportError, PackageNotFoundError) as exc:
        print(
            'Docling is unavailable; install the project "layout" extra: '
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 78

    options = PdfPipelineOptions()
    options.do_table_structure = True
    options.do_formula_enrichment = True
    options.do_ocr = False
    options.generate_page_images = False
    options.generate_table_images = False
    options.enable_remote_services = False
    options.allow_external_plugins = False
    options.document_timeout = document_timeout
    options.table_structure_options.mode = TableFormerMode.ACCURATE
    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )
    segments = []
    for page_start, page_end in _contiguous_ranges(selected_pages):
        result = converter.convert(
            source,
            max_num_pages=max_pages,
            max_file_size=max_file_bytes,
            page_range=(page_start, page_end),
        )
        segments.append(
            {
                "page_start": page_start,
                "page_end": page_end,
                "document": result.document.export_to_dict(),
                "markdown": result.document.export_to_markdown(),
            }
        )
    envelope = {
        "parser_name": "docling",
        "parser_version": version("docling"),
        "segments": segments,
    }
    payload = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > max_output_bytes:
        print("Docling structured artifact exceeds the configured limit", file=sys.stderr)
        return 65
    output.write_bytes(payload)
    print(json.dumps({"ok": True, "bytes": len(payload)}))
    return 0


def _contiguous_ranges(pages: list[int]) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    start = previous = pages[0]
    for page in pages[1:]:
        if page != previous + 1:
            ranges.append((start, previous))
            start = page
        previous = page
    ranges.append((start, previous))
    return ranges


if __name__ == "__main__":
    raise SystemExit(main())
