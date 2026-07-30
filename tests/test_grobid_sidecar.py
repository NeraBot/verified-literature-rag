from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import httpx
import pytest

from verified_rag.config import Settings
from verified_rag.grobid_sidecar import (
    SIDECAR_ACCURACY_CONTRACT,
    SIDECAR_FORMAT,
    GrobidSidecarManager,
    SidecarError,
    load_sidecar_installation,
)


class FakeProcess:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        if self.returncode is None:
            raise subprocess.TimeoutExpired("fake", 0)
        return self.returncode


def _sidecar_fixture(
    root: Path,
    *,
    certified: bool = True,
    entrypoint: str = "grobid-service/bin/grobid-service.bat",
) -> Path:
    artifacts = {
        entrypoint: b"@echo off\r\n",
        "jre/bin/java.exe": b"private-java-runtime",
        "grobid-home/config/grobid.yaml": b"grobid:\n  grobidHome: grobid-home\n",
    }
    for relative, payload in artifacts.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    manifest = {
        "format": SIDECAR_FORMAT,
        "version": "0.9.0",
        "revision": "0.9.0",
        "platform": "windows-x64",
        "accuracy_contract": SIDECAR_ACCURACY_CONTRACT,
        "certified": certified,
        "certification_id": "fixture-certification" if certified else "",
        "entrypoint": entrypoint,
        "java_home": "jre",
        "grobid_home": "grobid-home",
        "critical_sha256": {
            relative: hashlib.sha256(payload).hexdigest()
            for relative, payload in artifacts.items()
        },
    }
    (root / "sidecar-manifest.json").write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )
    return root


def test_sidecar_manifest_requires_certification_and_checksums(
    tmp_path: Path,
) -> None:
    root = _sidecar_fixture(tmp_path / "grobid")
    installation = load_sidecar_installation(root)

    assert installation.manifest.version == "0.9.0"
    assert installation.manifest.certification_id == "fixture-certification"

    installation.entrypoint.write_bytes(b"tampered")
    with pytest.raises(SidecarError, match="checksum mismatch"):
        load_sidecar_installation(root)


def test_sidecar_manifest_rejects_uncertified_or_escaping_runtime(
    tmp_path: Path,
) -> None:
    uncertified = _sidecar_fixture(tmp_path / "uncertified", certified=False)
    with pytest.raises(SidecarError, match="fidelity certification"):
        load_sidecar_installation(uncertified)

    escaping = _sidecar_fixture(
        tmp_path / "escaping",
        entrypoint="../outside/grobid-service.bat",
    )
    with pytest.raises(SidecarError, match="escapes"):
        load_sidecar_installation(escaping)


def test_managed_sidecar_starts_on_loopback_and_stops_owned_process(
    tmp_path: Path,
) -> None:
    root = _sidecar_fixture(tmp_path / "runtime" / "grobid")
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        grobid_sidecar_dir=root,
        grobid_sidecar_startup_seconds=1,
    )
    state = {"started": False}
    launched: list[tuple[Path, Path, dict[str, str]]] = []
    process = FakeProcess()

    def handler(request: httpx.Request) -> httpx.Response:
        if not state["started"]:
            return httpx.Response(503, text="not ready")
        if request.url.path == "/api/version":
            return httpx.Response(200, text="0.9.0")
        return httpx.Response(200, text="true")

    def launch(installation, log_path, environment):
        launched.append((installation.root, log_path, dict(environment)))
        state["started"] = True
        return process

    manager = GrobidSidecarManager(
        settings,
        transport=httpx.MockTransport(handler),
        process_launcher=launch,
        wait=lambda _seconds: None,
    )

    status = manager.start()

    assert status.reachable is True
    assert status.managed is True
    assert status.ownership == "managed"
    assert status.certification_id == "fixture-certification"
    assert launched[0][0] == root.resolve()
    assert launched[0][1] == settings.data_dir.resolve() / "logs" / (
        "grobid-sidecar.log"
    )
    assert launched[0][2]["JAVA_HOME"].endswith("jre")
    assert "-Xmx4096m" in launched[0][2]["JAVA_OPTS"]

    manager.stop()
    assert process.terminated is True


def test_sidecar_preserves_compatible_external_loopback_service(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, text="0.9.0")
        return httpx.Response(200, text="true")

    manager = GrobidSidecarManager(
        settings,
        transport=httpx.MockTransport(handler),
    )

    status = manager.start_if_installed()

    assert status.reachable is True
    assert status.installed is False
    assert status.managed is False
    assert status.ownership == "external"


def test_managed_sidecar_refuses_non_loopback_endpoint(tmp_path: Path) -> None:
    root = _sidecar_fixture(tmp_path / "grobid")
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        grobid_url="http://192.0.2.1:8070",
        grobid_sidecar_dir=root,
    )
    manager = GrobidSidecarManager(
        settings,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(503, text="not ready")
        ),
    )

    with pytest.raises(SidecarError, match="loopback"):
        manager.start()


def test_sidecar_startup_timeout_stops_the_owned_process(
    tmp_path: Path,
) -> None:
    root = _sidecar_fixture(tmp_path / "grobid")
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        grobid_sidecar_dir=root,
        grobid_sidecar_startup_seconds=0.01,
    )
    process = FakeProcess()
    manager = GrobidSidecarManager(
        settings,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(503, text="not ready")
        ),
        process_launcher=lambda _installation, _log, _environment: process,
        wait=lambda _seconds: None,
    )

    with pytest.raises(TimeoutError, match="startup limit"):
        manager.start()

    assert process.terminated is True


def test_wrong_external_grobid_version_is_not_accepted(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, text="0.8.2")
        return httpx.Response(200, text="true")

    status = GrobidSidecarManager(
        settings,
        transport=httpx.MockTransport(handler),
    ).status()

    assert status.reachable is False
    assert status.version == "0.8.2"
    assert "Version mismatch" in status.detail


def test_external_grobid_version_must_match_exactly(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, text="0.9.0-SNAPSHOT")
        return httpx.Response(200, text="true")

    status = GrobidSidecarManager(
        settings,
        transport=httpx.MockTransport(handler),
    ).status()

    assert status.reachable is False
    assert status.version == "0.9.0-SNAPSHOT"
    assert "Version mismatch" in status.detail


def test_official_json_version_response_is_accepted(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(
                200,
                json={"version": "0.9.0", "revision": "0.9.0"},
            )
        return httpx.Response(200, text="true")

    status = GrobidSidecarManager(
        settings,
        transport=httpx.MockTransport(handler),
    ).status()

    assert status.reachable is True
    assert status.version == "0.9.0"
    assert status.revision == "0.9.0"
