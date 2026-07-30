from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from verified_rag.grobid_sidecar import (
    SIDECAR_ACCURACY_CONTRACT,
    load_sidecar_installation,
)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows packaging contract")
def test_stage_grobid_sidecar_writes_a_loadable_certified_manifest(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    artifacts = {
        "grobid-service/bin/grobid-service.bat": b"@echo off\r\n",
        "jre/bin/java.exe": b"private-java",
        "grobid-home/config/grobid.yaml": b"grobid:\n  grobidHome: grobid-home\n",
    }
    for relative, payload in artifacts.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    output = tmp_path / "staged"
    script = (
        Path(__file__).resolve().parents[1]
        / "packaging"
        / "windows"
        / "stage_grobid_sidecar.ps1"
    )

    completed = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-SourceDirectory",
            str(source),
            "-OutputDirectory",
            str(output),
            "-CertificationId",
            "test-certification",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    report = json.loads(completed.stdout)
    installation = load_sidecar_installation(output)
    assert report["status"] == "staged"
    assert installation.manifest.certification_id == "test-certification"
    assert installation.manifest.accuracy_contract == SIDECAR_ACCURACY_CONTRACT

    installation.entrypoint.write_bytes(b"tampered")
    build_script = script.with_name("build_launcher.ps1")
    rejected = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(build_script),
            "-PythonExecutable",
            "python-executable-must-not-run",
            "-GrobidSidecarDirectory",
            str(output),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert rejected.returncode != 0
    assert "checksum mismatch" in (rejected.stdout + rejected.stderr)
    assert "python-executable-must-not-run" not in (
        rejected.stdout + rejected.stderr
    )
