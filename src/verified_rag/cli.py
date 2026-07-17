from __future__ import annotations

import argparse
import os
import socket
import time

import uvicorn

from verified_rag.api import create_app
from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database
from verified_rag.parsing import I1ParseHandler
from verified_rag.extraction import I2ExtractHandler, OpenAICompatibleExtractionProvider
from verified_rag.verification import I3VerifyHandler, OpenAICompatibleVerificationProvider
from verified_rag.activation import I6ActivationHandler
from verified_rag.goldens import Phase1GoldenHarness
from verified_rag.worker import PipelineWorker, WorkerRepository


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="verified-rag")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("init-db", help="Create storage directories and apply migrations")
    serve = subparsers.add_parser("serve", help="Run the local HTTP application")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    worker_once = subparsers.add_parser(
        "worker-once", help="Claim and execute one currently supported durable step"
    )
    worker_once.add_argument(
        "--owner", default=f"{socket.gethostname()}-{os.getpid()}"
    )
    worker = subparsers.add_parser("worker", help="Run the durable single worker continuously")
    worker.add_argument("--owner", default=f"{socket.gethostname()}-{os.getpid()}")
    worker.add_argument("--poll-seconds", type=float, default=1.0)
    subparsers.add_parser("phase1-goldens", help="Run fact/table/qualifier goldens")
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
        print(f"Processed {claim.run_id}:{claim.current_step}" if claim else "No supported work queued")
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


if __name__ == "__main__":
    main()
