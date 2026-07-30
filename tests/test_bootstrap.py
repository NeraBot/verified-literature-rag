from __future__ import annotations

from pathlib import Path

import httpx

from verified_rag.bootstrap import (
    GROBID_DOCKER_GUIDANCE_URL,
    OLLAMA_WINDOWS_DOWNLOAD_URL,
    DependencyBootstrapService,
    find_ollama_executable,
)
from verified_rag.config import Settings
from verified_rag.grobid_docker import (
    DOCKER_DESKTOP_DOWNLOAD_URL,
    DockerDesktopStatus,
)
from verified_rag.grobid_sidecar import (
    SIDECAR_ACCURACY_CONTRACT,
    GrobidSidecarStatus,
)


class ReadyDocker:
    def status(self) -> DockerDesktopStatus:
        return DockerDesktopStatus(
            installed=True,
            reachable=True,
            can_start=False,
            detail="Docker engine ready (29.6.2).",
            version="29.6.2",
            executable="docker.exe",
            desktop_executable="Docker Desktop.exe",
        )

    def start(self) -> DockerDesktopStatus:
        return self.status()


class ExternalGrobid:
    def status(self) -> GrobidSidecarStatus:
        return GrobidSidecarStatus(
            installed=False,
            reachable=True,
            can_start=False,
            managed=False,
            ownership="external",
            version="0.9.0",
            detail="ready (0.9.0)",
            root=None,
            certification_id=None,
            accuracy_contract=SIDECAR_ACCURACY_CONTRACT,
        )

    def start(self) -> GrobidSidecarStatus:
        return self.status()

    def stop(self, *, timeout_seconds: float = 10.0) -> None:
        del timeout_seconds


class InstallableGrobid:
    def status(self) -> GrobidSidecarStatus:
        return GrobidSidecarStatus(
            installed=False,
            reachable=False,
            can_start=True,
            managed=False,
            ownership="none",
            version=None,
            detail="The pinned GROBID image has not been downloaded.",
            root=None,
            certification_id=None,
            accuracy_contract=SIDECAR_ACCURACY_CONTRACT,
        )

    def start(self) -> GrobidSidecarStatus:
        raise AssertionError("Not used by this status test")

    def stop(self, *, timeout_seconds: float = 10.0) -> None:
        del timeout_seconds


def test_dependency_status_reports_ready_local_services(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, text="0.9.0")
        return httpx.Response(200, json={"models": []})

    status = DependencyBootstrapService(
        settings,
        transport=httpx.MockTransport(handler),
        docker_manager=ReadyDocker(),  # type: ignore[arg-type]
        grobid_sidecar=ExternalGrobid(),  # type: ignore[arg-type]
    ).status()

    assert status["ready"] is True
    assert status["blockers"] == []
    assert status["automatic_install"] is False
    assert status["grobid_accuracy_contract"] == SIDECAR_ACCURACY_CONTRACT
    assert status["managed_sidecar_supported"] is False
    assert status["managed_docker_grobid_supported"] is True
    assert [item["dependency_id"] for item in status["dependencies"]] == [
        "docker",
        "ollama",
        "grobid",
    ]
    assert status["dependencies"][2]["ownership"] == "external"
    assert status["dependencies"][2]["managed_installation"] is False


def test_dependency_status_provides_official_manual_actions(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")

    status = DependencyBootstrapService(
        settings,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(503, text="not ready")
        ),
        docker_manager=ReadyDocker(),  # type: ignore[arg-type]
        grobid_sidecar=InstallableGrobid(),  # type: ignore[arg-type]
    ).status()

    assert status["ready"] is False
    assert status["blockers"] == ["ollama", "grobid"]
    docker, ollama, grobid = status["dependencies"]
    assert docker["action_url"] == DOCKER_DESKTOP_DOWNLOAD_URL
    assert ollama["action_url"] == OLLAMA_WINDOWS_DOWNLOAD_URL
    assert grobid["action_url"] == GROBID_DOCKER_GUIDANCE_URL
    assert grobid["can_start"] is True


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
        docker_manager=ReadyDocker(),  # type: ignore[arg-type]
        grobid_sidecar=ExternalGrobid(),  # type: ignore[arg-type]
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


def test_installed_grobid_sidecar_can_be_started_from_setup(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")
    state = {"started": False}

    class Sidecar:
        def status(self) -> GrobidSidecarStatus:
            return GrobidSidecarStatus(
                installed=True,
                reachable=state["started"],
                can_start=not state["started"],
                managed=state["started"],
                ownership="managed" if state["started"] else "none",
                version="0.9.0" if state["started"] else None,
                detail="ready (0.9.0)" if state["started"] else "not ready",
                root=str(tmp_path / "runtime" / "grobid"),
                certification_id="sidecar-certification",
                accuracy_contract=SIDECAR_ACCURACY_CONTRACT,
            )

        def start(self) -> GrobidSidecarStatus:
            state["started"] = True
            return self.status()

    service = DependencyBootstrapService(
        settings,
        transport=httpx.MockTransport(
            lambda request: (
                httpx.Response(200, json={"models": []})
                if request.url.port == 11434
                else httpx.Response(503, text="not ready")
            )
        ),
        grobid_sidecar=Sidecar(),  # type: ignore[arg-type]
        docker_manager=ReadyDocker(),  # type: ignore[arg-type]
    )

    result = service.start_grobid()

    assert result["ready"] is True
    grobid = result["dependencies"][2]
    assert grobid["managed"] is True
    assert grobid["managed_installation"] is True
    assert grobid["ownership"] == "managed"
