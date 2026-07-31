from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
import webbrowser
from collections.abc import Callable, MutableMapping
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Event, Thread
from typing import Protocol

import httpx
import uvicorn

from verified_rag.api import create_app
from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database
from verified_rag.grobid_docker import DockerDesktopManager, GrobidDockerManager
from verified_rag.grobid_sidecar import SidecarError
from verified_rag.library_reset import apply_pending_library_reset

APP_DIRECTORY_NAME = "VerifiedLiteratureRAG"
ALPHA_READINESS_FORMAT = "verified-rag-alpha-readiness-v4"


class WorkerLike(Protocol):
    def run_once(self) -> object | None: ...


@dataclass(frozen=True)
class DependencyProbe:
    dependency: str
    url: str
    reachable: bool
    detail: str


def default_alpha_data_dir(
    environment: MutableMapping[str, str] | None = None,
    *,
    platform_name: str | None = None,
) -> Path:
    env = environment if environment is not None else os.environ
    configured = env.get("VRAG_DATA_DIR")
    if configured:
        return Path(configured).expanduser().resolve()

    platform = platform_name or sys.platform
    if platform == "win32":
        root = env.get("LOCALAPPDATA")
        if root:
            return (Path(root) / APP_DIRECTORY_NAME / "data").resolve()
        return (
            Path.home() / "AppData" / "Local" / APP_DIRECTORY_NAME / "data"
        ).resolve()

    xdg_root = env.get("XDG_DATA_HOME")
    root = Path(xdg_root).expanduser() if xdg_root else Path.home() / ".local" / "share"
    return (root / "verified-literature-rag").resolve()


def configure_alpha_environment(
    environment: MutableMapping[str, str] | None = None,
    *,
    data_dir: Path | None = None,
) -> Path:
    env = environment if environment is not None else os.environ
    resolved_data_dir = (
        data_dir.expanduser().resolve()
        if data_dir is not None
        else default_alpha_data_dir(env)
    )
    env["VRAG_DATA_DIR"] = str(resolved_data_dir)
    env["VRAG_LOCAL_INFERENCE_ONLY"] = "true"
    env["VRAG_REMOTE_PROCESSING_ENABLED"] = "false"
    env["VRAG_REQUIRE_SELECTED_GENERATION_PROFILE"] = "true"
    env.setdefault(
        "VRAG_DOCLING_RUNTIME_PROFILE",
        select_alpha_docling_profile(),
    )
    return resolved_data_dir


def select_alpha_docling_profile() -> str:
    """Select the locked 8 GiB parser contract without silently falling back."""

    try:
        probe = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.total",
                "--format=csv,noheader,nounits",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=(
                subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            ),
        )
        memory_values = [
            int(value.strip())
            for value in probe.stdout.splitlines()
            if value.strip().isdigit()
        ]
        if memory_values and max(memory_values) >= 8192:
            return "accelerated-hybrid-8g-v1"
    except (FileNotFoundError, OSError, subprocess.SubprocessError, ValueError):
        pass
    return "portable-cpu-8g-v1"


def _ollama_tags_url(settings: Settings) -> str:
    base_url = settings.llm_base_url.rstrip("/").removesuffix("/v1")
    return f"{base_url}/api/tags"


def probe_local_dependencies(
    settings: Settings,
    *,
    transport: httpx.BaseTransport | None = None,
    docker_manager: DockerDesktopManager | None = None,
) -> list[DependencyProbe]:
    docker = docker_manager or DockerDesktopManager(settings)
    docker_status = docker.status()
    probes = [
        DependencyProbe(
            dependency="Docker Desktop",
            url="docker://local-engine",
            reachable=docker_status.reachable,
            detail=docker_status.detail,
        )
    ]
    targets = (
        ("Ollama", _ollama_tags_url(settings)),
        ("GROBID", f"{settings.grobid_url.rstrip('/')}/api/isalive"),
    )
    with httpx.Client(timeout=2.0, transport=transport) as client:
        for dependency, url in targets:
            try:
                response = client.get(url)
                response.raise_for_status()
            except (httpx.HTTPError, OSError) as exc:
                probes.append(
                    DependencyProbe(
                        dependency=dependency,
                        url=url,
                        reachable=False,
                        detail=f"{type(exc).__name__}: {exc}",
                    )
                )
            else:
                probes.append(
                    DependencyProbe(
                        dependency=dependency,
                        url=url,
                        reachable=True,
                        detail=f"HTTP {response.status_code}",
                    )
                )
    return probes


def _print_preflight(data_dir: Path, probes: list[DependencyProbe]) -> None:
    print(f"Verified Literature RAG data: {data_dir}")
    for probe in probes:
        marker = "ready" if probe.reachable else "not available"
        print(f"{probe.dependency}: {marker} ({probe.detail})")
    unavailable = [probe.dependency for probe in probes if not probe.reachable]
    if unavailable:
        print(
            "The application will open so setup and diagnostics remain available. "
            "PDF ingestion or prompting may wait until these local dependencies "
            f"are ready: {', '.join(unavailable)}."
        )


def _existing_instance(base_url: str) -> bool:
    try:
        response = httpx.get(
            f"{base_url}/api/health/alpha",
            timeout=1.0,
        )
        if response.status_code != 200:
            return False
        payload = response.json()
    except (httpx.HTTPError, OSError, ValueError):
        return False
    return payload.get("format") == ALPHA_READINESS_FORMAT


def _port_available(host: str, port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((host, port))
    except OSError:
        return False
    return True


def _open_browser_when_ready(
    base_url: str,
    stop: Event,
    *,
    browser_open: Callable[[str], object],
) -> None:
    deadline = time.monotonic() + 30.0
    while not stop.is_set() and time.monotonic() < deadline:
        try:
            response = httpx.get(base_url, timeout=0.75, follow_redirects=False)
            if response.status_code < 500:
                browser_open(base_url)
                return
        except (httpx.HTTPError, OSError):
            pass
        stop.wait(0.2)


def _worker_loop(worker: WorkerLike, stop: Event, poll_seconds: float) -> None:
    while not stop.is_set():
        try:
            claim = worker.run_once()
        except Exception as exc:  # noqa: BLE001 - launcher keeps diagnostics alive
            print(f"Worker error: {type(exc).__name__}: {exc}")
            stop.wait(max(poll_seconds, 1.0))
            continue
        if claim is None:
            stop.wait(max(poll_seconds, 0.1))


def run_local_alpha(
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    open_browser: bool = True,
    data_dir: Path | None = None,
    poll_seconds: float = 1.0,
    browser_open: Callable[[str], object] = webbrowser.open,
) -> int:
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("The alpha launcher accepts loopback hosts only.")
    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")

    resolved_data_dir = configure_alpha_environment(data_dir=data_dir)
    applied_reset = apply_pending_library_reset(resolved_data_dir)
    if applied_reset is not None:
        print(
            "The scheduled library reset completed. Downloaded models, logs, "
            "and explicit exports were preserved."
        )
    settings = Settings()
    database = Database(settings)
    database.initialize()

    base_url = f"http://{host}:{port}"
    if _existing_instance(base_url):
        print(f"Verified Literature RAG is already running at {base_url}")
        if open_browser:
            browser_open(base_url)
        return 0
    if not _port_available(host, port):
        print(
            f"Cannot start: {host}:{port} is already used by another application.",
            file=sys.stderr,
        )
        return 2

    docker_manager = DockerDesktopManager(settings)
    grobid_sidecar = GrobidDockerManager(
        settings,
        docker=docker_manager,
    )
    try:
        docker_status = docker_manager.status()
        if docker_status.installed and not docker_status.reachable:
            # Keep first launch responsive even when Docker Desktop is still
            # completing its own startup. Setup can continue polling or retry
            # with the full configured startup budget.
            docker_status = docker_manager.start(
                wait_seconds=min(
                    settings.grobid_docker_startup_seconds,
                    30.0,
                )
            )
        if docker_status.reachable:
            print(
                "Docker Desktop: ready "
                f"({docker_status.version or 'version unavailable'})"
            )
        managed_status = grobid_sidecar.status()
        if managed_status.managed:
            grobid_sidecar.stop()
        if managed_status.installed:
            print(
                "GROBID: managed Docker parser available on demand; "
                "it will be released after each parse"
            )
    except (FileNotFoundError, TimeoutError, SidecarError) as exc:
        print(f"Managed local parser: not ready ({exc})")
    probes = probe_local_dependencies(
        settings,
        docker_manager=docker_manager,
    )
    _print_preflight(resolved_data_dir, probes)

    from verified_rag.runtime import build_worker

    worker = build_worker(
        database,
        settings,
        owner=f"{socket.gethostname()}-desktop-{os.getpid()}",
    )
    stop = Event()
    worker_thread = Thread(
        target=_worker_loop,
        args=(worker, stop, poll_seconds),
        name="verified-rag-worker",
        daemon=True,
    )
    worker_thread.start()

    if open_browser:
        browser_thread = Thread(
            target=_open_browser_when_ready,
            args=(base_url, stop),
            kwargs={"browser_open": browser_open},
            name="verified-rag-browser",
            daemon=True,
        )
        browser_thread.start()

    server = uvicorn.Server(
        uvicorn.Config(
            create_app(settings, grobid_sidecar=grobid_sidecar),
            host=host,
            port=port,
            log_level="info",
        )
    )
    print(f"Opening Verified Literature RAG at {base_url}")
    try:
        server.run()
    finally:
        stop.set()
        worker_thread.join(timeout=max(poll_seconds, 0.1) + 2.0)
        grobid_sidecar.stop()
    return 0


def build_launcher_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="VerifiedLiteratureRAG",
        description="Start the local Verified Literature RAG app and worker.",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="Check local dependencies and storage, then exit.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    resolved_argv = list(sys.argv[1:] if argv is None else argv)
    if resolved_argv[:1] == ["--internal-helper"]:
        from verified_rag.isolated_entrypoints import run_internal_helper

        if len(resolved_argv) < 2:
            print("Missing internal helper name", file=sys.stderr)
            return 64
        return run_internal_helper(resolved_argv[1], resolved_argv[2:])

    args = build_launcher_parser().parse_args(resolved_argv)
    if args.preflight:
        data_dir = configure_alpha_environment(data_dir=args.data_dir)
        settings = Settings()
        Database(settings).initialize()
        probes = probe_local_dependencies(settings)
        _print_preflight(data_dir, probes)
        print(
            canonical_json(
                {
                    "data_dir": str(data_dir),
                    "dependencies": [asdict(probe) for probe in probes],
                }
            )
        )
        return 0 if all(probe.reachable for probe in probes) else 1
    return run_local_alpha(
        host=args.host,
        port=args.port,
        open_browser=not args.no_browser,
        data_dir=args.data_dir,
        poll_seconds=args.poll_seconds,
    )
