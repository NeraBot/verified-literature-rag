from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from dataclasses import asdict

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)

from verified_rag.alpha_readiness import AlphaReadinessService
from verified_rag.answer_review import (
    AnswerReviewError,
    AnswerReviewService,
    AnswerRevisionRequest,
)
from verified_rag.ask import (
    AnswerGenerationError,
    AnswerProvider,
    AskRequest,
    AskService,
    CorpusAskRequest,
)
from verified_rag.bootstrap import DependencyBootstrapService, GrobidManager
from verified_rag.config import Settings
from verified_rag.db import Database, utc_now
from verified_rag.diagnostics import ERROR_GUIDES, guide_for, run_diagnostics
from verified_rag.evidence_presentation import EvidencePresentationService
from verified_rag.feedback import FeedbackError, HumanFeedbackService
from verified_rag.goldens import Phase1GoldenHarness
from verified_rag.grobid_docker import GrobidDockerManager
from verified_rag.grobid_sidecar import SidecarError
from verified_rag.health_corpus import HealthCorpusManager
from verified_rag.ids import new_id
from verified_rag.library_reset import LibraryResetError, LibraryResetService
from verified_rag.lookup import LookupService, PaperNotFound
from verified_rag.model_profiles import LocalModelManager, selected_profile_id
from verified_rag.paper_removal import PaperRemovalError, PaperRemovalService
from verified_rag.parser_first import (
    ParserGroundedRecoveryError,
    ParserGroundedRecoveryService,
)
from verified_rag.parser_review import ParserReviewError, ParserReviewService
from verified_rag.pdf_rendering import (
    PdfRenderError,
    render_pdf_page_isolated,
    render_source_region_isolated,
)
from verified_rag.phase2_evaluation import Phase2EvaluationHarness
from verified_rag.retrieval import (
    CorpusCoverageService,
    CorpusIndexError,
    CorpusRetrievalService,
    CoverageCheckError,
    DeterministicRelevanceProvider,
    EmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    RelevanceProvider,
)
from verified_rag.review import ManualReviewService, ReviewError
from verified_rag.source_summary import (
    SourceSummaryError,
    SourceSummaryProvider,
)
from verified_rag.timing import estimate_run_timing
from verified_rag.ui import (
    ask_view,
    diagnostic_evidence_view,
    evidence_view,
    help_view,
    library_view,
    models_view,
    paper_view,
    pdf_page_view,
    review_archive_view,
    review_view,
    setup_view,
    upload_view,
)
from verified_rag.uploads import (
    DuplicateDocument,
    ProbableDuplicate,
    UploadError,
    UploadService,
)
from verified_rag.verification import (
    VerificationRetryError,
    requeue_failed_verification,
)


def _active_pdf(request: Request, paper_id: str):
    with request.app.state.database.connection() as connection:
        row = connection.execute(
            """
            SELECT p.title, dv.pdf_path, dv.page_count FROM papers p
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
    return row, path


def _setup_payload(
    request: Request,
    payload: dict[str, object],
) -> dict[str, object]:
    """Attach the canonical active-corpus review totals to setup status."""
    return {
        **payload,
        "active_corpus_review_summary": (
            request.app.state.parser_review.summary(active_only=True)
        ),
    }


def _require_generation_profile(request: Request) -> None:
    settings = request.app.state.settings
    if (
        settings.require_selected_generation_profile
        and not request.app.state.generation_provider_override
        and selected_profile_id(settings) == "custom"
        and settings.answer_model == "unconfigured"
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "local_model_not_selected",
                "message": (
                    "Choose an installed local reasoning profile before asking "
                    "questions. No answer model is currently selected."
                ),
            },
        )


def create_app(
    settings: Settings | None = None,
    *,
    answer_provider: AnswerProvider | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    relevance_provider: RelevanceProvider | None = None,
    source_summary_provider: SourceSummaryProvider | None = None,
    grobid_sidecar: GrobidManager | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings()
    database = Database(resolved_settings)
    resolved_grobid_sidecar = grobid_sidecar or GrobidDockerManager(resolved_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        database.initialize()
        with database.connection() as connection, connection:
            EvidencePresentationService().sync_active(connection)
        app.state.settings = resolved_settings
        app.state.generation_provider_override = (
            answer_provider is not None or source_summary_provider is not None
        )
        app.state.database = database
        app.state.uploads = UploadService(database, resolved_settings)
        app.state.lookup = LookupService(database)
        app.state.ask = AskService(
            database,
            resolved_settings,
            answer_provider,
            source_summary_provider=source_summary_provider,
            embedding_provider=embedding_provider,
        )
        app.state.answer_review = AnswerReviewService(database)
        app.state.review = ManualReviewService(database, resolved_settings)
        app.state.parser_review = ParserReviewService(database)
        app.state.retrieval = CorpusRetrievalService(
            database,
            resolved_settings,
            embedding_provider or OpenAICompatibleEmbeddingProvider(resolved_settings),
        )
        app.state.coverage = CorpusCoverageService(
            app.state.retrieval,
            resolved_settings,
            relevance_provider or DeterministicRelevanceProvider(),
        )
        app.state.goldens = Phase1GoldenHarness(database)
        app.state.feedback = HumanFeedbackService(database)
        app.state.phase2_evaluation = Phase2EvaluationHarness(database)
        app.state.alpha_readiness = AlphaReadinessService(database, resolved_settings)
        app.state.local_models = LocalModelManager(resolved_settings)
        app.state.library_reset = LibraryResetService(resolved_settings)
        app.state.paper_removal = PaperRemovalService(database)
        app.state.dependency_bootstrap = DependencyBootstrapService(
            resolved_settings,
            grobid_sidecar=resolved_grobid_sidecar,
        )
        try:
            yield
        finally:
            resolved_grobid_sidecar.stop()

    app = FastAPI(
        title="Verified Literature RAG",
        version="0.1.0a4.post1",
        lifespan=lifespan,
    )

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

    @app.exception_handler(SourceSummaryError)
    async def handle_source_summary_error(
        _request: Request, exc: SourceSummaryError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"detail": {"code": exc.code, "message": str(exc)}},
        )

    @app.exception_handler(AnswerReviewError)
    async def handle_answer_review_error(
        _request: Request, exc: AnswerReviewError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"detail": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(ReviewError)
    async def handle_review_error(_request: Request, exc: ReviewError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"detail": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(ParserReviewError)
    async def handle_parser_review_error(
        _request: Request, exc: ParserReviewError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"detail": {"code": exc.code, "message": str(exc)}},
        )

    @app.exception_handler(FeedbackError)
    async def handle_feedback_error(
        _request: Request, exc: FeedbackError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"detail": {"code": "feedback_rejected", "message": str(exc)}},
        )

    @app.exception_handler(CorpusIndexError)
    async def handle_corpus_index_error(
        _request: Request, exc: CorpusIndexError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={
                "detail": {"code": "corpus_index_unavailable", "message": str(exc)}
            },
        )

    @app.exception_handler(CoverageCheckError)
    async def handle_coverage_error(
        _request: Request, exc: CoverageCheckError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=502,
            content={"detail": {"code": "coverage_check_failed", "message": str(exc)}},
        )

    @app.get("/api/health")
    def health(request: Request) -> dict[str, object]:
        with request.app.state.database.connection() as connection:
            version = connection.execute(
                "SELECT max(version) AS version FROM schema_migrations"
            ).fetchone()["version"]
            integrity = connection.execute("PRAGMA quick_check").fetchone()[0]
        return {"status": "ok", "database": integrity, "schema_version": version}

    @app.get("/api/health/retrieval")
    def retrieval_health(request: Request) -> dict[str, object]:
        return HealthCorpusManager(request.app.state.settings).latest_summary()

    @app.get("/api/health/alpha")
    def alpha_readiness(request: Request) -> dict[str, object]:
        return request.app.state.alpha_readiness.status()

    @app.get("/api/evaluations/phase2/latest")
    def latest_phase2_evaluation(request: Request) -> dict[str, object]:
        latest = request.app.state.phase2_evaluation.latest()
        if latest is None:
            raise HTTPException(
                status_code=404, detail="No Phase 2 evaluation has been run"
            )
        return latest

    @app.get("/api/local-models")
    def local_models(request: Request) -> dict[str, object]:
        return request.app.state.local_models.inventory()

    @app.get("/api/setup/dependencies")
    def setup_dependencies(request: Request) -> dict[str, object]:
        return _setup_payload(
            request,
            request.app.state.dependency_bootstrap.status(),
        )

    @app.post("/api/setup/dependencies/ollama/start")
    def start_setup_ollama(request: Request) -> dict[str, object]:
        try:
            return _setup_payload(
                request,
                request.app.state.dependency_bootstrap.start_ollama(),
            )
        except (FileNotFoundError, TimeoutError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/setup/dependencies/grobid/start")
    def start_setup_grobid(request: Request) -> dict[str, object]:
        try:
            return _setup_payload(
                request,
                request.app.state.dependency_bootstrap.start_grobid(),
            )
        except (FileNotFoundError, TimeoutError, SidecarError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/setup/dependencies/docker/start")
    def start_setup_docker(request: Request) -> dict[str, object]:
        try:
            return _setup_payload(
                request,
                request.app.state.dependency_bootstrap.start_docker(),
            )
        except (FileNotFoundError, TimeoutError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/local-models/{profile_id}/select")
    def select_local_model(request: Request, profile_id: str) -> dict[str, object]:
        try:
            return request.app.state.local_models.select(profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/local-models/{profile_id}/install")
    def install_local_model(request: Request, profile_id: str) -> dict[str, object]:
        try:
            return request.app.state.local_models.install(profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Local model installation failed: {exc}",
            ) from exc

    @app.delete("/api/local-models/{profile_id}")
    def remove_local_model(request: Request, profile_id: str) -> dict[str, object]:
        try:
            return request.app.state.local_models.remove(profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Local model removal failed: {exc}",
            ) from exc

    @app.get("/", include_in_schema=False)
    def root(request: Request) -> RedirectResponse:
        dependencies = request.app.state.dependency_bootstrap.status()
        if not dependencies["ready"]:
            destination = "/setup"
        else:
            destination = (
                "/models"
                if selected_profile_id(request.app.state.settings) == "custom"
                else "/ask"
            )
        return RedirectResponse(destination)

    @app.get("/setup", response_class=HTMLResponse, include_in_schema=False)
    def setup_page() -> str:
        return setup_view()

    @app.get("/models", response_class=HTMLResponse, include_in_schema=False)
    def models_page() -> str:
        return models_view()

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
        papers = []
        for row in rows:
            item = dict(row)
            resolved = request.app.state.lookup.lookup(item["paper_id"])
            item["question_guide"] = request.app.state.ask.question_guide(resolved)
            papers.append(item)
        return ask_view(papers)

    @app.get("/upload", response_class=HTMLResponse, include_in_schema=False)
    def upload_page(request: Request) -> str:
        with request.app.state.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT r.run_id, r.paper_id, r.status, r.current_step, r.error_code,
                       r.error_message, r.cancel_requested, p.title
                FROM pipeline_runs r JOIN papers p ON p.paper_id = r.paper_id
                WHERE r.run_kind IN ('ingestion','re_extraction')
                ORDER BY r.updated_at DESC LIMIT 20
                """
            ).fetchall()
        return upload_view(
            [dict(row) for row in rows],
            max_upload_bytes=request.app.state.settings.max_upload_bytes,
            max_pdf_pages=request.app.state.settings.max_pdf_pages,
        )

    @app.get("/library", response_class=HTMLResponse, include_in_schema=False)
    def library_page(request: Request) -> str:
        with request.app.state.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT paper_id, title, doi, status
                FROM papers
                WHERE status <> 'tombstoned'
                ORDER BY created_at DESC
                """
            ).fetchall()
        return library_view(
            [dict(row) for row in rows],
            reset_scheduled=request.app.state.library_reset.scheduled(),
        )

    @app.post("/api/library/reset", status_code=202)
    def reset_library(
        request: Request,
        confirmation: str = Form(...),
    ) -> dict[str, object]:
        try:
            return request.app.state.library_reset.schedule(confirmation)
        except LibraryResetError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/library/{paper_id}/remove")
    def remove_paper(
        request: Request,
        paper_id: str,
        confirmation: str = Form(...),
    ) -> dict[str, object]:
        try:
            return request.app.state.paper_removal.remove(
                paper_id=paper_id,
                confirmation=confirmation,
            )
        except PaperRemovalError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/review", response_class=HTMLResponse, include_in_schema=False)
    def review_page(request: Request) -> str:
        return review_view(
            request.app.state.review.list_pending(),
            parser_batches=request.app.state.parser_review.list_batches(
                status="pending",
                limit=200,
                active_only=True,
            ),
            parser_summary=request.app.state.parser_review.summary(
                active_only=True
            ),
        )

    @app.get("/archive", response_class=HTMLResponse, include_in_schema=False)
    def review_archive_page(request: Request) -> str:
        return review_archive_view(request.app.state.review.list_archive())

    @app.get("/help", response_class=HTMLResponse, include_in_schema=False)
    def help_page(
        request: Request,
        code: str | None = Query(default=None),
        run: str | None = Query(default=None),
    ) -> str:
        run_data = None
        diagnostic = None
        with request.app.state.database.connection() as connection:
            if run is not None:
                row = connection.execute(
                    "SELECT * FROM pipeline_runs WHERE run_id = ?", (run,)
                ).fetchone()
                if row is None:
                    raise HTTPException(status_code=404, detail="Run not found")
                run_data = dict(row)
                diagnostic = run_diagnostics(connection, run_data)
            elif code is not None:
                diagnostic = {
                    **guide_for(code),
                    "error_code": code,
                    "failed_items": [],
                }
        return help_view(ERROR_GUIDES, diagnostic=diagnostic, run=run_data)

    @app.get(
        "/help/runs/{run_id}/evidence/{span_id}",
        response_class=HTMLResponse,
        include_in_schema=False,
    )
    def diagnostic_evidence_page(request: Request, run_id: str, span_id: str) -> str:
        with request.app.state.database.connection() as connection:
            row = connection.execute(
                """
                SELECT r.run_id, s.span_id, s.quote_text, s.page_start, s.section,
                       c.claim_text, vr.reason,
                       COALESCE(dc.text_content,
                         trim(COALESCE(pt.caption || ' ', '') ||
                              COALESCE(pt.linearized_text, ''))) AS source_text
                FROM pipeline_runs r
                JOIN extractions e ON e.run_id = r.run_id
                JOIN claims c ON c.extraction_id = e.extraction_id
                JOIN claim_evidence ce ON ce.claim_id = c.claim_id
                JOIN evidence_spans s ON s.span_id = ce.span_id
                LEFT JOIN document_chunks dc
                  ON s.source_locator_kind = 'chunk' AND dc.chunk_id = s.source_locator_id
                LEFT JOIN parsed_tables pt
                  ON s.source_locator_kind = 'table' AND pt.table_id = s.source_locator_id
                LEFT JOIN verification_results vr
                  ON vr.target_type = 'claim' AND vr.target_id = c.claim_id
                  AND vr.attempt = (
                    SELECT max(latest.attempt) FROM verification_results latest
                    WHERE latest.target_type = 'claim' AND latest.target_id = c.claim_id
                  )
                WHERE r.run_id = ? AND s.span_id = ?
                """,
                (run_id, span_id),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Diagnostic evidence not found")
        return diagnostic_evidence_view(dict(row))

    @app.get(
        "/library/{paper_id}", response_class=HTMLResponse, include_in_schema=False
    )
    def paper_page(request: Request, paper_id: str) -> str:
        try:
            return paper_view(request.app.state.lookup.lookup(paper_id))
        except PaperNotFound:
            raise HTTPException(status_code=404, detail="Active paper not found")

    @app.get(
        "/evidence/{span_id}", response_class=HTMLResponse, include_in_schema=False
    )
    def evidence_page(request: Request, span_id: str) -> str:
        try:
            return evidence_view(request.app.state.lookup.evidence_detail(span_id))
        except PaperNotFound:
            raise HTTPException(status_code=404, detail="Active evidence not found")

    @app.get("/library/{paper_id}/pdf", include_in_schema=False)
    def paper_pdf(
        request: Request,
        paper_id: str,
        download: bool = Query(False),
    ) -> FileResponse:
        _row, path = _active_pdf(request, paper_id)
        return FileResponse(
            path,
            media_type="application/pdf",
            filename=path.name,
            content_disposition_type="attachment" if download else "inline",
        )

    @app.get(
        "/library/{paper_id}/pdf/view",
        response_class=HTMLResponse,
        include_in_schema=False,
    )
    def paper_pdf_viewer(
        request: Request,
        paper_id: str,
        page: int = Query(default=1, ge=1),
        evidence: str | None = Query(default=None),
    ) -> str:
        row, _path = _active_pdf(request, paper_id)
        page_count = int(row["page_count"])
        if page > page_count:
            raise HTTPException(status_code=404, detail="PDF page not found")
        highlight = None
        if evidence:
            try:
                highlight = request.app.state.lookup.evidence_highlight(
                    paper_id=paper_id,
                    span_id=evidence,
                    page=page,
                )
            except PaperNotFound as exc:
                raise HTTPException(
                    status_code=404,
                    detail="Evidence source region not found",
                ) from exc
        return pdf_page_view(
            paper_id=paper_id,
            title=str(row["title"]),
            page=page,
            page_count=page_count,
            highlight=highlight,
        )

    @app.get(
        "/library/{paper_id}/pdf/pages/{page_number}.png",
        include_in_schema=False,
    )
    def paper_pdf_page_image(
        request: Request,
        paper_id: str,
        page_number: int,
    ) -> Response:
        _row, path = _active_pdf(request, paper_id)
        if page_number < 1 or page_number > int(_row["page_count"]):
            raise HTTPException(status_code=404, detail="PDF page not found")
        try:
            image = render_pdf_page_isolated(
                path, page_number, request.app.state.settings
            )
        except PdfRenderError as exc:
            raise HTTPException(
                status_code=404 if exc.page_not_found else 422,
                detail="The stored PDF cannot be rendered",
            ) from exc
        return Response(
            image,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.get("/api/runs")
    def list_runs(
        request: Request, limit: int = Query(default=50, ge=1, le=200)
    ) -> list[dict[str, object]]:
        with request.app.state.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT r.run_id, r.paper_id, r.document_version_id, r.run_kind, r.status,
                       r.current_step, r.retry_count, r.updated_at, r.error_code,
                       r.error_message, r.cancel_requested, p.title
                FROM pipeline_runs r JOIN papers p ON p.paper_id = r.paper_id
                ORDER BY r.updated_at DESC, r.run_id DESC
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
            run_data = dict(run)
            step_data = [dict(step) for step in steps]
            timing = estimate_run_timing(connection, run_data, step_data)
            diagnostics = (
                run_diagnostics(connection, run_data)
                if run_data["status"] == "failed"
                else None
            )
        return {
            "run": run_data,
            "steps": step_data,
            "events": [dict(event) for event in events],
            "timing": timing,
            "diagnostics": diagnostics,
        }

    @app.post("/api/runs/{run_id}/cancel")
    def cancel_run(request: Request, run_id: str) -> dict[str, object]:
        now = utc_now()
        with request.app.state.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                run = connection.execute(
                    "SELECT status, current_step, cancel_requested FROM pipeline_runs WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
                if run is None:
                    raise HTTPException(status_code=404, detail="Run not found")
                if run["status"] == "running" and run["cancel_requested"]:
                    connection.rollback()
                    return {
                        "run_id": run_id,
                        "status": "cancel_requested",
                        "current_step": run["current_step"],
                        "message": "Cancellation is already waiting for a safe checkpoint.",
                    }
                if run["status"] in {"active", "completed", "failed", "cancelled"}:
                    raise HTTPException(
                        status_code=409,
                        detail=f"A {run['status']} run cannot be cancelled.",
                    )
                if run["status"] == "running":
                    connection.execute(
                        """
                        UPDATE pipeline_runs SET cancel_requested = 1, updated_at = ?
                        WHERE run_id = ? AND status = 'running'
                        """,
                        (now, run_id),
                    )
                    event_type = "cancel_requested"
                    target_status = "running"
                    response_status = "cancel_requested"
                    message = (
                        "Cancellation requested. The current external model/parser call may "
                        "finish. Completed safe checkpoints are preserved, and nothing from "
                        "the cancelled run will be activated."
                    )
                else:
                    connection.execute(
                        """
                        UPDATE pipeline_runs SET status = 'cancelled', cancel_requested = 1,
                          updated_at = ?, finished_at = ?, lease_owner = NULL,
                          lease_expires_at = NULL
                        WHERE run_id = ?
                        """,
                        (now, now, run_id),
                    )
                    event_type = "cancelled"
                    target_status = "cancelled"
                    response_status = "cancelled"
                    message = (
                        "The queued ingestion was cancelled before the next step began."
                    )
                connection.execute(
                    """
                    INSERT INTO pipeline_run_events (
                      event_id, run_id, event_type, from_status, to_status,
                      details_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("event"),
                        run_id,
                        event_type,
                        run["status"],
                        target_status,
                        json.dumps({"step": run["current_step"]}),
                        now,
                    ),
                )
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
        return {
            "run_id": run_id,
            "status": response_status,
            "current_step": run["current_step"],
            "message": message,
            "can_resume": response_status == "cancelled",
        }

    @app.post("/api/runs/{run_id}/pause")
    def pause_run(request: Request, run_id: str) -> dict[str, object]:
        now = utc_now()
        with request.app.state.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                run = connection.execute(
                    """
                    SELECT status, current_step, pause_requested
                    FROM pipeline_runs WHERE run_id = ?
                    """,
                    (run_id,),
                ).fetchone()
                if run is None:
                    raise HTTPException(status_code=404, detail="Run not found")
                if run["status"] in {
                    "active",
                    "completed",
                    "failed",
                    "cancelled",
                }:
                    raise HTTPException(
                        status_code=409,
                        detail=f"A {run['status']} run cannot be paused.",
                    )
                if run["status"] == "paused" or run["pause_requested"]:
                    connection.rollback()
                    return {
                        "run_id": run_id,
                        "status": "paused"
                        if run["status"] == "paused"
                        else "pause_requested",
                        "current_step": run["current_step"],
                    }
                if run["status"] == "running":
                    target = "running"
                    response_status = "pause_requested"
                    event_type = "pause_requested"
                    connection.execute(
                        """
                        UPDATE pipeline_runs
                        SET pause_requested = 1, updated_at = ?
                        WHERE run_id = ? AND status = 'running'
                        """,
                        (now, run_id),
                    )
                else:
                    target = "paused"
                    response_status = "paused"
                    event_type = "paused"
                    connection.execute(
                        """
                        UPDATE pipeline_runs
                        SET status = 'paused', pause_requested = 1,
                            updated_at = ?, lease_owner = NULL,
                            lease_expires_at = NULL
                        WHERE run_id = ?
                        """,
                        (now, run_id),
                    )
                connection.execute(
                    """
                    INSERT INTO pipeline_run_events (
                      event_id, run_id, event_type, from_status, to_status,
                      details_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("event"),
                        run_id,
                        event_type,
                        run["status"],
                        target,
                        json.dumps({"step": run["current_step"]}),
                        now,
                    ),
                )
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
        return {
            "run_id": run_id,
            "status": response_status,
            "current_step": run["current_step"],
            "message": (
                "The run will pause at the next durable checkpoint."
                if response_status == "pause_requested"
                else "The run is paused before its next stage."
            ),
            "can_resume": True,
        }

    @app.post("/api/runs/{run_id}/resume")
    def resume_run(request: Request, run_id: str) -> dict[str, object]:
        now = utc_now()
        with request.app.state.database.connection() as connection, connection:
            run = connection.execute(
                "SELECT status, current_step FROM pipeline_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run is None:
                raise HTTPException(status_code=404, detail="Run not found")
            if (
                run["status"]
                not in {
                    "cancelled",
                    "paused",
                    "recovery_required",
                }
                or not run["current_step"]
            ):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Only a cancelled, paused, or recovery-required run "
                        "with a remaining stage can be resumed."
                    ),
                )
            connection.execute(
                """
                UPDATE pipeline_runs SET status = 'queued',
                  cancel_requested = 0, pause_requested = 0,
                  updated_at = ?, finished_at = NULL, error_code = NULL,
                  error_message = NULL
                WHERE run_id = ?
                """,
                (now, run_id),
            )
            connection.execute(
                """
                INSERT INTO pipeline_run_events (
                  event_id, run_id, event_type, from_status, to_status,
                  details_json, created_at
                ) VALUES (?, ?, 'requeued', ?, 'queued', ?, ?)
                """,
                (
                    new_id("event"),
                    run_id,
                    run["status"],
                    json.dumps({"step": run["current_step"]}),
                    now,
                ),
            )
        return {
            "run_id": run_id,
            "status": "queued",
            "current_step": run["current_step"],
        }

    @app.get("/api/parser-review")
    def list_parser_review(
        request: Request,
        status: str = Query(default="pending"),
        limit: int = Query(default=200, ge=1, le=1000),
        active_only: bool = Query(default=False),
    ) -> dict[str, object]:
        items = request.app.state.parser_review.list_items(
            status=status,
            limit=limit,
            active_only=active_only,
        )
        return {"items": items, "count": len(items)}

    @app.get("/api/parser-review/summary")
    def parser_review_summary(
        request: Request,
        run_id: str | None = Query(default=None),
        active_only: bool = Query(default=False),
    ) -> dict[str, object]:
        return request.app.state.parser_review.summary(
            run_id=run_id,
            active_only=active_only,
        )

    @app.get("/api/parser-review/batches")
    def list_parser_review_batches(
        request: Request,
        status: str = Query(default="pending"),
        limit: int = Query(default=200, ge=1, le=1000),
        active_only: bool = Query(default=False),
    ) -> dict[str, object]:
        batches = request.app.state.parser_review.list_batches(
            status=status,
            limit=limit,
            active_only=active_only,
        )
        return {
            "policy_version": "review-region-batch-v1",
            "batches": batches,
            "count": len(batches),
            "item_count": sum(int(batch["item_count"]) for batch in batches),
        }

    @app.post("/api/parser-review/{review_item_id}/decision")
    def decide_parser_review(
        request: Request,
        review_item_id: str,
        decision: str = Form(...),
        reviewer: str = Form(default="local_user"),
        value_json: str = Form(default="{}"),
    ) -> dict[str, object]:
        if decision not in {"accepted", "edited", "rejected", "resolved"}:
            raise HTTPException(
                status_code=422, detail="Unsupported parser review decision."
            )
        try:
            value = json.loads(value_json)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=422, detail="value_json must be valid JSON."
            ) from exc
        if not isinstance(value, dict):
            raise HTTPException(
                status_code=422, detail="value_json must be a JSON object."
            )
        return request.app.state.parser_review.decide(
            review_item_id,
            decision=decision,
            reviewer=reviewer,
            value=value,
        )

    @app.post("/api/runs/{run_id}/exclude-failed")
    def exclude_failed(
        request: Request, run_id: str, reason: str = Form(...)
    ) -> dict[str, object]:
        now = utc_now()
        with request.app.state.database.connection() as connection, connection:
            run = connection.execute(
                "SELECT status, current_step FROM pipeline_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run is None:
                raise HTTPException(status_code=404, detail="Run not found")
            if run["status"] != "failed" or run["current_step"] != "I3_verify":
                raise HTTPException(
                    status_code=409, detail="Only failed I3 fields can be excluded"
                )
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
                raise HTTPException(
                    status_code=409, detail="No failed fields are available"
                )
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
                (
                    new_id("event"),
                    run_id,
                    json.dumps({"excluded_fields": len(targets)}),
                    now,
                ),
            )
        return {"run_id": run_id, "status": "queued", "excluded_fields": len(targets)}

    @app.post("/api/runs/{run_id}/retry-verification")
    def retry_verification(request: Request, run_id: str) -> dict[str, object]:
        try:
            return requeue_failed_verification(request.app.state.database, run_id)
        except VerificationRetryError as exc:
            status_code = 404 if str(exc) == "Run not found" else 409
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    @app.post("/api/runs/{run_id}/retry-parse")
    def retry_parse(request: Request, run_id: str) -> dict[str, object]:
        """Retry a failed parse checkpoint without creating a duplicate paper or run."""
        now = utc_now()
        with request.app.state.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                run = connection.execute(
                    """
                    SELECT status, current_step, lease_owner, lease_expires_at
                    FROM pipeline_runs WHERE run_id = ?
                    """,
                    (run_id,),
                ).fetchone()
                if run is None:
                    raise HTTPException(status_code=404, detail="Run not found")
                if run["status"] != "failed" or run["current_step"] != "I1_parse":
                    raise HTTPException(
                        status_code=409,
                        detail="Only a failed I1 parse can be retried.",
                    )
                if (
                    run["lease_owner"] is not None
                    or run["lease_expires_at"] is not None
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="The failed parse still has an active worker lease.",
                    )
                persisted_parse = connection.execute(
                    "SELECT 1 FROM document_parses WHERE run_id = ? LIMIT 1",
                    (run_id,),
                ).fetchone()
                if persisted_parse is not None:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "A parse checkpoint already exists for this run; "
                            "refusing to create a duplicate."
                        ),
                    )
                connection.execute(
                    """
                    UPDATE pipeline_runs
                    SET status = 'queued', retry_count = 0,
                        error_code = NULL, error_message = NULL,
                        finished_at = NULL, updated_at = ?,
                        cancel_requested = 0, pause_requested = 0
                    WHERE run_id = ?
                    """,
                    (now, run_id),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_run_events (
                      event_id, run_id, event_type, from_status, to_status,
                      details_json, created_at
                    ) VALUES (?, ?, 'requeued', 'failed', 'queued', ?, ?)
                    """,
                    (
                        new_id("event"),
                        run_id,
                        json.dumps(
                            {"step": "I1_parse", "reason": "manual_parse_retry"}
                        ),
                        now,
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return {
            "run_id": run_id,
            "status": "queued",
            "current_step": "I1_parse",
        }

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
                raise HTTPException(
                    status_code=409, detail="No reusable verified parse exists"
                )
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
                    json.dumps(
                        {"reused_parse_id": parse["parse_id"], "source_run_id": run_id}
                    ),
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
                    json.dumps(
                        {"source_run_id": run_id, "reused_parse_id": parse["parse_id"]}
                    ),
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

    @app.post("/api/runs/{run_id}/recover-parser-grounded", status_code=201)
    def recover_parser_grounded(request: Request, run_id: str) -> dict[str, object]:
        try:
            return ParserGroundedRecoveryService(request.app.state.database).recover(
                run_id
            )
        except ParserGroundedRecoveryError as exc:
            message = str(exc)
            status_code = 404 if message == "Source run not found" else 409
            raise HTTPException(status_code=status_code, detail=message) from exc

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

    @app.get("/api/source-regions/{source_region_id}/image")
    def source_region_image(request: Request, source_region_id: str) -> Response:
        try:
            image = render_source_region_isolated(
                request.app.state.database,
                source_region_id,
                request.app.state.settings,
            )
        except PdfRenderError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return Response(
            content=image,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=300"},
        )

    @app.get("/api/retrieval/preview")
    def retrieval_preview(
        request: Request,
        q: str = Query(min_length=2, max_length=2000),
        limit: int = Query(default=10, ge=1, le=50),
    ) -> dict[str, object]:
        return request.app.state.retrieval.search(q, limit=limit)

    @app.get("/api/retrieval/coverage")
    def retrieval_coverage(
        request: Request,
        q: str = Query(min_length=2, max_length=2000),
        candidate_limit: int | None = Query(default=None, ge=1, le=100),
        selection_limit: int | None = Query(default=None, ge=1, le=50),
    ) -> dict[str, object]:
        return request.app.state.coverage.check(
            q,
            candidate_limit=candidate_limit,
            selection_limit=selection_limit,
        )

    @app.post("/api/ask")
    def ask(request: Request, payload: AskRequest) -> dict[str, object]:
        _require_generation_profile(request)
        try:
            return request.app.state.ask.ask(
                paper=payload.paper,
                question=payload.question,
            )
        except PaperNotFound:
            raise HTTPException(status_code=404, detail="Active paper not found")

    @app.post("/api/ask/corpus")
    def ask_corpus(request: Request, payload: CorpusAskRequest) -> dict[str, object]:
        _require_generation_profile(request)
        started = time.monotonic()
        coverage = request.app.state.coverage.check(payload.question)
        result = request.app.state.ask.ask_corpus(
            question=payload.question,
            coverage=coverage,
        )
        elapsed = round(time.monotonic() - started, 3)
        result["query_timing"] = {
            "wall_seconds": elapsed,
            "soft_target_seconds": 60,
            "hard_cutoff_seconds": 120,
            "soft_target_met": elapsed <= 60,
            "hard_cutoff_met": elapsed <= 120,
            "extension_used": elapsed > 60,
            "extension_improvement_recorded": False,
        }
        return result

    @app.post("/api/reviews/claims/{claim_id}")
    def approve_reviewed_claim(
        request: Request,
        claim_id: str,
        proposed_claim_text: str = Form(...),
        proposed_claim_kind: str = Form(...),
        reason: str = Form(...),
        confirm: bool = Form(False),
    ) -> dict[str, object]:
        if not confirm:
            raise HTTPException(
                status_code=422,
                detail="Confirm that you checked the original PDF and exact evidence.",
            )
        return request.app.state.review.approve_claim(
            claim_id,
            proposed_claim_text=proposed_claim_text,
            proposed_claim_kind=proposed_claim_kind,
            reason=reason,
        )

    @app.post("/api/reviews/claims/{claim_id}/reject")
    def reject_reviewed_claim(
        request: Request,
        claim_id: str,
        reason: str = Form(...),
    ) -> dict[str, object]:
        return request.app.state.review.reject_claim(claim_id, reason=reason)

    @app.post("/api/reviews/{correction_id}/revoke")
    def revoke_review_decision(
        request: Request,
        correction_id: str,
        reason: str = Form(...),
    ) -> dict[str, object]:
        return request.app.state.review.revoke_decision(correction_id, reason=reason)

    @app.get("/api/query-runs/{query_run_id}")
    def query_detail(request: Request, query_run_id: str) -> dict[str, object]:
        try:
            detail = request.app.state.ask.query_detail(query_run_id)
            detail["answer_review_history"] = request.app.state.answer_review.history(
                query_run_id
            )
            return detail
        except KeyError:
            raise HTTPException(status_code=404, detail="Query run not found")

    @app.post("/api/query-runs/{query_run_id}/review")
    def review_answer(request: Request, query_run_id: str) -> dict[str, object]:
        try:
            return request.app.state.answer_review.review(query_run_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Query run not found")

    @app.get("/api/query-runs/{query_run_id}/review-history")
    def answer_review_history(request: Request, query_run_id: str) -> dict[str, object]:
        try:
            return request.app.state.answer_review.history(query_run_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Query run not found")

    @app.post("/api/query-runs/{query_run_id}/revisions", status_code=201)
    def create_answer_revision(
        request: Request,
        query_run_id: str,
        revision: AnswerRevisionRequest,
    ) -> dict[str, object]:
        try:
            return request.app.state.answer_review.create_accepted_revision(
                query_run_id,
                revision,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Query run not found")

    @app.post("/api/query-runs/{query_run_id}/claims/{answer_claim_key}/feedback")
    def submit_answer_claim_feedback(
        request: Request,
        query_run_id: str,
        answer_claim_key: str,
        verdict: str = Form(...),
        reason: str | None = Form(default=None),
        labels_version: str = Form(default="human-feedback-v1"),
    ) -> dict[str, object]:
        if verdict not in {
            "supported",
            "partially_supported",
            "unsupported",
        }:
            raise HTTPException(status_code=422, detail="Invalid feedback verdict")
        return request.app.state.feedback.submit_answer_claim(
            query_run_id=query_run_id,
            answer_claim_key=answer_claim_key,
            verdict=verdict,
            reason=reason,
            labels_version=labels_version,
        )

    @app.post("/api/evaluation-fixtures/materialize")
    def materialize_feedback_fixtures(
        request: Request,
        labels_version: str = Form(default="human-feedback-v1"),
    ) -> dict[str, object]:
        return request.app.state.feedback.materialize_candidates(
            labels_version=labels_version
        )

    @app.get("/api/evaluation-fixtures")
    def list_feedback_fixtures(
        request: Request, status: str = Query(default="candidate")
    ) -> dict[str, object]:
        if status not in {"candidate", "accepted", "rejected", "exported"}:
            raise HTTPException(status_code=422, detail="Invalid fixture status")
        fixtures = request.app.state.feedback.list_candidates(status=status)
        return {"status": status, "count": len(fixtures), "fixtures": fixtures}

    @app.post("/api/evaluation-fixtures/{fixture_candidate_id}")
    def decide_feedback_fixture(
        request: Request,
        fixture_candidate_id: str,
        status: str = Form(...),
    ) -> dict[str, object]:
        if status not in {"accepted", "rejected"}:
            raise HTTPException(status_code=422, detail="Invalid fixture decision")
        return request.app.state.feedback.decide_candidate(
            fixture_candidate_id, status=status
        )

    @app.post("/api/evaluations/phase1")
    def run_phase1_goldens(request: Request) -> dict[str, object]:
        return request.app.state.goldens.run()

    @app.post("/api/uploads", status_code=201)
    def upload_pdf(
        request: Request,
        file: UploadFile = File(...),  # noqa: B008 - FastAPI dependency marker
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
        if not isinstance(authors, list) or not all(
            isinstance(author, str) for author in authors
        ):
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
