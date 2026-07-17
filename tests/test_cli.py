from __future__ import annotations

from pathlib import Path

from verified_rag.cli import main


def test_init_db_and_idle_worker_commands(tmp_path: Path, monkeypatch, capsys) -> None:
    data_dir = tmp_path / "cli-data"
    monkeypatch.setenv("VRAG_DATA_DIR", str(data_dir))

    main(["init-db"])
    assert data_dir.joinpath("app.db").exists()
    assert "Initialized" in capsys.readouterr().out

    main(["worker-once", "--owner", "test-cli"])
    assert capsys.readouterr().out.strip() == "No supported work queued"

