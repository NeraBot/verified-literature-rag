from __future__ import annotations

from pathlib import Path

from verified_rag.config import Settings
from verified_rag.runtime import ResourceAwareGrobidRuntime


class FakeSidecar:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def start(self) -> str:
        self.events.append("grobid_start")
        return "ready"

    def invalidate(self) -> None:
        self.events.append("grobid_invalidate")

    def failure_context(self) -> str:
        return "restart_count=1"

    def stop(self, *, timeout_seconds: float = 10.0) -> None:
        self.events.append(f"grobid_stop:{timeout_seconds:g}")


def test_resource_runtime_unloads_generation_before_grobid(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, data_dir=tmp_path / "data")
    events: list[str] = []

    def unload(received: Settings) -> bool:
        assert received is settings
        events.append("ollama_unload")
        return True

    runtime = ResourceAwareGrobidRuntime(
        settings,
        sidecar=FakeSidecar(events),  # type: ignore[arg-type]
        unload=unload,
    )

    assert runtime.start() == "ready"
    runtime.stop()

    assert events == [
        "ollama_unload",
        "grobid_start",
        "grobid_stop:10",
    ]
