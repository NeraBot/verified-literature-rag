from __future__ import annotations

from pathlib import Path

import httpx

from verified_rag.bootstrap import (
    GROBID_NATIVE_INSTALL_URL,
    OLLAMA_WINDOWS_DOWNLOAD_URL,
    DependencyBootstrapService,
    find_ollama_executable,
)
from verified_rag.config import Settings


def test_dependency_status_reports_ready_local_services(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, text="0.9.0")
        return httpx.Response(200, json={"models": []})

    status = DependencyBootstrapService(
        settings,
        transport=httpx.MockTransport(handler),
    ).status()

    assert status["ready"] is True
    assert status["blockers"] == []
    assert status["automatic_install"] is False
    assert status["grobid_accuracy_contract"] == (
        "grobid-0.9.0-certified-local-service"
    )
    assert [item["dependency_id"] for item in status["dependencies"]] == [
        "ollama",
        "grobid",
    ]


def test_dependency_status_provides_official_manual_actions(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")

    status = DependencyBootstrapService(
        settings,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(503, text="not ready")
        ),
    ).status()

    assert status["ready"] is False
    assert status["blockers"] == ["ollama", "grobid"]
    ollama, grobid = status["dependencies"]
    assert ollama["action_url"] == OLLAMA_WINDOWS_DOWNLOAD_URL
    assert grobid["action_url"] == GROBID_NATIVE_INSTALL_URL
    assert grobid["can_start"] is False


def test_installed_ollama_can_be_started_without_shell(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")
    executable = tmp_path / "ollama.exe"
    executable.write_bytes(b"local executable fixture")
    state = {"started": False}
    launched: list[Path] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200 if state["started"] else 503,
                json={"models": []},
            )
        if request.url.path == "/api/version":
            return httpx.Response(200, text="0.9.0")
        return httpx.Response(200, text="true")

    def launch(path: Path) -> object:
        launched.append(path)
        state["started"] = True
        return object()

    result = DependencyBootstrapService(
        settings,
        transport=httpx.MockTransport(handler),
        ollama_executable=executable,
        process_launcher=launch,
        wait=lambda _seconds: None,
    ).start_ollama(wait_seconds=1.0)

    assert result["ready"] is True
    assert launched == [executable]


def test_find_ollama_checks_per_user_install_location(tmp_path: Path) -> None:
    executable = tmp_path / "Programs" / "Ollama" / "ollama.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"fixture")

    found = find_ollama_executable(
        {
            "LOCALAPPDATA": str(tmp_path),
            "PATH": "",
        }
    )

    assert found == executable.resolve()
