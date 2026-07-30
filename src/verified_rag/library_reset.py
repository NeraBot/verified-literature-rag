from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from verified_rag.config import Settings, canonical_json
from verified_rag.db import utc_now

LIBRARY_RESET_CONFIRMATION = "RESET LIBRARY"
LIBRARY_RESET_FORMAT = "verified-rag-library-reset-v1"
LIBRARY_RESET_MARKER = ".library-reset-request.json"
LIBRARY_CONTENT_DIRECTORIES = ("pdfs", "page-images", "index", "staged")
LIBRARY_DATABASE_FILES = ("app.db", "app.db-shm", "app.db-wal")


class LibraryResetError(ValueError):
    pass


def library_reset_marker(settings: Settings) -> Path:
    return settings.data_dir.resolve() / LIBRARY_RESET_MARKER


class LibraryResetService:
    """Schedule a restart-safe purge without deleting models or exports."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def scheduled(self) -> bool:
        return library_reset_marker(self.settings).is_file()

    def schedule(self, confirmation: str) -> dict[str, object]:
        if confirmation.strip() != LIBRARY_RESET_CONFIRMATION:
            raise LibraryResetError(
                f'Type "{LIBRARY_RESET_CONFIRMATION}" to confirm the library reset.'
            )
        root = self.settings.data_dir.resolve()
        root.mkdir(parents=True, exist_ok=True)
        marker = library_reset_marker(self.settings)
        payload: dict[str, object] = {
            "format": LIBRARY_RESET_FORMAT,
            "requested_at": utc_now(),
            "delete_on_next_launch": [
                *LIBRARY_DATABASE_FILES,
                *LIBRARY_CONTENT_DIRECTORIES,
            ],
            "preserve": ["local-models", "logs", "exports"],
        }
        temporary = root / f"{LIBRARY_RESET_MARKER}.{os.getpid()}.tmp"
        temporary.write_text(canonical_json(payload) + "\n", encoding="utf-8")
        os.replace(temporary, marker)
        return {
            **payload,
            "status": "scheduled",
            "restart_required": True,
        }


def apply_pending_library_reset(data_dir: Path) -> dict[str, object] | None:
    """Apply a scheduled reset before SQLite or the worker opens library state."""

    root = data_dir.expanduser().resolve()
    marker = root / LIBRARY_RESET_MARKER
    if not marker.is_file():
        return None
    try:
        request = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LibraryResetError("The pending library reset request is invalid.") from exc
    if request.get("format") != LIBRARY_RESET_FORMAT:
        raise LibraryResetError("The pending library reset format is unsupported.")

    for name in LIBRARY_CONTENT_DIRECTORIES:
        target = (root / name).resolve()
        if target.parent != root:
            raise LibraryResetError(f"Unsafe library reset target: {target}")
        if target.exists():
            shutil.rmtree(target)
    for name in LIBRARY_DATABASE_FILES:
        target = (root / name).resolve()
        if target.parent != root:
            raise LibraryResetError(f"Unsafe library reset target: {target}")
        target.unlink(missing_ok=True)

    receipt = {
        **request,
        "status": "completed",
        "completed_at": utc_now(),
    }
    log_directory = root / "logs"
    log_directory.mkdir(parents=True, exist_ok=True)
    receipt_path = log_directory / "library-reset-last.json"
    receipt_path.write_text(canonical_json(receipt) + "\n", encoding="utf-8")
    marker.unlink()
    return receipt
