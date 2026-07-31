from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock, Thread
from typing import TYPE_CHECKING, Protocol

import httpx

from verified_rag.grobid_docker import (
    DOCKER_DESKTOP_DOWNLOAD_URL,
    GROBID_DOCKER_IMAGE,
    DockerDesktopManager,
    GrobidDockerManager,
)
from verified_rag.grobid_sidecar import (
    SIDECAR_ACCURACY_CONTRACT,
    GrobidSidecarStatus,
    SidecarError,
)
from verified_rag.model_profiles import hardware_snapshot

if TYPE_CHECKING:
    from verified_rag.config import Settings


OLLAMA_WINDOWS_DOWNLOAD_URL = "https://ollama.com/download/windows"
GROBID_DOCKER_GUIDANCE_URL = (
    "https://grobid.readthedocs.io/en/latest/getting_started/"
)


class GrobidManager(Protocol):
    def status(self) -> GrobidSidecarStatus: ...

    def start(self) -> GrobidSidecarStatus: ...

    def stop(self, *, timeout_seconds: float = 10.0) -> None: ...


@dataclass(frozen=True)
class DependencyStatus:
    dependency_id: str
    label: str
    endpoint: str
    reachable: bool
    installed: bool | None
    detail: str
    action_label: str
    action_url: str
    can_start: bool
    managed: bool = False
    managed_installation: bool = False
    ownership: str = "none"
    version: str | None = None
    certification_id: str | None = None


def find_ollama_executable(
    environment: dict[str, str] | None = None,
) -> Path | None:
    env = environment if environment is not None else dict(os.environ)
    on_path = shutil.which("ollama", path=env.get("PATH"))
    candidates = [Path(on_path)] if on_path else []
    local_app_data = env.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(
            Path(local_app_data) / "Programs" / "Ollama" / "ollama.exe"
        )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


class DependencyBootstrapService:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        ollama_executable: Path | None = None,
        process_launcher: Callable[[Path], object] | None = None,
        grobid_sidecar: GrobidManager | None = None,
        docker_manager: DockerDesktopManager | None = None,
        wait: Callable[[float], None] = time.sleep,
    ):
        self.settings = settings
        self.transport = transport
        self.ollama_executable = ollama_executable
        self.process_launcher = process_launcher or self._launch_ollama
        self.docker_manager = docker_manager or DockerDesktopManager(
            settings,
            wait=wait,
        )
        self.grobid_sidecar = grobid_sidecar or GrobidDockerManager(
            settings,
            transport=transport,
            docker=self.docker_manager,
            wait=wait,
        )
        self.wait = wait
        self._grobid_start_lock = Lock()
        self._grobid_starting = False
        self._grobid_started_at: float | None = None
        self._grobid_start_error: str | None = None

    @property
    def ollama_base_url(self) -> str:
        return self.settings.llm_base_url.rstrip("/").removesuffix("/v1")

    def _ollama_path(self) -> Path | None:
        return self.ollama_executable or find_ollama_executable()

    def _probe_ollama(self) -> DependencyStatus:
        executable = self._ollama_path()
        endpoint = f"{self.ollama_base_url}/api/tags"
        try:
            with httpx.Client(timeout=2.0, transport=self.transport) as client:
                response = client.get(endpoint)
                response.raise_for_status()
        except (httpx.HTTPError, OSError) as exc:
            reachable = False
            detail = f"{type(exc).__name__}: {exc}"
        else:
            reachable = True
            detail = f"HTTP {response.status_code}"
        return DependencyStatus(
            dependency_id="ollama",
            label="Ollama",
            endpoint=endpoint,
            reachable=reachable,
            installed=executable is not None,
            detail=detail,
            action_label="Download Ollama for Windows",
            action_url=OLLAMA_WINDOWS_DOWNLOAD_URL,
            can_start=not reachable and executable is not None,
        )

    def _probe_grobid(self) -> DependencyStatus:
        endpoint = f"{self.settings.grobid_url.rstrip('/')}/api/isalive"
        sidecar = self.grobid_sidecar.status()
        detail = sidecar.detail
        if self._grobid_starting:
            detail = (
                "GROBID startup is already running. The initial image download "
                "and model warmup can take several minutes; do not click Start "
                "again."
            )
        return DependencyStatus(
            dependency_id="grobid",
            label="GROBID 0.9.0 local service",
            endpoint=endpoint,
            reachable=sidecar.reachable,
            installed=sidecar.installed or sidecar.reachable,
            detail=detail,
            action_label="Open parser setup and troubleshooting guide",
            action_url=GROBID_DOCKER_GUIDANCE_URL,
            can_start=sidecar.can_start,
            managed=sidecar.managed,
            managed_installation=sidecar.installed,
            ownership=sidecar.ownership,
            version=sidecar.version,
            certification_id=sidecar.certification_id,
        )

    def _grobid_operation(
        self,
        dependency: DependencyStatus,
    ) -> dict[str, object]:
        if self._grobid_starting:
            if not dependency.installed:
                phase_id = "download_image"
                phase_label = "Download pinned parser image"
                phase_index = 1
                phase_detail = (
                    "Downloading the digest-pinned full GROBID image. This is "
                    "normally the longest first-run transfer."
                )
            elif not dependency.reachable:
                phase_id = "initialize_models"
                phase_label = "Start container and load parser models"
                phase_index = 2
                phase_detail = (
                    "The local container is loading GROBID's full neural and "
                    "Wapiti model set. It has not opened port 8070 yet."
                )
            else:
                phase_id = "verify_fulltext"
                phase_label = "Verify full-text extraction"
                phase_index = 3
                phase_detail = (
                    "GROBID is reachable. The app is processing a packaged "
                    "PDF before certifying the parser."
                )
            state = "starting"
        elif self._grobid_start_error:
            state = "failed"
            phase_id = "failed"
            phase_label = "Parser startup failed"
            phase_index = 0
            phase_detail = self._grobid_start_error
        elif dependency.reachable or dependency.certification_id is not None:
            state = "ready"
            phase_id = "complete"
            phase_label = "Parser installed and verified"
            phase_index = 3
            phase_detail = (
                "The pinned parser passed its full-text readiness check and "
                "is available on demand."
            )
        else:
            state = "idle"
            phase_id = "not_started"
            phase_label = "Parser setup has not started"
            phase_index = 0
            phase_detail = dependency.detail
        return {
            "state": state,
            "phase_id": phase_id,
            "phase_label": phase_label,
            "phase_detail": phase_detail,
            "phase_index": phase_index,
            "phase_total": 3,
            "elapsed_seconds": (
                max(0.0, time.monotonic() - self._grobid_started_at)
                if self._grobid_starting
                and self._grobid_started_at is not None
                else None
            ),
            "error": self._grobid_start_error,
        }

    def _probe_docker(self) -> DependencyStatus:
        status = self.docker_manager.status()
        return DependencyStatus(
            dependency_id="docker",
            label="Docker Desktop",
            endpoint="docker://local-engine",
            reachable=status.reachable,
            installed=status.installed,
            detail=status.detail,
            action_label="Install Docker Desktop for Windows",
            action_url=DOCKER_DESKTOP_DOWNLOAD_URL,
            can_start=status.can_start,
            managed=True,
            managed_installation=status.installed,
            ownership="managed" if status.reachable else "none",
            version=status.version,
        )

    def status(self) -> dict[str, object]:
        dependencies = (
            self._probe_docker(),
            self._probe_ollama(),
            self._probe_grobid(),
        )
        docker = dependencies[0]
        grobid = dependencies[2]
        blockers = [
            dependency.dependency_id
            for dependency in dependencies
            if not dependency.reachable
            and not (
                dependency.dependency_id == "grobid"
                and dependency.installed
                and dependency.certification_id is not None
                and docker.reachable
            )
        ]
        return {
            "format": "verified-rag-dependency-bootstrap-v1",
            "local_only": self.settings.local_inference_only,
            "ready": not blockers and self.settings.local_inference_only,
            "blockers": blockers,
            "system": hardware_snapshot(self.settings),
            "dependencies": [asdict(item) for item in dependencies],
            "automatic_install": False,
            "docker_install_user_consent_required": True,
            "managed_sidecar_supported": False,
            "managed_docker_grobid_supported": True,
            "grobid_on_demand": True,
            "operations": {
                "grobid": self._grobid_operation(grobid)
            },
            "grobid_docker_image": GROBID_DOCKER_IMAGE,
            "grobid_accuracy_contract": SIDECAR_ACCURACY_CONTRACT,
        }

    def start_ollama(self, *, wait_seconds: float = 10.0) -> dict[str, object]:
        current = self._probe_ollama()
        if current.reachable:
            return self.status()
        executable = self._ollama_path()
        if executable is None:
            raise FileNotFoundError(
                "Ollama is not installed. Use the official Windows installer first."
            )
        self.process_launcher(executable)
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            result = self._probe_ollama()
            if result.reachable:
                return self.status()
            self.wait(min(0.25, max(0.0, deadline - time.monotonic())))
        raise TimeoutError(
            "Ollama was started but its local API did not become ready in time."
        )

    def start_grobid(self) -> dict[str, object]:
        current = self._probe_grobid()
        if current.reachable:
            return self.status()
        if not current.can_start:
            raise FileNotFoundError(current.detail)
        if not self._grobid_start_lock.acquire(blocking=False):
            return self.status()
        self._grobid_starting = True
        self._grobid_started_at = time.monotonic()
        self._grobid_start_error = None
        Thread(
            target=self._run_grobid_start,
            name="verified-rag-grobid-start",
            daemon=True,
        ).start()
        return self.status()

    def _run_grobid_start(self) -> None:
        try:
            if isinstance(self.grobid_sidecar, GrobidDockerManager):
                self.grobid_sidecar.start(
                    wait_seconds=max(
                        600.0,
                        self.settings.grobid_docker_startup_seconds,
                    )
                )
            else:
                self.grobid_sidecar.start()
        except (FileNotFoundError, OSError, TimeoutError, SidecarError) as exc:
            self._grobid_start_error = f"{type(exc).__name__}: {exc}"
        finally:
            self._grobid_starting = False
            self._grobid_started_at = None
            self._grobid_start_lock.release()

    def start_docker(self) -> dict[str, object]:
        self.docker_manager.start()
        return self.status()

    @staticmethod
    def _launch_ollama(executable: Path) -> subprocess.Popen[bytes]:
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        return subprocess.Popen(
            [os.fspath(executable), "serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=os.name != "nt",
            creationflags=creationflags,
        )
