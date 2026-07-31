from __future__ import annotations

import time
from collections.abc import Callable

import httpx

from verified_rag.activation import I6ActivationHandler
from verified_rag.config import Settings
from verified_rag.db import Database, utc_now
from verified_rag.evidence_objects import I3EvidenceFidelityHandler
from verified_rag.extraction import I2ExtractHandler, OpenAICompatibleExtractionProvider
from verified_rag.grobid_docker import GrobidDockerManager
from verified_rag.parser_first import I2ParserFirstHandler
from verified_rag.parsing import I1ParseHandler
from verified_rag.providers import ProviderPolicyError, unload_native_ollama_model
from verified_rag.retrieval import (
    CorpusIndexBuilder,
    OpenAICompatibleEmbeddingProvider,
)
from verified_rag.verification import (
    I3VerifyHandler,
    OpenAICompatibleVerificationProvider,
)
from verified_rag.worker import PipelineWorker, WorkerRepository


class ResourceAwareGrobidRuntime:
    """Serialize heavy local models so parser and generation RAM do not overlap."""

    def __init__(
        self,
        settings: Settings,
        *,
        sidecar: GrobidDockerManager | None = None,
        unload: Callable[[Settings], bool] = unload_native_ollama_model,
    ):
        self.settings = settings
        self.sidecar = sidecar or GrobidDockerManager(settings)
        self.unload = unload

    def start(self) -> object:
        try:
            self.unload(self.settings)
        except (httpx.HTTPError, OSError, ProviderPolicyError):
            # Ollama can be absent during parser-only setup. GROBID readiness
            # remains independently enforced by the sidecar manager.
            pass
        return self.sidecar.start()

    def invalidate(self) -> None:
        self.sidecar.invalidate()

    def failure_context(self) -> str | None:
        return self.sidecar.failure_context()

    def stop(self, *, timeout_seconds: float = 10.0) -> None:
        self.sidecar.stop(timeout_seconds=timeout_seconds)


class AlphaRuntimeWorker:
    """Run durable ingestion first, then consume durable index refresh work."""

    def __init__(
        self,
        database: Database,
        pipeline: PipelineWorker,
        index_builder: CorpusIndexBuilder,
    ) -> None:
        self.database = database
        self.pipeline = pipeline
        self.index_builder = index_builder
        self._next_index_attempt_at = 0.0

    def run_once(self) -> object | None:
        claim = self.pipeline.run_once()
        if claim is not None:
            return claim
        if time.monotonic() < self._next_index_attempt_at:
            return None
        with self.database.connection() as connection, connection:
            refresh = connection.execute(
                """
                SELECT refresh_id FROM retrieval_refresh_queue
                WHERE status IN ('pending','failed')
                ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END,
                         updated_at, refresh_id
                LIMIT 1
                """
            ).fetchone()
            if refresh is None:
                return None
            updated = connection.execute(
                """
                UPDATE retrieval_refresh_queue
                SET status = 'running', error_message = NULL, updated_at = ?
                WHERE refresh_id = ? AND status IN ('pending','failed')
                """,
                (utc_now(), refresh["refresh_id"]),
            ).rowcount
        if updated != 1:
            return None
        # A missing local embedding model must remain visible without turning
        # the desktop worker into a tight retry loop.
        self._next_index_attempt_at = time.monotonic() + 30.0
        return self.index_builder.build()


def build_worker(database: Database, settings: Settings, owner: str) -> AlphaRuntimeWorker:
    extraction = OpenAICompatibleExtractionProvider(settings)
    verification = OpenAICompatibleVerificationProvider(settings)
    grobid_runtime = ResourceAwareGrobidRuntime(settings)
    pipeline = PipelineWorker(
        WorkerRepository(database, settings),
        owner=owner,
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                runtime=grobid_runtime,
            ),
            "I2_extract": I2ParserFirstHandler(
                database,
                settings,
                I2ExtractHandler(database, settings, extraction),
            ),
            "I3_verify": I3EvidenceFidelityHandler(
                database,
                I3VerifyHandler(database, settings, verification),
            ),
            "I6_activate": I6ActivationHandler(database, settings),
        },
    )
    return AlphaRuntimeWorker(
        database,
        pipeline,
        CorpusIndexBuilder(
            database,
            settings,
            OpenAICompatibleEmbeddingProvider(settings),
        ),
    )
