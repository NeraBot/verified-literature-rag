from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import httpx

from verified_rag.grobid_sidecar import (
    EXPECTED_GROBID_REVISION,
    EXPECTED_GROBID_VERSION,
    SIDECAR_ACCURACY_CONTRACT,
    GrobidSidecarStatus,
    SidecarError,
    _parse_version_response,
)

if TYPE_CHECKING:
    from verified_rag.config import Settings


DOCKER_DESKTOP_DOWNLOAD_URL = (
    "https://docs.docker.com/desktop/setup/install/windows-install/"
)
GROBID_DOCKER_IMAGE_DIGEST = (
    "sha256:52774a8375b30a9bd541936964b48600c65afdb2e9120ae4764322478ab0ca0d"
)
GROBID_DOCKER_IMAGE = (
    "grobid/grobid:0.9.0-full@" + GROBID_DOCKER_IMAGE_DIGEST
)
GROBID_DOCKER_CONTAINER = "verified-literature-rag-grobid"
GROBID_DOCKER_CERTIFICATION_ID = (
    "grobid-docker-0.9.0-full-52774a8375b30a9b"
)
MANAGED_LABEL = "io.nerabot.verified-literature-rag.managed"
IMAGE_LABEL = "io.nerabot.verified-literature-rag.image-digest"
_GROBID_LIFECYCLE_LOCK = RLock()


def _grobid_warmup_pdf() -> bytes:
    """Build a small text PDF that forces GROBID's full-text route to load."""
    content = (
        b"BT /F1 12 Tf 72 730 Td "
        b"(Verified Literature RAG parser readiness check.) Tj "
        b"0 -24 Td (Abstract: local scientific document processing.) Tj "
        b"0 -24 Td (Methods: deterministic full text warmup.) Tj "
        b"0 -24 Td (References: Example 2026.) Tj ET"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (
            b"<< /Length "
            + str(len(content)).encode("ascii")
            + b" >>\nstream\n"
            + content
            + b"\nendstream"
        ),
    ]
    body = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, value in enumerate(objects, start=1):
        offsets.append(len(body))
        body.extend(f"{number} 0 obj\n".encode("ascii"))
        body.extend(value)
        body.extend(b"\nendobj\n")
    xref_offset = len(body)
    body.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    body.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        body.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    body.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(body)


@dataclass(frozen=True)
class DockerDesktopStatus:
    installed: bool
    reachable: bool
    can_start: bool
    detail: str
    version: str | None
    executable: str | None
    desktop_executable: str | None

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class DockerCommand:
    returncode: int
    stdout: str = ""
    stderr: str = ""


DockerRunner = Callable[[Sequence[str], float], DockerCommand]
DesktopLauncher = Callable[[Path], object]


def _path_from_environment(
    environment: Mapping[str, str], variable: str, relative: str
) -> Path | None:
    root = environment.get(variable)
    return Path(root) / relative if root else None


def find_docker_executable(
    environment: Mapping[str, str] | None = None,
) -> Path | None:
    env = environment if environment is not None else os.environ
    on_path = shutil.which("docker", path=env.get("PATH"))
    candidates = [Path(on_path)] if on_path else []
    candidates.extend(
        candidate
        for candidate in (
            _path_from_environment(
                env,
                "PROGRAMFILES",
                r"Docker\Docker\resources\bin\docker.exe",
            ),
            _path_from_environment(
                env,
                "LOCALAPPDATA",
                r"Programs\DockerDesktop\resources\bin\docker.exe",
            ),
            _path_from_environment(
                env,
                "LOCALAPPDATA",
                r"Programs\Docker\Docker\resources\bin\docker.exe",
            ),
        )
        if candidate is not None
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def find_docker_desktop_executable(
    environment: Mapping[str, str] | None = None,
) -> Path | None:
    env = environment if environment is not None else os.environ
    candidates = [
        candidate
        for candidate in (
            _path_from_environment(
                env,
                "PROGRAMFILES",
                r"Docker\Docker\Docker Desktop.exe",
            ),
            _path_from_environment(
                env,
                "LOCALAPPDATA",
                r"Programs\DockerDesktop\Docker Desktop.exe",
            ),
            _path_from_environment(
                env,
                "LOCALAPPDATA",
                r"Programs\Docker\Docker\Docker Desktop.exe",
            ),
        )
        if candidate is not None
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


class DockerDesktopManager:
    def __init__(
        self,
        settings: Settings,
        *,
        runner: DockerRunner | None = None,
        process_launcher: DesktopLauncher | None = None,
        wait: Callable[[float], None] = time.sleep,
        environment: Mapping[str, str] | None = None,
        docker_executable: Path | None = None,
        desktop_executable: Path | None = None,
    ):
        self.settings = settings
        self.environment = environment
        self.docker_executable = docker_executable
        self.desktop_executable = desktop_executable
        self.runner = runner or self._run_subprocess
        self.process_launcher = process_launcher or self._launch_desktop
        self.wait = wait

    def _docker_path(self) -> Path | None:
        return self.docker_executable or find_docker_executable(
            self.environment
        )

    def _desktop_path(self) -> Path | None:
        return self.desktop_executable or find_docker_desktop_executable(
            self.environment
        )

    def run(
        self,
        arguments: Sequence[str],
        *,
        timeout_seconds: float = 30.0,
    ) -> DockerCommand:
        executable = self._docker_path()
        if executable is None:
            raise FileNotFoundError(
                "Docker Desktop is not installed. Install it from the official "
                "Docker installer, accept its terms, and return to Setup."
            )
        return self.runner(
            [os.fspath(executable), *arguments],
            timeout_seconds,
        )

    def status(self) -> DockerDesktopStatus:
        executable = self._docker_path()
        desktop = self._desktop_path()
        if executable is None:
            return DockerDesktopStatus(
                installed=False,
                reachable=False,
                can_start=False,
                detail="Docker Desktop is not installed.",
                version=None,
                executable=None,
                desktop_executable=(
                    str(desktop) if desktop is not None else None
                ),
            )
        result = self.run(
            ["info", "--format", "{{json .ServerVersion}}"],
            timeout_seconds=5.0,
        )
        if result.returncode != 0:
            detail = (
                result.stderr.strip()
                or result.stdout.strip()
                or "Docker engine is not ready."
            )
            return DockerDesktopStatus(
                installed=True,
                reachable=False,
                can_start=desktop is not None,
                detail=detail[-1000:],
                version=None,
                executable=str(executable),
                desktop_executable=(
                    str(desktop) if desktop is not None else None
                ),
            )
        raw_version = result.stdout.strip()
        try:
            version = str(json.loads(raw_version))
        except json.JSONDecodeError:
            version = raw_version.strip('"') or None
        return DockerDesktopStatus(
            installed=True,
            reachable=True,
            can_start=False,
            detail=f"Docker engine ready ({version or 'version unavailable'}).",
            version=version,
            executable=str(executable),
            desktop_executable=str(desktop) if desktop is not None else None,
        )

    def start(
        self, *, wait_seconds: float | None = None
    ) -> DockerDesktopStatus:
        current = self.status()
        if current.reachable:
            return current
        desktop = self._desktop_path()
        if desktop is None:
            raise FileNotFoundError(
                "Docker Desktop is not installed in a supported location."
            )
        self.process_launcher(desktop)
        timeout = (
            self.settings.grobid_docker_startup_seconds
            if wait_seconds is None
            else wait_seconds
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            current = self.status()
            if current.reachable:
                return current
            self.wait(min(0.5, max(0.0, deadline - time.monotonic())))
        raise TimeoutError(
            "Docker Desktop did not become ready before its "
            f"{timeout:g}-second startup limit."
        )

    @staticmethod
    def _run_subprocess(
        command: Sequence[str], timeout_seconds: float
    ) -> DockerCommand:
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run(
                list(command),
                check=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                creationflags=creationflags,
            )
        except subprocess.TimeoutExpired as exc:
            return DockerCommand(
                returncode=124,
                stdout=str(exc.stdout or "")[-2000:],
                stderr=f"Docker command timed out after {timeout_seconds:g}s.",
            )
        return DockerCommand(
            returncode=result.returncode,
            stdout=result.stdout[-4000:],
            stderr=result.stderr[-4000:],
        )

    @staticmethod
    def _launch_desktop(executable: Path) -> subprocess.Popen[bytes]:
        creationflags = 0
        if os.name == "nt":
            creationflags = (
                subprocess.CREATE_NO_WINDOW
                | subprocess.CREATE_NEW_PROCESS_GROUP
            )
        return subprocess.Popen(
            [os.fspath(executable)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=os.name != "nt",
            creationflags=creationflags,
        )


class GrobidDockerManager:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        docker: DockerDesktopManager | None = None,
        wait: Callable[[float], None] = time.sleep,
    ):
        self.settings = settings
        self.transport = transport
        self.docker = docker or DockerDesktopManager(settings, wait=wait)
        self.wait = wait
        self._warmed = False

    @property
    def base_url(self) -> str:
        return self.settings.grobid_url.rstrip("/")

    def _probe(self) -> tuple[bool, str | None, str | None, str]:
        try:
            with httpx.Client(timeout=2.0, transport=self.transport) as client:
                alive = client.get(f"{self.base_url}/api/isalive")
                alive.raise_for_status()
                response = client.get(f"{self.base_url}/api/version")
                response.raise_for_status()
                version, revision = _parse_version_response(response.text)
        except (httpx.HTTPError, OSError, SidecarError) as exc:
            return False, None, None, f"{type(exc).__name__}: {exc}"
        if version != EXPECTED_GROBID_VERSION:
            return (
                False,
                version,
                revision,
                f"Version mismatch: expected {EXPECTED_GROBID_VERSION}, found {version}",
            )
        if revision != EXPECTED_GROBID_REVISION:
            return (
                False,
                version,
                revision,
                (
                    "Revision mismatch: expected "
                    f"{EXPECTED_GROBID_REVISION}, found {revision}"
                ),
            )
        return True, version, revision, f"ready ({version}, revision {revision})"

    def _certification_marker(self) -> Path:
        return (
            self.settings.data_dir.resolve()
            / "local-runtime"
            / "grobid-fulltext-ready.json"
        )

    def _is_certified(self) -> bool:
        try:
            payload = json.loads(
                self._certification_marker().read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return False
        return (
            payload.get("image") == GROBID_DOCKER_IMAGE
            and payload.get("version") == EXPECTED_GROBID_VERSION
            and payload.get("revision") == EXPECTED_GROBID_REVISION
        )

    def _record_certification(self) -> None:
        marker = self._certification_marker()
        marker.parent.mkdir(parents=True, exist_ok=True)
        temporary = marker.with_name(
            f"{marker.name}.{uuid.uuid4().hex}.tmp"
        )
        temporary.write_text(
            json.dumps(
                {
                    "format": "verified-rag-grobid-fulltext-ready-v1",
                    "image": GROBID_DOCKER_IMAGE,
                    "version": EXPECTED_GROBID_VERSION,
                    "revision": EXPECTED_GROBID_REVISION,
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        temporary.replace(marker)

    def _image_id(self) -> str | None:
        result = self.docker.run(
            ["image", "inspect", GROBID_DOCKER_IMAGE, "--format", "{{.Id}}"],
            timeout_seconds=15.0,
        )
        if result.returncode != 0:
            return None
        return result.stdout.strip() or None

    def _container_image_id(self) -> str | None:
        result = self.docker.run(
            [
                "container",
                "inspect",
                GROBID_DOCKER_CONTAINER,
                "--format",
                "{{.Image}}",
            ],
            timeout_seconds=10.0,
        )
        if result.returncode != 0:
            return None
        return result.stdout.strip() or None

    def status(self) -> GrobidSidecarStatus:
        reachable, version, revision, detail = self._probe()
        docker_status = self.docker.status()
        image_id: str | None = None
        container_image_id: str | None = None
        if docker_status.reachable:
            image_id = self._image_id()
            container_image_id = self._container_image_id()
        managed = (
            reachable
            and image_id is not None
            and container_image_id == image_id
        )
        if not reachable:
            if not docker_status.installed:
                detail = "Docker Desktop is required before GROBID can start."
            elif not docker_status.reachable:
                detail = "Docker Desktop is installed but its engine is not ready."
            elif image_id is None:
                detail = "The pinned GROBID image has not been downloaded."
            elif container_image_id not in {None, image_id}:
                detail = (
                    "The managed GROBID container name is occupied by an "
                    "unapproved image."
                )
            elif container_image_id == image_id:
                context = self.failure_context()
                if context and "container_status=running" in context:
                    detail = (
                        "The pinned GROBID container is running and still "
                        "initializing its full-text service. Wait for the "
                        "current Start operation; do not start it again. "
                        f"{context}"
                    )
                elif context and (
                    "oom_killed=True" in context
                    or "exit_code=0" not in context
                ):
                    detail = (
                        "The pinned GROBID container stopped unexpectedly. "
                        "Use Start once to retry; if it stops again, include "
                        "this diagnostic in the bug report. "
                        f"{context}"
                    )
                else:
                    detail = (
                        "The pinned GROBID parser is installed and stopped. "
                        "It starts automatically when a paper is uploaded."
                    )
        return GrobidSidecarStatus(
            installed=image_id is not None,
            reachable=reachable,
            can_start=docker_status.reachable and not reachable,
            managed=managed,
            ownership="managed" if managed else "external" if reachable else "none",
            version=version,
            detail=detail,
            root=None,
            certification_id=(
                GROBID_DOCKER_CERTIFICATION_ID
                if image_id is not None
                and container_image_id in {None, image_id}
                and self._is_certified()
                else None
            ),
            accuracy_contract=SIDECAR_ACCURACY_CONTRACT,
            revision=revision,
        )

    def _validate_endpoint(self) -> None:
        parsed = urlparse(self.base_url)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.port != 8070
        ):
            raise SidecarError(
                "Managed Docker GROBID must bind to loopback port 8070."
            )

    def _warmup(self, *, deadline: float) -> None:
        if self._warmed and self._is_certified():
            return
        last_error = "no full-text response"
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                with httpx.Client(
                    timeout=min(self.settings.grobid_timeout_seconds, remaining),
                    transport=self.transport,
                ) as client:
                    response = client.post(
                        f"{self.base_url}/api/processFulltextDocument",
                        files={
                            "input": (
                                "verified-rag-warmup.pdf",
                                _grobid_warmup_pdf(),
                                "application/pdf",
                            )
                        },
                        data={"segmentSentences": "1"},
                    )
                    response.raise_for_status()
                    if not response.content:
                        raise SidecarError(
                            "GROBID returned an empty full-text warmup response."
                        )
                self._warmed = True
                self._record_certification()
                return
            except httpx.HTTPStatusError as exc:
                last_error = f"HTTP {exc.response.status_code}"
                if exc.response.status_code < 500:
                    raise SidecarError(
                        "GROBID rejected its packaged readiness PDF: "
                        f"{last_error}"
                    ) from exc
            except (httpx.TransportError, OSError, SidecarError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            self.wait(min(0.5, max(0.0, deadline - time.monotonic())))
        raise TimeoutError(
            "GROBID passed its liveness check but its full-text parser did not "
            "finish warming before the startup limit. Last failure: "
            f"{last_error}"
        )

    def _pull_image(self) -> None:
        result = self.docker.run(
            ["pull", GROBID_DOCKER_IMAGE],
            timeout_seconds=self.settings.grobid_docker_pull_seconds,
        )
        if result.returncode != 0:
            raise SidecarError(
                "Docker could not download the pinned GROBID image: "
                + (result.stderr.strip() or result.stdout.strip())[-2000:]
            )
        if self._image_id() is None:
            raise SidecarError(
                "The downloaded GROBID image does not match the pinned digest."
            )

    def _start_container(self) -> None:
        container_image = self._container_image_id()
        approved_image = self._image_id()
        if approved_image is None:
            raise SidecarError("The pinned GROBID image is not installed.")
        if container_image is not None and container_image != approved_image:
            raise SidecarError(
                f"Container {GROBID_DOCKER_CONTAINER} already exists with an "
                "unapproved image. Remove or rename it explicitly before retrying."
            )
        if container_image == approved_image:
            result = self.docker.run(
                ["start", GROBID_DOCKER_CONTAINER],
                timeout_seconds=60.0,
            )
        else:
            memory = f"{self.settings.grobid_docker_memory_mb}m"
            result = self.docker.run(
                [
                    "run",
                    "--detach",
                    "--name",
                    GROBID_DOCKER_CONTAINER,
                    "--label",
                    f"{MANAGED_LABEL}=true",
                    "--label",
                    f"{IMAGE_LABEL}={GROBID_DOCKER_IMAGE_DIGEST}",
                    "--init",
                    "--restart",
                    "unless-stopped",
                    "--memory",
                    memory,
                    "--memory-swap",
                    memory,
                    "--cpus",
                    f"{self.settings.grobid_docker_cpus:g}",
                    "--pids-limit",
                    "256",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges=true",
                    "--ulimit",
                    "core=0",
                    "--ulimit",
                    "nofile=1024:2048",
                    "--publish",
                    "127.0.0.1:8070:8070",
                    GROBID_DOCKER_IMAGE,
                ],
                timeout_seconds=120.0,
            )
        if result.returncode != 0:
            raise SidecarError(
                "Docker could not start the managed GROBID container: "
                + (result.stderr.strip() or result.stdout.strip())[-2000:]
            )

    def start(self, *, wait_seconds: float | None = None) -> GrobidSidecarStatus:
        with _GROBID_LIFECYCLE_LOCK:
            return self._start_locked(wait_seconds=wait_seconds)

    def _start_locked(
        self,
        *,
        wait_seconds: float | None = None,
    ) -> GrobidSidecarStatus:
        self._validate_endpoint()
        timeout = (
            self.settings.grobid_docker_startup_seconds
            if wait_seconds is None
            else wait_seconds
        )
        current = self.status()
        if current.reachable:
            if current.managed:
                self._warmup(deadline=time.monotonic() + timeout)
                return self.status()
            return current
        self.docker.start()
        if self._image_id() is None:
            self._pull_image()
        self._start_container()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            current = self.status()
            if current.reachable:
                self._warmup(deadline=deadline)
                return self.status()
            self.wait(min(0.5, max(0.0, deadline - time.monotonic())))
        raise TimeoutError(
            "The managed GROBID container did not become ready before its "
            f"{timeout:g}-second startup limit."
        )

    def start_if_installed(self) -> GrobidSidecarStatus:
        current = self.status()
        if not current.installed:
            return current
        return self.start()

    def invalidate(self) -> None:
        with _GROBID_LIFECYCLE_LOCK:
            self._warmed = False
            try:
                self._certification_marker().unlink(missing_ok=True)
            except OSError:
                pass

    def failure_context(self) -> str | None:
        try:
            result = self.docker.run(
                [
                    "container",
                    "inspect",
                    GROBID_DOCKER_CONTAINER,
                    "--format",
                    (
                        '{"state":{{json .State}},"restart_count":'
                        "{{.RestartCount}},"
                        '"memory_limit":{{.HostConfig.Memory}}}'
                    ),
                ],
                timeout_seconds=10.0,
            )
        except (FileNotFoundError, OSError, subprocess.SubprocessError):
            return None
        if result.returncode != 0 or not result.stdout.strip():
            return None
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            return result.stdout.strip()[-1000:]
        state = payload.get("state")
        state = state if isinstance(state, dict) else {}
        return (
            f"container_status={state.get('Status', 'unknown')}; "
            f"oom_killed={bool(state.get('OOMKilled', False))}; "
            f"exit_code={state.get('ExitCode', 'unknown')}; "
            f"restart_count={payload.get('restart_count', 'unknown')}; "
            f"memory_limit_bytes={payload.get('memory_limit', 'unknown')}"
        )

    def stop(self, *, timeout_seconds: float = 10.0) -> None:
        with _GROBID_LIFECYCLE_LOCK:
            self._stop_locked(timeout_seconds=timeout_seconds)

    def _stop_locked(self, *, timeout_seconds: float = 10.0) -> None:
        self._warmed = False
        try:
            approved_image = self._image_id()
            container_image = self._container_image_id()
        except (FileNotFoundError, OSError, subprocess.SubprocessError):
            return
        if approved_image is None or container_image != approved_image:
            return
        result = self.docker.run(
            [
                "stop",
                "--time",
                str(max(1, math.ceil(timeout_seconds))),
                GROBID_DOCKER_CONTAINER,
            ],
            timeout_seconds=max(5.0, timeout_seconds + 5.0),
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            if "is not running" not in detail.lower():
                raise SidecarError(
                    "Docker could not stop the managed GROBID container: "
                    + detail[-2000:]
                )
