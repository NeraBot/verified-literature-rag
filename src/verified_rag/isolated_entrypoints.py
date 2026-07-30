from __future__ import annotations

import importlib
import sys
from collections.abc import Sequence

_HELPER_MODULES = {
    "docling_worker": "verified_rag.docling_worker",
    "pdf_probe": "verified_rag.pdf_probe",
    "pdf_render": "verified_rag.pdf_render",
}


def run_internal_helper(helper: str, arguments: Sequence[str]) -> int:
    module_name = _HELPER_MODULES.get(helper)
    if module_name is None:
        print(f"Unknown internal helper: {helper}", file=sys.stderr)
        return 64

    module = importlib.import_module(module_name)
    previous_argv = sys.argv
    try:
        sys.argv = [module_name, *arguments]
        return int(module.main())
    finally:
        sys.argv = previous_argv
