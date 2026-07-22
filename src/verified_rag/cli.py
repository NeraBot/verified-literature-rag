from __future__ import annotations

import argparse
import os
import socket
import time
from pathlib import Path

import uvicorn

from verified_rag.api import create_app
from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database
from verified_rag.parsing import I1ParseHandler
from verified_rag.parser_ab import parser_ab_cli_summary, run_parser_ab
from verified_rag.extraction import I2ExtractHandler, OpenAICompatibleExtractionProvider
from verified_rag.verification import (
    I3VerifyHandler,
    OpenAICompatibleVerificationProvider,
)
from verified_rag.activation import I6ActivationHandler
from verified_rag.goldens import Phase1GoldenHarness
from verified_rag.health_corpus import (
    HealthCorpusManager,
    HealthFixtureIndexBuilder,
    HealthFixtureRetrievalService,
    Phase2HealthHarness,
)
from verified_rag.retrieval import (
    CorpusCoverageService,
    CorpusIndexBuilder,
    OpenAICompatibleEmbeddingProvider,
    OpenAICompatibleRelevanceProvider,
)
from verified_rag.worker import PipelineWorker, WorkerRepository


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="verified-rag")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser(
        "init-db", help="Create storage directories and apply migrations"
    )
    serve = subparsers.add_parser("serve", help="Run the local HTTP application")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    worker_once = subparsers.add_parser(
        "worker-once", help="Claim and execute one currently supported durable step"
    )
    worker_once.add_argument("--owner", default=f"{socket.gethostname()}-{os.getpid()}")
    worker = subparsers.add_parser(
        "worker", help="Run the durable single worker continuously"
    )
    worker.add_argument("--owner", default=f"{socket.gethostname()}-{os.getpid()}")
    worker.add_argument("--poll-seconds", type=float, default=1.0)
    subparsers.add_parser("phase1-goldens", help="Run fact/table/qualifier goldens")
    subparsers.add_parser(
        "phase2-rebuild-index",
        help="Build and atomically activate the LanceDB corpus retrieval index",
    )
    subparsers.add_parser(
        "health-corpus-bootstrap",
        help="Download, verify, and register the isolated health fixture corpus",
    )
    health_process = subparsers.add_parser(
        "health-corpus-process",
        help="Process queued health fixtures and build their isolated retrieval index",
    )
    health_process.add_argument("--max-steps", type=int, default=100)
    health_retry = subparsers.add_parser(
        "health-corpus-retry-inactive",
        help="Queue explicit I2 replacement runs for inactive parsed health fixtures",
    )
    health_retry.add_argument("--limit", type=int, default=1)
    health_verify_retry = subparsers.add_parser(
        "health-corpus-retry-verification",
        help="Retry failed health verification without repeating extraction",
    )
    health_verify_retry.add_argument("--limit", type=int, default=1)
    subparsers.add_parser(
        "health-corpus-fast-index",
        help="Build the deterministic isolated retrieval-health index",
    )
    health_check = subparsers.add_parser(
        "health-corpus-check",
        help="Run hidden health goldens and print aggregate metrics only",
    )
    health_check.add_argument("--tier", choices=("fast", "full"), default="fast")
    subparsers.add_parser(
        "health-corpus-status",
        help="Show aggregate readiness and latest health metrics",
    )
    parser_ab = subparsers.add_parser(
        "parser-ab",
        help="Compare isolated GROBID-only and selective-Docling parser outputs",
    )
    parser_ab.add_argument(
        "--pdf",
        nargs="+",
        type=Path,
        required=True,
        help="One or more PDF paths; the active application library is never modified",
    )
    parser_ab.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Evaluation root (default: DATA_DIR/evaluations/parser-ab)",
    )
    parser_ab.add_argument("--repetitions", type=int, default=1)
    return parser


def build_worker(database: Database, settings: Settings, owner: str) -> PipelineWorker:
    extraction = OpenAICompatibleExtractionProvider(settings)
    verification = OpenAICompatibleVerificationProvider(settings)
    return PipelineWorker(
        WorkerRepository(database, settings),
        owner=owner,
        handlers={
            "I1_parse": I1ParseHandler(database, settings),
            "I2_extract": I2ExtractHandler(database, settings, extraction),
            "I3_verify": I3VerifyHandler(database, settings, verification),
            "I6_activate": I6ActivationHandler(database, settings),
        },
    )


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    settings = Settings()
    if args.command == "init-db":
        Database(settings).initialize()
        print(f"Initialized {settings.database_path}")
        return
    if args.command == "serve":
        uvicorn.run(create_app(settings), host=args.host, port=args.port)
        return
    if args.command == "worker-once":
        database = Database(settings)
        database.initialize()
        worker = build_worker(database, settings, args.owner)
        claim = worker.run_once()
        print(
            f"Processed {claim.run_id}:{claim.current_step}"
            if claim
            else "No supported work queued"
        )
        return
    if args.command == "worker":
        database = Database(settings)
        database.initialize()
        worker = build_worker(database, settings, args.owner)
        try:
            while True:
                if worker.run_once() is None:
                    time.sleep(max(args.poll_seconds, 0.1))
        except KeyboardInterrupt:
            print("Worker stopped")
        return
    if args.command == "phase1-goldens":
        database = Database(settings)
        database.initialize()
        result = Phase1GoldenHarness(database).run()
        print(canonical_json(result))
        return
    if args.command == "phase2-rebuild-index":
        database = Database(settings)
        database.initialize()
        result = CorpusIndexBuilder(
            database,
            settings,
            OpenAICompatibleEmbeddingProvider(settings),
        ).build()
        print(canonical_json(result))
        return
    if args.command == "health-corpus-bootstrap":
        manager = HealthCorpusManager(settings)
        print(canonical_json(manager.bootstrap()))
        return
    if args.command == "health-corpus-process":
        manager = HealthCorpusManager(settings)
        manager.bootstrap()
        worker = build_worker(
            manager.database,
            manager.runtime_settings,
            f"health-{socket.gethostname()}-{os.getpid()}",
        )
        processed = 0
        while processed < max(args.max_steps, 1) and worker.run_once() is not None:
            processed += 1
        status = manager.status()
        if status["active_paper_count"] == len(manager.papers):
            CorpusIndexBuilder(
                manager.database,
                manager.runtime_settings,
                OpenAICompatibleEmbeddingProvider(manager.runtime_settings),
            ).build()
        print(canonical_json({"processed_steps": processed, **manager.status()}))
        return
    if args.command == "health-corpus-retry-inactive":
        manager = HealthCorpusManager(settings)
        print(
            canonical_json(
                {
                    "queued_reextractions": manager.queue_inactive_reextraction(
                        limit=args.limit
                    )
                }
            )
        )
        return
    if args.command == "health-corpus-retry-verification":
        manager = HealthCorpusManager(settings)
        print(
            canonical_json(
                {
                    "queued_verification_retries": manager.queue_failed_verification(
                        limit=args.limit
                    )
                }
            )
        )
        return
    if args.command == "health-corpus-check":
        manager = HealthCorpusManager(settings)
        embeddings = OpenAICompatibleEmbeddingProvider(manager.runtime_settings)
        retrieval = HealthFixtureRetrievalService(manager, embeddings)
        coverage = CorpusCoverageService(
            retrieval,
            manager.runtime_settings,
            OpenAICompatibleRelevanceProvider(manager.runtime_settings),
        )
        result = Phase2HealthHarness(manager.database, coverage, retrieval).run(
            tier=args.tier
        )
        print(canonical_json(result))
        return
    if args.command == "health-corpus-fast-index":
        manager = HealthCorpusManager(settings)
        embeddings = OpenAICompatibleEmbeddingProvider(manager.runtime_settings)
        print(canonical_json(HealthFixtureIndexBuilder(manager, embeddings).build()))
        return
    if args.command == "health-corpus-status":
        print(canonical_json(HealthCorpusManager(settings).latest_summary()))
        return
    if args.command == "parser-ab":
        output_root = args.output_dir or (
            settings.data_dir / "evaluations" / "parser-ab"
        )
        report = run_parser_ab(
            settings,
            args.pdf,
            output_root=output_root,
            repetitions=args.repetitions,
        )
        print(parser_ab_cli_summary(report))


if __name__ == "__main__":
    main()
