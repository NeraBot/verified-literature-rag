from __future__ import annotations

import time

from verified_rag.activation import I6ActivationHandler
from verified_rag.config import Settings
from verified_rag.db import Database, utc_now
from verified_rag.evidence_objects import I3EvidenceFidelityHandler
from verified_rag.extraction import I2ExtractHandler, OpenAICompatibleExtractionProvider
from verified_rag.parser_first import I2ParserFirstHandler
from verified_rag.parsing import I1ParseHandler
from verified_rag.retrieval import (
    CorpusIndexBuilder,
    OpenAICompatibleEmbeddingProvider,
)
from verified_rag.verification import (
    I3VerifyHandler,
    OpenAICompatibleVerificationProvider,
)
from verified_rag.worker import PipelineWorker, WorkerRepository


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
    pipeline = PipelineWorker(
        WorkerRepository(database, settings),
        owner=owner,
        handlers={
            "I1_parse": I1ParseHandler(database, settings),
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
