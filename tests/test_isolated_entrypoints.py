from __future__ import annotations

import sys
from pathlib import Path

from verified_rag.isolated_entrypoints import run_internal_helper
from verified_rag.isolated_process import _isolated_command


def test_frozen_isolated_process_routes_through_launcher(monkeypatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    command = _isolated_command(Path("pdf_probe.py"), ["paper.pdf", "500"])

    assert command[1:] == [
        "--internal-helper",
        "pdf_probe",
        "paper.pdf",
        "500",
    ]


def test_internal_helper_rejects_unknown_name(capsys) -> None:
    assert run_internal_helper("not-allowed", []) == 64
    assert "Unknown internal helper" in capsys.readouterr().err


def test_pdf_probe_internal_helper_preserves_process_arguments(capsys) -> None:
    original = list(sys.argv)

    assert run_internal_helper("pdf_probe", []) == 2

    assert sys.argv == original
    assert '"code": "probe_usage"' in capsys.readouterr().out
