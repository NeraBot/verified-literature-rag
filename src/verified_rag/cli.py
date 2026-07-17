from __future__ import annotations

import argparse
import os
import socket

import uvicorn

from verified_rag.api import create_app
from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.parsing import I1ParseHandler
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
    return parser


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
        worker = PipelineWorker(
            WorkerRepository(database, settings),
            owner=args.owner,
            handlers={"I1_parse": I1ParseHandler(database, settings)},
        )
        claim = worker.run_once()
        print(f"Processed {claim.run_id}:{claim.current_step}" if claim else "No supported work queued")


if __name__ == "__main__":
    main()
