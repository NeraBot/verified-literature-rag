from __future__ import annotations

from verified_rag.activation import I6ActivationHandler
from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.evidence_objects import I3EvidenceFidelityHandler
from verified_rag.extraction import I2ExtractHandler, OpenAICompatibleExtractionProvider
from verified_rag.parser_first import I2ParserFirstHandler
from verified_rag.parsing import I1ParseHandler
from verified_rag.verification import (
    I3VerifyHandler,
    OpenAICompatibleVerificationProvider,
)
from verified_rag.worker import PipelineWorker, WorkerRepository


def build_worker(database: Database, settings: Settings, owner: str) -> PipelineWorker:
    extraction = OpenAICompatibleExtractionProvider(settings)
    verification = OpenAICompatibleVerificationProvider(settings)
    return PipelineWorker(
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
