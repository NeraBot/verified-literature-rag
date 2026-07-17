from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.uploads import DuplicateDocument, ProbableDuplicate, UploadError, UploadService


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or Settings()
    database = Database(resolved_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        database.initialize()
        app.state.settings = resolved_settings
        app.state.database = database
        app.state.uploads = UploadService(database, resolved_settings)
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

    @app.get("/api/health")
    def health(request: Request) -> dict[str, object]:
        with request.app.state.database.connection() as connection:
            version = connection.execute(
                "SELECT max(version) AS version FROM schema_migrations"
            ).fetchone()["version"]
            integrity = connection.execute("PRAGMA quick_check").fetchone()[0]
        return {"status": "ok", "database": integrity, "schema_version": version}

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
