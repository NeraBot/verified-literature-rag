from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.grobid_docker import DockerDesktopStatus
from verified_rag.launcher import (
    build_launcher_parser,
    configure_alpha_environment,
    default_alpha_data_dir,
    probe_local_dependencies,
)
from verified_rag.library_reset import (
    LibraryResetService,
    apply_pending_library_reset,
)


class ReadyDocker:
    def status(self) -> DockerDesktopStatus:
        return DockerDesktopStatus(
            installed=True,
            reachable=True,
            can_start=False,
            detail="ready",
            version="29.6.2",
            executable="docker.exe",
            desktop_executable="Docker Desktop.exe",
        )


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows LocalAppData resolution requires Windows path semantics",
)
def test_windows_launcher_uses_per_user_local_app_data() -> None:
    environment = {"LOCALAPPDATA": r"C:\Users\Researcher\AppData\Local"}

    resolved = default_alpha_data_dir(environment, platform_name="win32")

    assert resolved == Path(
        r"C:\Users\Researcher\AppData\Local\VerifiedLiteratureRAG\data"
    ).resolve()


def test_launcher_forces_local_only_runtime_boundary(tmp_path: Path) -> None:
    environment = {
        "VRAG_REMOTE_PROCESSING_ENABLED": "true",
        "VRAG_LOCAL_INFERENCE_ONLY": "false",
    }

    resolved = configure_alpha_environment(
        environment,
        data_dir=tmp_path / "alpha-data",
    )

    assert environment["VRAG_DATA_DIR"] == str(resolved)
    assert environment["VRAG_LOCAL_INFERENCE_ONLY"] == "true"
    assert environment["VRAG_REMOTE_PROCESSING_ENABLED"] == "false"
    assert environment["VRAG_DOCLING_RUNTIME_PROFILE"] in {
        "portable-cpu-8g-v1",
        "accelerated-hybrid-8g-v1",
    }


def test_launcher_preserves_explicit_docling_profile(tmp_path: Path) -> None:
    environment = {"VRAG_DOCLING_RUNTIME_PROFILE": "portable-cpu-8g-v1"}

    configure_alpha_environment(environment, data_dir=tmp_path / "alpha-data")

    assert (
        environment["VRAG_DOCLING_RUNTIME_PROFILE"]
        == "portable-cpu-8g-v1"
    )


def test_launcher_preflight_checks_ollama_and_grobid(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, text="ok")

    probes = probe_local_dependencies(
        settings,
        transport=httpx.MockTransport(handler),
        docker_manager=ReadyDocker(),  # type: ignore[arg-type]
    )

    assert [probe.dependency for probe in probes] == [
        "Docker Desktop",
        "Ollama",
        "GROBID",
    ]
    assert all(probe.reachable for probe in probes)
    assert requested == [
        "http://127.0.0.1:11434/api/tags",
        "http://127.0.0.1:8070/api/isalive",
    ]


def test_launcher_preflight_reports_unavailable_dependency(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")

    def handler(request: httpx.Request) -> httpx.Response:
        status = 503 if request.url.port == 8070 else 200
        return httpx.Response(status, text="not ready")

    probes = probe_local_dependencies(
        settings,
        transport=httpx.MockTransport(handler),
        docker_manager=ReadyDocker(),  # type: ignore[arg-type]
    )

    assert probes[0].reachable is True
    assert probes[1].reachable is True
    assert probes[2].reachable is False
    assert "HTTPStatusError" in probes[2].detail


def test_launcher_parser_exposes_safe_startup_controls() -> None:
    args = build_launcher_parser().parse_args(
        [
            "--port",
            "8123",
            "--data-dir",
            "D:/Research/vrag",
            "--no-browser",
            "--preflight",
        ]
    )

    assert args.host == "127.0.0.1"
    assert args.port == 8123
    assert args.data_dir == Path("D:/Research/vrag")
    assert args.no_browser is True
    assert args.preflight is True


def test_scheduled_library_reset_removes_library_and_preserves_user_assets(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    Database(settings).initialize()
    for relative in (
        "pdfs/paper.pdf",
        "page-images/page.png",
        "index/corpus/table.lance",
        "staged/run/checkpoint.json",
        "local-models/selection.json",
        "logs/existing.log",
        "exports/library-backup.zip",
    ):
        path = settings.data_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(relative, encoding="utf-8")

    scheduled = LibraryResetService(settings).schedule("RESET LIBRARY")
    completed = apply_pending_library_reset(settings.data_dir)

    assert scheduled["status"] == "scheduled"
    assert completed is not None
    assert completed["status"] == "completed"
    assert not settings.database_path.exists()
    assert not settings.pdf_dir.exists()
    assert not settings.corpus_index_dir.exists()
    assert not settings.staged_run_dir.exists()
    assert (settings.data_dir / "local-models/selection.json").is_file()
    assert (settings.data_dir / "logs/existing.log").is_file()
    assert (settings.data_dir / "logs/library-reset-last.json").is_file()
    assert (settings.data_dir / "exports/library-backup.zip").is_file()

    Database(settings).initialize()
    with Database(settings).connection() as connection:
        paper_count = connection.execute("SELECT count(*) FROM papers").fetchone()[0]
    assert paper_count == 0
