from __future__ import annotations

from pathlib import Path

import pytest

import verified_rag.launcher
from verified_rag.cli import main


def test_init_db_and_idle_worker_commands(tmp_path: Path, monkeypatch, capsys) -> None:
    data_dir = tmp_path / "cli-data"
    monkeypatch.setenv("VRAG_DATA_DIR", str(data_dir))

    main(["init-db"])
    assert data_dir.joinpath("app.db").exists()
    assert "Initialized" in capsys.readouterr().out

    main(["worker-once", "--owner", "test-cli"])
    assert capsys.readouterr().out.strip() == "No supported work queued"


def test_launch_command_delegates_to_unified_launcher(
    tmp_path: Path,
    monkeypatch,
) -> None:
    received: list[str] = []

    def fake_launcher(argv: list[str]) -> int:
        received.extend(argv)
        return 0

    monkeypatch.setattr(verified_rag.launcher, "main", fake_launcher)

    with pytest.raises(SystemExit, match="0"):
        main(
            [
                "launch",
                "--port",
                "8123",
                "--data-dir",
                str(tmp_path / "app-data"),
                "--no-browser",
            ]
        )

    assert received == [
        "--host",
        "127.0.0.1",
        "--port",
        "8123",
        "--poll-seconds",
        "1.0",
        "--data-dir",
        str(tmp_path / "app-data"),
        "--no-browser",
    ]
