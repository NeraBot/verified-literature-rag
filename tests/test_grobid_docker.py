from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

from verified_rag.config import Settings
from verified_rag.grobid_docker import (
    GROBID_DOCKER_CONTAINER,
    GROBID_DOCKER_IMAGE,
    DockerCommand,
    DockerDesktopManager,
    DockerDesktopStatus,
    GrobidDockerManager,
    find_docker_desktop_executable,
    find_docker_executable,
)
from verified_rag.grobid_sidecar import SidecarError


class FakeDocker:
    def __init__(self) -> None:
        self.image_id: str | None = None
        self.container_image_id: str | None = None
        self.service_started = False
        self.commands: list[list[str]] = []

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

    def start(self) -> DockerDesktopStatus:
        return self.status()

    def run(
        self,
        arguments,
        *,
        timeout_seconds: float = 30.0,
    ) -> DockerCommand:
        del timeout_seconds
        command = list(arguments)
        self.commands.append(command)
        if command[:2] == ["image", "inspect"]:
            return DockerCommand(
                0 if self.image_id else 1,
                stdout=f"{self.image_id}\n" if self.image_id else "",
            )
        if command[:2] == ["container", "inspect"]:
            if "{{json .State}}" in command[-1]:
                return DockerCommand(
                    0,
                    stdout=(
                        '{"state":{"Status":"running","OOMKilled":false,'
                        '"ExitCode":0},"restart_count":2,'
                        '"memory_limit":8589934592}\n'
                    ),
                )
            return DockerCommand(
                0 if self.container_image_id else 1,
                stdout=(
                    f"{self.container_image_id}\n"
                    if self.container_image_id
                    else ""
                ),
            )
        if command[0] == "pull":
            self.image_id = "sha256:approved-local-image-id"
            return DockerCommand(0, stdout="pulled")
        if command[0] == "run":
            self.container_image_id = self.image_id
            self.service_started = True
            return DockerCommand(0, stdout="container")
        if command[0] == "start":
            self.service_started = True
            return DockerCommand(0, stdout=GROBID_DOCKER_CONTAINER)
        if command[0] == "stop":
            self.service_started = False
            return DockerCommand(0, stdout=GROBID_DOCKER_CONTAINER)
        raise AssertionError(f"Unexpected Docker command: {command}")


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Docker Desktop per-user paths use Windows path semantics",
)
def test_docker_executable_discovery_supports_per_user_install(
    tmp_path: Path,
) -> None:
    docker = (
        tmp_path
        / "Programs"
        / "DockerDesktop"
        / "resources"
        / "bin"
        / "docker.exe"
    )
    desktop = (
        tmp_path / "Programs" / "DockerDesktop" / "Docker Desktop.exe"
    )
    docker.parent.mkdir(parents=True)
    docker.write_bytes(b"docker")
    desktop.write_bytes(b"desktop")
    environment = {"LOCALAPPDATA": str(tmp_path), "PATH": ""}

    assert find_docker_executable(environment) == docker.resolve()
    assert find_docker_desktop_executable(environment) == desktop.resolve()


def test_docker_desktop_manager_starts_installed_engine(
    tmp_path: Path,
) -> None:
    docker = tmp_path / "docker.exe"
    desktop = tmp_path / "Docker Desktop.exe"
    docker.write_bytes(b"docker")
    desktop.write_bytes(b"desktop")
    state = {"ready": False}
    launched: list[Path] = []

    def runner(_command, _timeout) -> DockerCommand:
        if state["ready"]:
            return DockerCommand(0, stdout='"29.6.2"\n')
        return DockerCommand(1, stderr="engine stopped")

    def launch(path: Path) -> object:
        launched.append(path)
        state["ready"] = True
        return object()

    manager = DockerDesktopManager(
        Settings(_env_file=None, data_dir=tmp_path / "data"),
        runner=runner,
        process_launcher=launch,
        wait=lambda _seconds: None,
        docker_executable=docker,
        desktop_executable=desktop,
    )

    status = manager.start(wait_seconds=1)

    assert status.reachable is True
    assert status.version == "29.6.2"
    assert launched == [desktop]


def test_grobid_manager_pulls_pinned_image_and_starts_loopback_container(
    tmp_path: Path,
) -> None:
    docker = FakeDocker()
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if not docker.service_started:
            return httpx.Response(503, text="not ready")
        if request.url.path == "/api/version":
            return httpx.Response(
                200,
                json={"version": "0.9.0", "revision": "0.9.0"},
            )
        return httpx.Response(200, text="true")

    manager = GrobidDockerManager(
        Settings(_env_file=None, data_dir=tmp_path / "data"),
        docker=docker,  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler),
        wait=lambda _seconds: None,
    )

    status = manager.start(wait_seconds=1)

    assert status.reachable is True
    assert status.managed is True
    assert status.certification_id is not None
    assert ["pull", GROBID_DOCKER_IMAGE] in docker.commands
    run = next(command for command in docker.commands if command[0] == "run")
    assert "127.0.0.1:8070:8070" in run
    assert GROBID_DOCKER_IMAGE in run
    assert "8192m" in run
    assert not any("volume" in value or "mount" in value for value in run)
    assert "/api/processFulltextDocument" in requested_paths


def test_grobid_status_reports_slow_initialization_without_raw_timeout(
    tmp_path: Path,
) -> None:
    docker = FakeDocker()
    docker.image_id = "sha256:approved-local-image-id"
    docker.container_image_id = docker.image_id
    docker.service_started = True

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("Timed out", request=request)

    status = GrobidDockerManager(
        Settings(_env_file=None, data_dir=tmp_path / "data"),
        docker=docker,  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler),
    ).status()

    assert status.reachable is False
    assert "still initializing" in status.detail
    assert "do not start it again" in status.detail
    assert "container_status=running" in status.detail


def test_grobid_manager_retries_cold_fulltext_disconnect_before_ready(
    tmp_path: Path,
) -> None:
    docker = FakeDocker()
    docker.image_id = "sha256:approved-local-image-id"
    docker.container_image_id = docker.image_id
    docker.service_started = True
    warmup_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal warmup_attempts
        if request.url.path == "/api/version":
            return httpx.Response(
                200,
                json={"version": "0.9.0", "revision": "0.9.0"},
            )
        if request.url.path == "/api/processFulltextDocument":
            warmup_attempts += 1
            if warmup_attempts == 1:
                raise httpx.RemoteProtocolError(
                    "Server disconnected without sending a response.",
                    request=request,
                )
            return httpx.Response(200, content=b"<TEI/>")
        return httpx.Response(200, text="true")

    manager = GrobidDockerManager(
        Settings(_env_file=None, data_dir=tmp_path / "data"),
        docker=docker,  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler),
        wait=lambda _seconds: None,
    )

    status = manager.start_if_installed()

    assert status.reachable is True
    assert warmup_attempts == 2


def test_grobid_manager_can_release_and_rewarm_managed_runtime(
    tmp_path: Path,
) -> None:
    docker = FakeDocker()
    warmup_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal warmup_attempts
        if not docker.service_started:
            return httpx.Response(503, text="not ready")
        if request.url.path == "/api/version":
            return httpx.Response(
                200,
                json={"version": "0.9.0", "revision": "0.9.0"},
            )
        if request.url.path == "/api/processFulltextDocument":
            warmup_attempts += 1
            return httpx.Response(200, content=b"<TEI/>")
        return httpx.Response(200, text="true")

    manager = GrobidDockerManager(
        Settings(_env_file=None, data_dir=tmp_path / "data"),
        docker=docker,  # type: ignore[arg-type]
        transport=httpx.MockTransport(handler),
        wait=lambda _seconds: None,
    )

    manager.start(wait_seconds=1)
    manager.stop()
    assert docker.service_started is False

    manager.start(wait_seconds=1)

    assert docker.service_started is True
    assert warmup_attempts == 2
    assert any(command[0] == "stop" for command in docker.commands)
    assert manager.failure_context() == (
        "container_status=running; oom_killed=False; exit_code=0; "
        "restart_count=2; memory_limit_bytes=8589934592"
    )


def test_grobid_manager_rewarms_after_another_runtime_invalidates_certificate(
    tmp_path: Path,
) -> None:
    docker = FakeDocker()
    warmup_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal warmup_attempts
        if not docker.service_started:
            return httpx.Response(503, text="not ready")
        if request.url.path == "/api/version":
            return httpx.Response(
                200,
                json={"version": "0.9.0", "revision": "0.9.0"},
            )
        if request.url.path == "/api/processFulltextDocument":
            warmup_attempts += 1
            return httpx.Response(200, content=b"<TEI/>")
        return httpx.Response(200, text="true")

    settings = Settings(_env_file=None, data_dir=tmp_path / "data")
    transport = httpx.MockTransport(handler)
    first = GrobidDockerManager(
        settings,
        docker=docker,  # type: ignore[arg-type]
        transport=transport,
        wait=lambda _seconds: None,
    )
    second = GrobidDockerManager(
        settings,
        docker=docker,  # type: ignore[arg-type]
        transport=transport,
        wait=lambda _seconds: None,
    )

    assert first.start(wait_seconds=1).certification_id is not None
    second.invalidate()
    assert first.status().certification_id is None

    assert first.start(wait_seconds=1).certification_id is not None
    assert warmup_attempts == 2


def test_grobid_manager_fails_closed_on_container_name_collision(
    tmp_path: Path,
) -> None:
    docker = FakeDocker()
    docker.image_id = "sha256:approved-local-image-id"
    docker.container_image_id = "sha256:unapproved"
    manager = GrobidDockerManager(
        Settings(_env_file=None, data_dir=tmp_path / "data"),
        docker=docker,  # type: ignore[arg-type]
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(503, text="not ready")
        ),
        wait=lambda _seconds: None,
    )

    with pytest.raises(SidecarError, match="unapproved image"):
        manager.start(wait_seconds=1)
