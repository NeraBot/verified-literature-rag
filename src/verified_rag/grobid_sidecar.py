from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urlparse

import httpx

if TYPE_CHECKING:
    from verified_rag.config import Settings


SIDECAR_FORMAT = "verified-rag-grobid-sidecar-v1"
SIDECAR_ACCURACY_CONTRACT = "grobid-0.9.0-full-certified-local-service"
SIDECAR_MANIFEST_NAME = "sidecar-manifest.json"
EXPECTED_GROBID_VERSION = "0.9.0"
EXPECTED_GROBID_REVISION = "0.9.0"
WINDOWS_PLATFORM = "windows-x64"


class SidecarError(RuntimeError):
    """Raised when a managed parser sidecar violates its runtime contract."""


class ManagedProcess(Protocol):
    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...


@dataclass(frozen=True)
class GrobidSidecarManifest:
    version: str
    revision: str
    platform: str
    accuracy_contract: str
    certified: bool
    certification_id: str
    entrypoint: str
    java_home: str
    grobid_home: str
    critical_sha256: dict[str, str]

    @classmethod
    def load(cls, path: Path) -> GrobidSidecarManifest:
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise SidecarError(f"Could not read the sidecar manifest: {exc}") from exc
        if payload.get("format") != SIDECAR_FORMAT:
            raise SidecarError("The parser sidecar manifest format is unsupported.")
        checksums = payload.get("critical_sha256")
        if not isinstance(checksums, dict) or not checksums:
            raise SidecarError("The parser sidecar manifest has no critical checksums.")
        return cls(
            version=str(payload.get("version", "")),
            revision=str(payload.get("revision", "")),
            platform=str(payload.get("platform", "")),
            accuracy_contract=str(payload.get("accuracy_contract", "")),
            certified=payload.get("certified") is True,
            certification_id=str(payload.get("certification_id", "")),
            entrypoint=str(payload.get("entrypoint", "")),
            java_home=str(payload.get("java_home", "")),
            grobid_home=str(payload.get("grobid_home", "")),
            critical_sha256={
                str(relative): str(digest).lower()
                for relative, digest in checksums.items()
            },
        )

    def public_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload.pop("critical_sha256", None)
        payload["format"] = SIDECAR_FORMAT
        return payload


@dataclass(frozen=True)
class GrobidSidecarInstallation:
    root: Path
    manifest: GrobidSidecarManifest
    entrypoint: Path
    java_home: Path
    grobid_home: Path


@dataclass(frozen=True)
class GrobidSidecarStatus:
    installed: bool
    reachable: bool
    can_start: bool
    managed: bool
    ownership: str
    version: str | None
    detail: str
    root: str | None
    certification_id: str | None
    accuracy_contract: str
    revision: str | None = None

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _is_loopback_url(url: str) -> bool:
    parsed = urlparse(url)
    return (
        parsed.scheme in {"http", "https"}
        and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    )


def _contained_path(root: Path, relative: str, *, label: str) -> Path:
    if not relative or Path(relative).is_absolute():
        raise SidecarError(f"The sidecar {label} must be a relative path.")
    resolved_root = root.resolve()
    resolved = (resolved_root / relative).resolve()
    if not resolved.is_relative_to(resolved_root):
        raise SidecarError(f"The sidecar {label} escapes its installation root.")
    return resolved


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _parse_version_response(content: str) -> tuple[str, str]:
    text = content.strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text, text
    if not isinstance(payload, dict):
        raise SidecarError("GROBID returned an invalid version response.")
    version = str(payload.get("version", "")).strip()
    revision = str(payload.get("revision", "")).strip()
    if not version or not revision:
        raise SidecarError("GROBID did not report both version and revision.")
    return version, revision


def sidecar_search_roots(
    settings: Settings,
    *,
    executable: Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> tuple[Path, ...]:
    roots: list[Path] = []
    if settings.grobid_sidecar_dir is not None:
        roots.append(settings.grobid_sidecar_dir.expanduser())
    env = environment if environment is not None else os.environ
    configured = env.get("VRAG_GROBID_SIDECAR_DIR")
    if configured:
        roots.append(Path(configured).expanduser())
    binary = executable or Path(sys.executable)
    roots.append(binary.resolve().parent / "runtime" / "grobid")
    roots.append(settings.data_dir.resolve().parent / "runtime" / "grobid")
    unique: list[Path] = []
    for root in roots:
        resolved = root.resolve()
        if resolved not in unique:
            unique.append(resolved)
    return tuple(unique)


def load_sidecar_installation(root: Path) -> GrobidSidecarInstallation:
    resolved_root = root.resolve()
    manifest = GrobidSidecarManifest.load(resolved_root / SIDECAR_MANIFEST_NAME)
    if manifest.version != EXPECTED_GROBID_VERSION:
        raise SidecarError(
            f"Expected GROBID {EXPECTED_GROBID_VERSION}, found {manifest.version or 'unknown'}."
        )
    if manifest.revision != EXPECTED_GROBID_REVISION:
        raise SidecarError(
            "Expected GROBID revision "
            f"{EXPECTED_GROBID_REVISION}, found {manifest.revision or 'unknown'}."
        )
    if manifest.platform != WINDOWS_PLATFORM:
        raise SidecarError(
            f"Expected a {WINDOWS_PLATFORM} sidecar, found {manifest.platform or 'unknown'}."
        )
    if manifest.accuracy_contract != SIDECAR_ACCURACY_CONTRACT:
        raise SidecarError("The parser sidecar accuracy contract is not accepted.")
    if not manifest.certified or not manifest.certification_id:
        raise SidecarError("The parser sidecar has not passed fidelity certification.")

    entrypoint = _contained_path(
        resolved_root, manifest.entrypoint, label="entrypoint"
    )
    java_home = _contained_path(
        resolved_root, manifest.java_home, label="Java runtime"
    )
    grobid_home = _contained_path(
        resolved_root, manifest.grobid_home, label="GROBID home"
    )
    if not entrypoint.is_file():
        raise SidecarError("The parser sidecar entrypoint is missing.")
    if not (java_home / "bin" / "java.exe").is_file():
        raise SidecarError("The parser sidecar private Java runtime is missing.")
    if not (grobid_home / "config" / "grobid.yaml").is_file():
        raise SidecarError("The parser sidecar GROBID home is incomplete.")

    for relative, expected in manifest.critical_sha256.items():
        artifact = _contained_path(
            resolved_root, relative, label="critical checksum path"
        )
        if not artifact.is_file():
            raise SidecarError(f"Critical parser artifact is missing: {relative}")
        actual = _sha256(artifact)
        if actual != expected:
            raise SidecarError(
                f"Critical parser artifact checksum mismatch: {relative}"
            )
    return GrobidSidecarInstallation(
        root=resolved_root,
        manifest=manifest,
        entrypoint=entrypoint,
        java_home=java_home,
        grobid_home=grobid_home,
    )


class GrobidSidecarManager:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        process_launcher: Callable[
            [GrobidSidecarInstallation, Path, Mapping[str, str]], ManagedProcess
        ]
        | None = None,
        wait: Callable[[float], None] = time.sleep,
        executable: Path | None = None,
        environment: Mapping[str, str] | None = None,
    ):
        self.settings = settings
        self.transport = transport
        self.process_launcher = process_launcher or self._launch
        self.wait = wait
        self.executable = executable
        self.environment = environment
        self._process: ManagedProcess | None = None
        self._installation: GrobidSidecarInstallation | None = None
        self._discovery_error: str | None = None
        self._lock = RLock()

    @property
    def base_url(self) -> str:
        return self.settings.grobid_url.rstrip("/")

    def discover(self) -> GrobidSidecarInstallation | None:
        if not self.settings.grobid_managed_sidecar_enabled:
            return None
        if self._installation is not None:
            return self._installation
        self._discovery_error = None
        for root in sidecar_search_roots(
            self.settings,
            executable=self.executable,
            environment=self.environment,
        ):
            manifest_path = root / SIDECAR_MANIFEST_NAME
            if not manifest_path.is_file():
                continue
            try:
                self._installation = load_sidecar_installation(root)
            except SidecarError as exc:
                self._discovery_error = str(exc)
                return None
            return self._installation
        return None

    def _probe(self) -> tuple[bool, str | None, str | None, str]:
        try:
            with httpx.Client(timeout=2.0, transport=self.transport) as client:
                alive = client.get(f"{self.base_url}/api/isalive")
                alive.raise_for_status()
                version_response = client.get(f"{self.base_url}/api/version")
                version_response.raise_for_status()
                version, revision = _parse_version_response(
                    version_response.text
                )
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

    def status(self) -> GrobidSidecarStatus:
        with self._lock:
            installation = self.discover()
            reachable, version, revision, detail = self._probe()
            owned = self._process is not None and self._process.poll() is None
            if self._discovery_error and not reachable:
                detail = self._discovery_error
            ownership = "managed" if owned else "external" if reachable else "none"
            return GrobidSidecarStatus(
                installed=installation is not None,
                reachable=reachable,
                can_start=installation is not None and not reachable,
                managed=owned,
                ownership=ownership,
                version=version,
                detail=detail,
                root=str(installation.root) if installation else None,
                certification_id=(
                    installation.manifest.certification_id
                    if installation is not None
                    else None
                ),
                accuracy_contract=SIDECAR_ACCURACY_CONTRACT,
                revision=revision,
            )

    def start(self, *, wait_seconds: float | None = None) -> GrobidSidecarStatus:
        if not _is_loopback_url(self.base_url):
            raise SidecarError("Managed GROBID may bind to loopback only.")
        with self._lock:
            current = self.status()
            if current.reachable:
                return current
            installation = self.discover()
            if installation is None:
                raise FileNotFoundError(
                    self._discovery_error
                    or "A certified GROBID sidecar is not installed."
                )
            if self._process is not None and self._process.poll() is None:
                process = self._process
            else:
                log_path = self._prepare_log()
                environment = self._sidecar_environment(installation)
                process = self.process_launcher(
                    installation, log_path, environment
                )
                self._process = process

        timeout = (
            self.settings.grobid_sidecar_startup_seconds
            if wait_seconds is None
            else wait_seconds
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process.poll() is not None:
                with self._lock:
                    if self._process is process:
                        self._process = None
                raise SidecarError(
                    "The managed GROBID sidecar exited during startup. "
                    f"Review {self._log_path()}."
                )
            current = self.status()
            if current.reachable:
                return current
            self.wait(min(0.25, max(0.0, deadline - time.monotonic())))
        self.stop()
        raise TimeoutError(
            "The managed GROBID sidecar did not become ready before its "
            f"{timeout:g}-second startup limit. Review {self._log_path()}."
        )

    def start_if_installed(self) -> GrobidSidecarStatus:
        current = self.status()
        if current.reachable or not current.installed:
            return current
        return self.start()

    def stop(self, *, timeout_seconds: float = 10.0) -> None:
        with self._lock:
            process = self._process
            self._process = None
        if process is None or process.poll() is not None:
            return
        if os.name == "nt" and isinstance(process, subprocess.Popen):
            subprocess.run(
                [
                    "taskkill.exe",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                ],
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                process.wait(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5.0)
            return
        process.terminate()
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5.0)

    def _log_path(self) -> Path:
        return self.settings.data_dir.resolve() / "logs" / "grobid-sidecar.log"

    def _prepare_log(self) -> Path:
        log_path = self._log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if (
            log_path.is_file()
            and log_path.stat().st_size > self.settings.grobid_sidecar_log_max_bytes
        ):
            rotated = log_path.with_suffix(".previous.log")
            if rotated.exists():
                rotated.unlink()
            log_path.replace(rotated)
        return log_path

    def _sidecar_environment(
        self, installation: GrobidSidecarInstallation
    ) -> dict[str, str]:
        environment = dict(os.environ)
        environment.update(
            {
                "JAVA_HOME": str(installation.java_home),
                "GROBID_HOME": str(installation.grobid_home),
                "JAVA_OPTS": (
                    f"-Xms256m -Xmx{self.settings.grobid_sidecar_memory_mb}m "
                    "-Djava.awt.headless=true"
                ),
            }
        )
        environment["PATH"] = (
            str(installation.java_home / "bin")
            + os.pathsep
            + environment.get("PATH", "")
        )
        return environment

    @staticmethod
    def _launch(
        installation: GrobidSidecarInstallation,
        log_path: Path,
        environment: Mapping[str, str],
    ) -> subprocess.Popen[bytes]:
        entrypoint = installation.entrypoint
        suffix = entrypoint.suffix.lower()
        if os.name == "nt" and suffix in {".bat", ".cmd"}:
            command = [
                os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
                "/d",
                "/s",
                "/c",
                f'""{entrypoint}""',
            ]
        else:
            command = [os.fspath(entrypoint)]
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        log_handle = log_path.open("ab", buffering=0)
        try:
            return subprocess.Popen(
                command,
                cwd=installation.root,
                env=dict(environment),
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=os.name != "nt",
                creationflags=creationflags,
            )
        finally:
            log_handle.close()
