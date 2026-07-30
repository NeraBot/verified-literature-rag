from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id
from verified_rag.isolated_process import IsolationError, run_isolated_python

PDF_MIME_TYPES = {"application/pdf", "application/x-pdf", "application/octet-stream"}


class UploadError(ValueError):
    code = "upload_error"
    http_status = 400

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class UploadTooLarge(UploadError):
    code = "upload_too_large"
    http_status = 413


class InvalidPdf(UploadError):
    code = "invalid_pdf"


class PdfPageLimitExceeded(UploadError):
    code = "pdf_page_limit_exceeded"
    http_status = 413


class PdfInspectionFailed(UploadError):
    code = "pdf_inspection_failed"


class DuplicateDocument(UploadError):
    code = "exact_duplicate"
    http_status = 409

    def __init__(self, paper_id: str, document_version_id: str, run_id: str | None):
        super().__init__("These exact PDF bytes are already registered.")
        self.paper_id = paper_id
        self.document_version_id = document_version_id
        self.run_id = run_id


class ProbableDuplicate(UploadError):
    code = "probable_duplicate"
    http_status = 409

    def __init__(
        self, candidates: Sequence[dict[str, str | None]], *, can_override: bool = True
    ):
        super().__init__(
            "A paper with the same DOI or normalized title is already registered."
        )
        self.candidates = list(candidates)
        self.can_override = can_override


@dataclass(frozen=True)
class UploadRegistration:
    paper_id: str
    document_version_id: str
    run_id: str
    source_sha256: str
    byte_count: int
    page_count: int
    original_filename: str
    stored_path: str
    status: str = "queued"
    current_step: str = "I1_parse"


def sanitize_filename(filename: str | None) -> str:
    raw = (filename or "source.pdf").replace("\\", "/").rsplit("/", 1)[-1]
    raw = unicodedata.normalize("NFKC", raw)
    raw = "".join(character for character in raw if character.isprintable())
    safe = re.sub(r"[^\w.()\- ]+", "_", raw, flags=re.UNICODE)
    safe = re.sub(r"\s+", " ", safe).strip(" .")
    if not safe:
        safe = "source.pdf"
    return safe[:180]


def normalize_doi(doi: str | None) -> str | None:
    if doi is None:
        return None
    value = doi.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if value.startswith(prefix):
            value = value[len(prefix) :].strip()
            break
    return value or None


def normalize_title(title: str) -> str:
    normalized = unicodedata.normalize("NFKC", title).casefold()
    return " ".join(re.findall(r"\w+", normalized, flags=re.UNICODE))


class UploadService:
    def __init__(self, database: Database, settings: Settings):
        self.database = database
        self.settings = settings

    def register_pdf(
        self,
        stream: BinaryIO,
        *,
        filename: str | None,
        content_type: str | None,
        title: str | None = None,
        authors: Sequence[str] = (),
        doi: str | None = None,
        allow_probable_duplicate: bool = False,
    ) -> UploadRegistration:
        safe_filename = sanitize_filename(filename)
        if content_type and content_type.lower().split(";", 1)[0] not in PDF_MIME_TYPES:
            raise InvalidPdf(f"Declared MIME type {content_type!r} is not a PDF type.")

        temp_path = (
            self.settings.staged_upload_dir / f"{new_id('document_version')}.upload"
        )
        source_sha256, byte_count, header = self._stream_to_temp(stream, temp_path)
        final_path: Path | None = None
        try:
            if b"%PDF-" not in header[:1024]:
                raise InvalidPdf(
                    "The file does not contain a PDF signature in its header."
                )
            page_count, pdf_profile = self._validate_pdf_structure(temp_path)
            paper_title = (
                (title or "").strip() or Path(safe_filename).stem or "Untitled paper"
            )
            normalized_doi = normalize_doi(doi)

            with self.database.connection() as connection:
                exact = self._find_exact_duplicate(connection, source_sha256)
                if exact:
                    if exact["status"] == "tombstoned":
                        registration = self._restore_tombstoned(
                            connection,
                            exact=exact,
                            source_sha256=source_sha256,
                            byte_count=byte_count,
                            page_count=page_count,
                            pdf_profile=pdf_profile,
                            title=paper_title,
                            authors=authors,
                            doi=normalized_doi,
                        )
                        temp_path.unlink(missing_ok=True)
                        return registration
                    raise DuplicateDocument(
                        exact["paper_id"], exact["document_version_id"], exact["run_id"]
                    )
                probable = self._find_probable_duplicates(
                    connection, paper_title, normalized_doi
                )
                doi_collision = any(
                    "doi" in (candidate["reason"] or "").split(",")
                    for candidate in probable
                )
                if probable and (not allow_probable_duplicate or doi_collision):
                    raise ProbableDuplicate(probable, can_override=not doi_collision)

                paper_id = new_id("paper")
                document_version_id = new_id("document_version")
                run_id = new_id("run")
                final_path = (
                    self.settings.pdf_dir / paper_id / f"{document_version_id}.pdf"
                )
                storage_path = final_path.relative_to(
                    self.settings.data_dir.resolve()
                ).as_posix()
                final_path.parent.mkdir(parents=True, exist_ok=False)
                os.replace(temp_path, final_path)

                try:
                    self._register_records(
                        connection,
                        paper_id=paper_id,
                        document_version_id=document_version_id,
                        run_id=run_id,
                        source_sha256=source_sha256,
                        byte_count=byte_count,
                        page_count=page_count,
                        pdf_profile=pdf_profile,
                        filename=safe_filename,
                        stored_path=storage_path,
                        title=paper_title,
                        authors=authors,
                        doi=normalized_doi,
                    )
                except sqlite3.IntegrityError as exc:
                    exact = self._find_exact_duplicate(connection, source_sha256)
                    if exact:
                        raise DuplicateDocument(
                            exact["paper_id"],
                            exact["document_version_id"],
                            exact["run_id"],
                        ) from exc
                    raise

            return UploadRegistration(
                paper_id=paper_id,
                document_version_id=document_version_id,
                run_id=run_id,
                source_sha256=source_sha256,
                byte_count=byte_count,
                page_count=page_count,
                original_filename=safe_filename,
                stored_path=storage_path,
            )
        except Exception:
            if final_path is not None and final_path.exists():
                final_path.unlink()
                try:
                    final_path.parent.rmdir()
                except OSError:
                    pass
            if temp_path.exists():
                temp_path.unlink()
            raise

    def _stream_to_temp(
        self, stream: BinaryIO, temp_path: Path
    ) -> tuple[str, int, bytes]:
        hasher = hashlib.sha256()
        total = 0
        header = bytearray()
        temp_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with temp_path.open("xb") as destination:
                while chunk := stream.read(self.settings.upload_chunk_bytes):
                    total += len(chunk)
                    if total > self.settings.max_upload_bytes:
                        raise UploadTooLarge(
                            f"PDF exceeds the {self.settings.max_upload_bytes}-byte upload limit."
                        )
                    if len(header) < 1024:
                        header.extend(chunk[: 1024 - len(header)])
                    hasher.update(chunk)
                    destination.write(chunk)
        except Exception:
            if temp_path.exists():
                temp_path.unlink()
            raise
        if total == 0:
            temp_path.unlink(missing_ok=True)
            raise InvalidPdf("The uploaded file is empty.")
        return hasher.hexdigest(), total, bytes(header)

    def _validate_pdf_structure(self, path: Path) -> tuple[int, dict[str, object]]:
        try:
            result = run_isolated_python(
                Path(__file__).with_name("pdf_probe.py"),
                [str(path.resolve()), str(self.settings.max_pdf_pages)],
                timeout_seconds=self.settings.pdf_probe_timeout_seconds,
                memory_bytes=self.settings.pdf_probe_memory_mb * 1024 * 1024,
                max_output_bytes=self.settings.pdf_probe_max_output_bytes,
            )
        except IsolationError as exc:
            raise PdfInspectionFailed(
                f"The PDF could not be inspected safely: {exc}"
            ) from exc
        try:
            payload = json.loads(result.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PdfInspectionFailed(
                "The isolated PDF inspector returned an invalid response."
            ) from exc
        if not isinstance(payload, dict):
            raise PdfInspectionFailed(
                "The isolated PDF inspector returned an invalid response."
            )
        if payload.get("ok") is True and result.returncode == 0:
            page_count = payload.get("page_count")
            if isinstance(page_count, int) and page_count > 0:
                profile = payload.get("pdf_profile")
                if not isinstance(profile, dict):
                    raise PdfInspectionFailed(
                        "The isolated PDF inspector omitted page-level routing signals."
                    )
                return page_count, profile
            raise PdfInspectionFailed(
                "The isolated PDF inspector omitted the page count."
            )
        message = str(payload.get("message") or "The PDF structure could not be read.")
        if payload.get("code") == "page_limit":
            raise PdfPageLimitExceeded(message)
        if payload.get("code") in {"encrypted", "invalid_structure", "no_pages"}:
            raise InvalidPdf(message)
        raise PdfInspectionFailed(message)

    @staticmethod
    def _find_exact_duplicate(connection: sqlite3.Connection, source_sha256: str):
        return connection.execute(
            """
            SELECT dv.paper_id, dv.document_version_id,
                   p.status, dv.original_filename, dv.pdf_path, dv.page_count,
                   (SELECT run_id FROM pipeline_runs pr
                    WHERE pr.document_version_id = dv.document_version_id
                    ORDER BY pr.updated_at DESC LIMIT 1) AS run_id
            FROM document_versions dv
            JOIN papers p ON p.paper_id = dv.paper_id
            WHERE dv.source_sha256 = ?
            """,
            (source_sha256,),
        ).fetchone()

    @staticmethod
    def _restore_tombstoned(
        connection: sqlite3.Connection,
        *,
        exact: sqlite3.Row,
        source_sha256: str,
        byte_count: int,
        page_count: int,
        pdf_profile: dict[str, object],
        title: str,
        authors: Sequence[str],
        doi: str | None,
    ) -> UploadRegistration:
        now = utc_now()
        run_id = new_id("run")
        config_row = connection.execute(
            "SELECT active_config_version FROM configuration_state WHERE singleton = 1"
        ).fetchone()
        if config_row is None:
            raise RuntimeError("No active configuration is registered")
        artifact_manifest = canonical_json(
            {
                "source_sha256": source_sha256,
                "byte_count": byte_count,
                "page_count": page_count,
                "pdf_path": exact["pdf_path"],
                "pdf_profile": pdf_profile,
                "restored_from_removed_paper": True,
            }
        )
        with connection:
            connection.execute(
                """
                UPDATE papers
                SET title = ?, authors_json = ?, doi = ?, status = 'pending',
                    active_run_id = NULL, tombstoned_at = NULL,
                    tombstone_reason = NULL
                WHERE paper_id = ? AND status = 'tombstoned'
                """,
                (
                    title,
                    json.dumps(list(authors), ensure_ascii=False),
                    doi,
                    exact["paper_id"],
                ),
            )
            connection.execute(
                """
                UPDATE document_versions
                SET page_count = ?, pdf_profile_json = ?
                WHERE document_version_id = ?
                """,
                (
                    page_count,
                    canonical_json(pdf_profile),
                    exact["document_version_id"],
                ),
            )
            connection.execute(
                """
                INSERT INTO pipeline_runs (
                  run_id, paper_id, document_version_id, run_kind, status,
                  current_step, config_version, updated_at
                ) VALUES (?, ?, ?, 're_extraction', 'queued', 'I1_parse', ?, ?)
                """,
                (
                    run_id,
                    exact["paper_id"],
                    exact["document_version_id"],
                    config_row["active_config_version"],
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO pipeline_steps (
                  run_id, step_name, status, attempt, progress_current,
                  progress_total, artifact_manifest_json, started_at, finished_at
                ) VALUES (?, 'I0_validate', 'completed', 1, 1, 1, ?, ?, ?)
                """,
                (run_id, artifact_manifest, now, now),
            )
        return UploadRegistration(
            paper_id=str(exact["paper_id"]),
            document_version_id=str(exact["document_version_id"]),
            run_id=run_id,
            source_sha256=source_sha256,
            byte_count=byte_count,
            page_count=page_count,
            original_filename=str(exact["original_filename"]),
            stored_path=str(exact["pdf_path"]),
        )

    @staticmethod
    def _find_probable_duplicates(
        connection: sqlite3.Connection, title: str, doi: str | None
    ) -> list[dict[str, str | None]]:
        target_title = normalize_title(title)
        candidates: list[dict[str, str | None]] = []
        for row in connection.execute(
            "SELECT paper_id, title, doi, status FROM papers WHERE status <> 'tombstoned'"
        ):
            reasons: list[str] = []
            if doi and row["doi"] and normalize_doi(row["doi"]) == doi:
                reasons.append("doi")
            if target_title and normalize_title(row["title"]) == target_title:
                reasons.append("title")
            if reasons:
                candidates.append(
                    {
                        "paper_id": row["paper_id"],
                        "title": row["title"],
                        "doi": row["doi"],
                        "status": row["status"],
                        "reason": ",".join(reasons),
                    }
                )
        return candidates

    @staticmethod
    def _register_records(
        connection: sqlite3.Connection,
        *,
        paper_id: str,
        document_version_id: str,
        run_id: str,
        source_sha256: str,
        byte_count: int,
        page_count: int,
        pdf_profile: dict[str, object],
        filename: str,
        stored_path: str,
        title: str,
        authors: Sequence[str],
        doi: str | None,
    ) -> None:
        now = utc_now()
        config_row = connection.execute(
            "SELECT active_config_version FROM configuration_state WHERE singleton = 1"
        ).fetchone()
        if config_row is None:
            raise RuntimeError("No active configuration is registered")
        artifact_manifest = canonical_json(
            {
                "source_sha256": source_sha256,
                "byte_count": byte_count,
                "page_count": page_count,
                "pdf_path": stored_path,
                "pdf_profile": pdf_profile,
            }
        )
        with connection:
            connection.execute(
                """
                INSERT INTO papers (
                  paper_id, title, authors_json, aliases_json, doi, status, created_at
                ) VALUES (?, ?, ?, '[]', ?, 'pending', ?)
                """,
                (
                    paper_id,
                    title,
                    json.dumps(list(authors), ensure_ascii=False),
                    doi,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO document_versions (
                  document_version_id, paper_id, source_sha256, original_filename,
                  pdf_path, page_count, pdf_profile_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document_version_id,
                    paper_id,
                    source_sha256,
                    filename,
                    stored_path,
                    page_count,
                    canonical_json(pdf_profile),
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO pipeline_runs (
                  run_id, paper_id, document_version_id, run_kind, status,
                  current_step, config_version, updated_at
                ) VALUES (?, ?, ?, 'ingestion', 'queued', 'I1_parse', ?, ?)
                """,
                (
                    run_id,
                    paper_id,
                    document_version_id,
                    config_row["active_config_version"],
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO pipeline_steps (
                  run_id, step_name, status, attempt, progress_current, progress_total,
                  artifact_manifest_json, started_at, finished_at
                ) VALUES (?, 'I0_validate', 'completed', 1, 1, 1, ?, ?, ?)
                """,
                (run_id, artifact_manifest, now, now),
            )
