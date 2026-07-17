from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from verified_rag.ask import (
    AnswerGenerationError,
    AnswerProvider,
    AskRequest,
    AskService,
)
from verified_rag.config import Settings
from verified_rag.db import Database, utc_now
from verified_rag.goldens import Phase1GoldenHarness
from verified_rag.ids import new_id
from verified_rag.lookup import LookupService, PaperNotFound
from verified_rag.ui import ask_view, evidence_view, library_view, paper_view, upload_view
from verified_rag.uploads import DuplicateDocument, ProbableDuplicate, UploadError, UploadService


def create_app(
    settings: Settings | None = None,
    *,
    answer_provider: AnswerProvider | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings()
    database = Database(resolved_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        database.initialize()
        app.state.settings = resolved_settings
        app.state.database = database
        app.state.uploads = UploadService(database, resolved_settings)
        app.state.lookup = LookupService(database)
        app.state.ask = AskService(database, resolved_settings, answer_provider)
        app.state.goldens = Phase1GoldenHarness(database)
        yield

    app = FastAPI(title="Verified Literature RAG", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(UploadError)
    async def handle_upload_error(_request: Request, exc: UploadError) -> JSONResponse:
        detail: dict[str, object] = {"code": exc.code, "message": exc.message}
        if isinstance(exc, DuplicateDocument):
            detail["existing"] = {
                "paper_id": exc.paper_id,
                "document_version_id": exc.document_version_id,
                "run_id": exc.run_id,
            }
        if isinstance(exc, ProbableDuplicate):
            detail["candidates"] = exc.candidates
            detail["can_override"] = exc.can_override
        return JSONResponse(status_code=exc.http_status, content={"detail": detail})

    @app.exception_handler(AnswerGenerationError)
    async def handle_answer_error(
        _request: Request, exc: AnswerGenerationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"detail": {"code": exc.code, "message": exc.message}},
        )

    @app.get("/api/health")
    def health(request: Request) -> dict[str, object]:
        with request.app.state.database.connection() as connection:
            version = connection.execute(
                "SELECT max(version) AS version FROM schema_migrations"
            ).fetchone()["version"]
            integrity = connection.execute("PRAGMA quick_check").fetchone()[0]
        return {"status": "ok", "database": integrity, "schema_version": version}

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/ask")

    @app.get("/ask", response_class=HTMLResponse, include_in_schema=False)
    def ask_page(request: Request) -> str:
        with request.app.state.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT paper_id, title, doi FROM papers
                WHERE status = 'active'
                ORDER BY title, paper_id
                """
            ).fetchall()
        return ask_view([dict(row) for row in rows])

    @app.get("/upload", response_class=HTMLResponse, include_in_schema=False)
    def upload_page(request: Request) -> str:
        with request.app.state.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT run_id, status, current_step, error_message FROM pipeline_runs
                WHERE run_kind IN ('ingestion','re_extraction')
                ORDER BY updated_at DESC LIMIT 20
                """
            ).fetchall()
        return upload_view([dict(row) for row in rows])

    @app.get("/library", response_class=HTMLResponse, include_in_schema=False)
    def library_page(request: Request) -> str:
        with request.app.state.database.connection() as connection:
            rows = connection.execute(
                "SELECT paper_id, title, doi, status FROM papers ORDER BY created_at DESC"
            ).fetchall()
        return library_view([dict(row) for row in rows])

    @app.get("/library/{paper_id}", response_class=HTMLResponse, include_in_schema=False)
    def paper_page(request: Request, paper_id: str) -> str:
        try:
            return paper_view(request.app.state.lookup.lookup(paper_id))
        except PaperNotFound:
            raise HTTPException(status_code=404, detail="Active paper not found")

    @app.get("/evidence/{span_id}", response_class=HTMLResponse, include_in_schema=False)
    def evidence_page(request: Request, span_id: str) -> str:
        try:
            return evidence_view(request.app.state.lookup.evidence_detail(span_id))
        except PaperNotFound:
            raise HTTPException(status_code=404, detail="Active evidence not found")

    @app.get("/library/{paper_id}/pdf", include_in_schema=False)
    def paper_pdf(request: Request, paper_id: str) -> FileResponse:
        with request.app.state.database.connection() as connection:
            row = connection.execute(
                """
                SELECT dv.pdf_path FROM papers p
                JOIN document_versions dv ON dv.paper_id = p.paper_id
                JOIN pipeline_runs r ON r.document_version_id = dv.document_version_id
                WHERE p.paper_id = ? AND p.status = 'active' AND r.run_id = p.active_run_id
                """,
                (paper_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Active PDF not found")
        root = request.app.state.settings.data_dir.resolve()
        path = (root / row["pdf_path"]).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise HTTPException(status_code=404, detail="PDF file is unavailable")
        return FileResponse(path, media_type="application/pdf", filename=path.name)

    @app.get("/api/runs")
    def list_runs(
        request: Request, limit: int = Query(default=50, ge=1, le=200)
    ) -> list[dict[str, object]]:
        with request.app.state.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT run_id, paper_id, document_version_id, run_kind, status,
                       current_step, retry_count, updated_at, error_code, error_message
                FROM pipeline_runs
                ORDER BY updated_at DESC, run_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    @app.get("/api/runs/{run_id}")
    def run_detail(request: Request, run_id: str) -> dict[str, object]:
        with request.app.state.database.connection() as connection:
            run = connection.execute(
                "SELECT * FROM pipeline_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run is None:
                raise HTTPException(status_code=404, detail="Run not found")
            steps = connection.execute(
                """
                SELECT * FROM pipeline_steps WHERE run_id = ?
                ORDER BY started_at, step_name, attempt
                """,
                (run_id,),
            ).fetchall()
            events = connection.execute(
                """
                SELECT * FROM pipeline_run_events WHERE run_id = ?
                ORDER BY created_at, event_id
                """,
                (run_id,),
            ).fetchall()
        return {
            "run": dict(run),
            "steps": [dict(step) for step in steps],
            "events": [dict(event) for event in events],
        }

    @app.post("/api/runs/{run_id}/exclude-failed")
    def exclude_failed(request: Request, run_id: str, reason: str = Form(...)) -> dict[str, object]:
        now = utc_now()
        with request.app.state.database.connection() as connection, connection:
            run = connection.execute(
                "SELECT status, current_step FROM pipeline_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run is None:
                raise HTTPException(status_code=404, detail="Run not found")
            if run["status"] != "failed" or run["current_step"] != "I3_verify":
                raise HTTPException(status_code=409, detail="Only failed I3 fields can be excluded")
            targets: list[tuple[str, str]] = []
            targets.extend(
                ("claim", row[0])
                for row in connection.execute(
                    """
                    SELECT c.claim_id FROM claims c JOIN extractions e ON e.extraction_id = c.extraction_id
                    WHERE e.run_id = ? AND c.verification_status = 'failed'
                    """,
                    (run_id,),
                )
            )
            targets.extend(
                ("study_attribute", row[0])
                for row in connection.execute(
                    """
                    SELECT a.attribute_id FROM study_attributes a
                    JOIN extractions e ON e.extraction_id = a.extraction_id
                    WHERE e.run_id = ? AND a.verification_status = 'failed'
                    """,
                    (run_id,),
                )
            )
            if not targets:
                raise HTTPException(status_code=409, detail="No failed fields are available")
            for target_type, target_id in targets:
                table = "claims" if target_type == "claim" else "study_attributes"
                key = "claim_id" if target_type == "claim" else "attribute_id"
                connection.execute(
                    f"UPDATE {table} SET verification_status = 'excluded' WHERE {key} = ?",
                    (target_id,),
                )
                connection.execute(
                    """
                    INSERT INTO field_exclusions (
                      exclusion_id, run_id, target_type, target_id, reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (new_id("exclusion"), run_id, target_type, target_id, reason, now),
                )
            connection.execute(
                """
                UPDATE pipeline_runs SET status = 'queued', retry_count = 0,
                  error_code = NULL, error_message = NULL, finished_at = NULL, updated_at = ?
                WHERE run_id = ?
                """,
                (now, run_id),
            )
            connection.execute(
                """
                INSERT INTO pipeline_run_events (
                  event_id, run_id, event_type, from_status, to_status, details_json, created_at
                ) VALUES (?, ?, 'requeued', 'failed', 'queued', ?, ?)
                """,
                (new_id("event"), run_id, json.dumps({"excluded_fields": len(targets)}), now),
            )
        return {"run_id": run_id, "status": "queued", "excluded_fields": len(targets)}

    @app.post("/api/runs/{run_id}/retry-extraction", status_code=201)
    def retry_extraction(request: Request, run_id: str) -> dict[str, object]:
        now = utc_now()
        replacement_run_id = new_id("run")
        with request.app.state.database.connection() as connection, connection:
            source = connection.execute(
                """
                SELECT paper_id, document_version_id, status, current_step
                FROM pipeline_runs WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()
            if source is None:
                raise HTTPException(status_code=404, detail="Run not found")
            if source["status"] != "failed" or source["current_step"] not in {
                "I2_extract",
                "I3_verify",
            }:
                raise HTTPException(
                    status_code=409,
                    detail="Only failed extraction or verification runs can be re-extracted",
                )
            parse = connection.execute(
                """
                SELECT parse_id FROM document_parses
                WHERE paper_id = ? AND document_version_id = ?
                  AND status IN ('staged','active')
                ORDER BY created_at DESC LIMIT 1
                """,
                (source["paper_id"], source["document_version_id"]),
            ).fetchone()
            if parse is None:
                raise HTTPException(status_code=409, detail="No reusable verified parse exists")
            config_version = connection.execute(
                "SELECT active_config_version FROM configuration_state WHERE singleton = 1"
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO pipeline_runs (
                  run_id, paper_id, document_version_id, run_kind, status,
                  current_step, config_version, updated_at
                ) VALUES (?, ?, ?, 're_extraction', 'queued', 'I2_extract', ?, ?)
                """,
                (
                    replacement_run_id,
                    source["paper_id"],
                    source["document_version_id"],
                    config_version,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO pipeline_steps (
                  run_id, step_name, status, attempt, progress_current, progress_total,
                  artifact_manifest_json, started_at, finished_at
                ) VALUES (?, 'I1_parse', 'skipped', 1, 0, 0, ?, ?, ?)
                """,
                (
                    replacement_run_id,
                    json.dumps({"reused_parse_id": parse["parse_id"], "source_run_id": run_id}),
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO pipeline_run_events (
                  event_id, run_id, event_type, from_status, to_status, details_json, created_at
                ) VALUES (?, ?, 'requeued', 'failed', 'queued', ?, ?)
                """,
                (
                    new_id("event"),
                    replacement_run_id,
                    json.dumps({"source_run_id": run_id, "reused_parse_id": parse["parse_id"]}),
                    now,
                ),
            )
        return {
            "run_id": replacement_run_id,
            "source_run_id": run_id,
            "status": "queued",
            "current_step": "I2_extract",
            "config_version": config_version,
        }

    @app.get("/api/lookup")
    def lookup(request: Request, paper: str = Query(min_length=1)) -> dict[str, object]:
        try:
            return request.app.state.lookup.lookup(paper)
        except PaperNotFound:
            raise HTTPException(status_code=404, detail="Active paper not found")

    @app.get("/api/evidence/{span_id}")
    def evidence_detail(request: Request, span_id: str) -> dict[str, object]:
        try:
            return request.app.state.lookup.evidence_detail(span_id)
        except PaperNotFound:
            raise HTTPException(status_code=404, detail="Active evidence not found")

    @app.post("/api/ask")
    def ask(request: Request, payload: AskRequest) -> dict[str, object]:
        try:
            return request.app.state.ask.ask(
                paper=payload.paper,
                question=payload.question,
            )
        except PaperNotFound:
            raise HTTPException(status_code=404, detail="Active paper not found")

    @app.get("/api/query-runs/{query_run_id}")
    def query_detail(request: Request, query_run_id: str) -> dict[str, object]:
        try:
            return request.app.state.ask.query_detail(query_run_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Query run not found")

    @app.post("/api/evaluations/phase1")
    def run_phase1_goldens(request: Request) -> dict[str, object]:
        return request.app.state.goldens.run()

    @app.post("/api/uploads", status_code=201)
    def upload_pdf(
        request: Request,
        file: UploadFile = File(...),
        title: str | None = Form(default=None),
        authors_json: str = Form(default="[]"),
        doi: str | None = Form(default=None),
        allow_probable_duplicate: bool = Form(default=False),
    ) -> dict[str, object]:
        try:
            authors = json.loads(authors_json)
        except json.JSONDecodeError as exc:
            return JSONResponse(
                status_code=422,
                content={"detail": {"code": "invalid_authors", "message": str(exc)}},
            )
        if not isinstance(authors, list) or not all(isinstance(author, str) for author in authors):
            return JSONResponse(
                status_code=422,
                content={
                    "detail": {
                        "code": "invalid_authors",
                        "message": "authors_json must be a JSON array of strings.",
                    }
                },
            )
        registration = request.app.state.uploads.register_pdf(
            file.file,
            filename=file.filename,
            content_type=file.content_type,
            title=title,
            authors=authors,
            doi=doi,
            allow_probable_duplicate=allow_probable_duplicate,
        )
        return asdict(registration)

    return app


app = create_app()
