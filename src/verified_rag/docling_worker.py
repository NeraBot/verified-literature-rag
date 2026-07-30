from __future__ import annotations

import json
import os
import sys
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 13:
        print("Invalid Docling worker invocation", file=sys.stderr)
        return 64
    source = Path(sys.argv[1]).resolve()
    output = Path(sys.argv[2]).resolve()
    document_timeout = float(sys.argv[3])
    max_pages = int(sys.argv[4])
    max_file_bytes = int(sys.argv[5])
    max_output_bytes = int(sys.argv[6])
    requested_profile = sys.argv[8]
    cuda_device = int(sys.argv[9])
    allow_cpu_fallback = json.loads(sys.argv[10])
    requested_formula_profile = sys.argv[11]
    segment_max_pages = int(sys.argv[12])
    if (
        requested_profile not in {"auto", "cpu", "cuda"}
        or requested_formula_profile not in {"same", "cpu"}
        or not isinstance(allow_cpu_fallback, bool)
        or cuda_device < 0
        or segment_max_pages < 1
        or segment_max_pages > max_pages
    ):
        print("Invalid Docling execution profile", file=sys.stderr)
        return 64
    if requested_profile in {"auto", "cuda"}:
        os.environ["CUDA_VISIBLE_DEVICES"] = str(cuda_device)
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
        from docling.datamodel.pipeline_options import (
            AcceleratorDevice,
            AcceleratorOptions,
            PdfPipelineOptions,
            TableFormerMode,
        )
        from docling.document_converter import DocumentConverter, PdfFormatOption
        from docling.pipeline import standard_pdf_pipeline
        from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline
    except (ImportError, PackageNotFoundError) as exc:
        print(
            'Docling is unavailable; install the project "layout" or '
            '"layout-cuda" extra: '
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 78

    options = PdfPipelineOptions()
    try:
        resolved_profile, fallback_reason = _resolve_execution_profile(
            requested_profile,
            allow_cpu_fallback=allow_cpu_fallback,
        )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 69
    device = (
        AcceleratorDevice.CUDA
        if resolved_profile == "cuda"
        else AcceleratorDevice.CPU
    )
    formula_profile = _resolve_formula_execution_profile(
        requested_formula_profile,
        resolved_profile=resolved_profile,
    )
    flash_attention2 = _flash_attention2_available(resolved_profile)
    options.accelerator_options = AcceleratorOptions(
        device=device,
        cuda_use_flash_attention2=flash_attention2,
    )
    options.do_table_structure = True
    options.do_formula_enrichment = True
    options.do_ocr = False
    options.generate_page_images = False
    options.generate_table_images = False
    options.enable_remote_services = False
    options.allow_external_plugins = False
    options.document_timeout = document_timeout
    options.table_structure_options.mode = TableFormerMode.ACCURATE
    pipeline_cls = StandardPdfPipeline
    if formula_profile != resolved_profile:

        class HybridFormulaCpuPipeline(StandardPdfPipeline):
            def _init_models(self) -> None:
                original_model = standard_pdf_pipeline.CodeFormulaVlmModel

                def cpu_formula_model(*args: object, **kwargs: object) -> object:
                    kwargs["accelerator_options"] = AcceleratorOptions(
                        device=AcceleratorDevice.CPU,
                        cuda_use_flash_attention2=False,
                    )
                    return original_model(*args, **kwargs)

                standard_pdf_pipeline.CodeFormulaVlmModel = cpu_formula_model
                try:
                    super()._init_models()
                finally:
                    standard_pdf_pipeline.CodeFormulaVlmModel = original_model

        pipeline_cls = HybridFormulaCpuPipeline
    converter = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(
                pipeline_options=options,
                pipeline_cls=pipeline_cls,
            )
        }
    )
    segments = []
    for page_group in _bounded_page_groups(selected_pages, segment_max_pages):
        page_start, page_end = page_group[0], page_group[-1]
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
        "execution": {
            "requested_profile": requested_profile,
            "resolved_profile": resolved_profile,
            "cuda_device": cuda_device if resolved_profile == "cuda" else None,
            "flash_attention2": flash_attention2,
            "cpu_fallback": fallback_reason is not None,
            "fallback_reason": fallback_reason,
            "formula_requested_profile": requested_formula_profile,
            "formula_resolved_profile": formula_profile,
        },
        "segments": segments,
    }
    payload = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > max_output_bytes:
        print("Docling structured artifact exceeds the configured limit", file=sys.stderr)
        return 65
    output.write_bytes(payload)
    print(json.dumps({"ok": True, "bytes": len(payload)}))
    return 0


def _resolve_execution_profile(
    requested: str, *, allow_cpu_fallback: bool
) -> tuple[str, str | None]:
    if requested == "cpu":
        return "cpu", None
    cuda_available = False
    try:
        import torch

        cuda_available = bool(torch.cuda.is_available())
    except ImportError:
        cuda_available = False
    if cuda_available:
        return "cuda", None
    if requested == "cuda" and not allow_cpu_fallback:
        raise RuntimeError(
            "CUDA was requested but is unavailable and CPU fallback is disabled"
        )
    reason = "cuda_unavailable" if requested in {"auto", "cuda"} else None
    return "cpu", reason


def _resolve_formula_execution_profile(
    requested: str, *, resolved_profile: str
) -> str:
    if requested == "same":
        return resolved_profile
    return "cpu"


def _flash_attention2_available(resolved_profile: str) -> bool:
    if resolved_profile != "cuda":
        return False
    try:
        import torch

        major, _minor = torch.cuda.get_device_capability()
    except (AssertionError, AttributeError, ImportError, RuntimeError):
        return False
    if major < 8:
        return False
    try:
        return find_spec("flash_attn") is not None
    except (ImportError, ValueError):
        return False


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


def _bounded_page_groups(
    pages: list[int], max_segment_pages: int
) -> list[list[int]]:
    groups: list[list[int]] = []
    current: list[int] = []
    for page in pages:
        if (
            current
            and (
                page != current[-1] + 1
                or len(current) >= max_segment_pages
            )
        ):
            groups.append(current)
            current = []
        current.append(page)
    if current:
        groups.append(current)
    return groups


if __name__ == "__main__":
    raise SystemExit(main())
