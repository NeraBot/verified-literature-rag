from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import time
from pathlib import Path

import uvicorn

from verified_rag.access_equity import (
    AccessEquityCertificationService,
    load_profile_certification_report,
)
from verified_rag.alpha_promotion import (
    AlphaPromotionCertificationService,
    load_alpha_promotion_report,
)
from verified_rag.alpha_readiness import AlphaReadinessService
from verified_rag.api import create_app
from verified_rag.benchmark_manifest import (
    load_benchmark_manifest,
    validate_benchmark_manifest,
)
from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database
from verified_rag.evals.checker import (
    AuthoredSeedSet,
    CurrentLedgerGuard,
    authored_cases,
    load_development_papers,
    run_checker_evaluation,
    source_text_cases,
)
from verified_rag.evidence_objects import EvidenceObjectService
from verified_rag.goldens import Phase1GoldenHarness
from verified_rag.health_corpus import (
    HealthCorpusManager,
    HealthFixtureIndexBuilder,
    HealthFixtureRetrievalService,
    Phase2HealthHarness,
)
from verified_rag.milestone_benchmark import (
    build_milestone_report,
    compare_hardware_canonical_parity,
)
from verified_rag.model_profiles import LocalModelManager
from verified_rag.operational_quality import build_detection_review_outcomes
from verified_rag.parser_ab import (
    parser_ab_cli_summary,
    replay_parser_ab,
    run_parser_ab,
)
from verified_rag.parser_first import ParserGroundedRecoveryService
from verified_rag.parser_gold import (
    load_parser_gold,
    validate_parser_gold_sources,
)
from verified_rag.parser_scoring import (
    ParserScoringAnnotations,
    score_parser_ab,
    select_evaluation_cases,
)
from verified_rag.phase2_evaluation import (
    Phase2EvaluationHarness,
    load_phase2_observations,
    load_phase2_suite,
)
from verified_rag.retrieval import (
    CorpusCoverageService,
    CorpusIndexBuilder,
    OpenAICompatibleEmbeddingProvider,
    OpenAICompatibleRelevanceProvider,
)
from verified_rag.review_linking import (
    ReviewObjectLinkAdjudication,
    apply_review_object_links,
)
from verified_rag.runtime import build_worker


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="verified-rag")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser(
        "init-db", help="Create storage directories and apply migrations"
    )
    serve = subparsers.add_parser("serve", help="Run the local HTTP application")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    launch = subparsers.add_parser(
        "launch",
        help="Start the local application, durable worker, and browser together",
    )
    launch.add_argument("--host", default="127.0.0.1")
    launch.add_argument("--port", type=int, default=8000)
    launch.add_argument("--data-dir", type=Path, default=None)
    launch.add_argument("--poll-seconds", type=float, default=1.0)
    launch.add_argument("--no-browser", action="store_true")
    launch.add_argument("--preflight", action="store_true")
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
    phase2_evaluate = subparsers.add_parser(
        "phase2-evaluate",
        help="Score and persist a frozen Phase 2 component evaluation",
    )
    phase2_evaluate.add_argument("--suite", type=Path, required=True)
    phase2_evaluate.add_argument("--observations", type=Path, required=True)
    phase2_evaluate.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional JSON report path",
    )
    eval_checker = subparsers.add_parser(
        "eval-checker",
        help="Measure how often corrupted statements pass the answer checks",
    )
    eval_checker.add_argument("--seeds", type=Path, required=True)
    eval_checker.add_argument(
        "--pdf-dir",
        type=Path,
        default=None,
        help="Optional folder of development PDFs whose sentences are corrupted",
    )
    eval_checker.add_argument("--max-per-mutation", type=int, default=500)
    eval_checker.add_argument("--output", type=Path, required=True)
    eval_checker.add_argument(
        "--cases-output",
        type=Path,
        default=None,
        help="Optional per-case JSONL for auditing; contains paper text",
    )
    subparsers.add_parser(
        "alpha-init",
        help="Initialize alpha storage and print the remaining readiness blockers",
    )
    subparsers.add_parser(
        "evidence-realign",
        help=(
            "Backfill first-class evidence objects from existing parser-grounded "
            "I1 artifacts without rerunning the parser"
        ),
    )
    parser_grounded_recover = subparsers.add_parser(
        "parser-grounded-recover",
        help=(
            "Reuse a completed immutable I1 parse in a new model-free normal "
            "ingestion run; never invokes semantic re-extraction"
        ),
    )
    parser_grounded_recover.add_argument("--run-id", required=True)
    alpha_readiness = subparsers.add_parser(
        "alpha-readiness",
        help="Check database, providers, corpus, index, and P2.5 activation",
    )
    alpha_readiness.add_argument(
        "--no-provider-probe",
        action="store_true",
        help="Validate configuration without contacting model endpoints",
    )
    alpha_certify = subparsers.add_parser(
        "alpha-promotion-certify",
        help=(
            "Validate and persist a complete evidence-first alpha promotion "
            "report for the exact installed local models"
        ),
    )
    alpha_certify.add_argument("--report", type=Path, required=True)
    local_models = subparsers.add_parser(
        "local-models",
        help="List P2.6 local model profiles and measured compatibility",
    )
    local_models.add_argument(
        "--no-provider-probe",
        action="store_true",
        help="Do not contact the loopback Ollama inventory endpoint",
    )
    local_model_select = subparsers.add_parser(
        "local-model-select",
        help="Select an installed P2.6 profile for subsequent local runs",
    )
    local_model_select.add_argument("profile_id")
    local_model_install = subparsers.add_parser(
        "local-model-install",
        help="Download exactly one P2.6 profile through the local Ollama service",
    )
    local_model_install.add_argument("profile_id")
    subparsers.add_parser(
        "local-model-install-all",
        help="Download every P2.6 candidate model through local Ollama",
    )
    local_model_remove = subparsers.add_parser(
        "local-model-remove",
        help="Remove an inactive P2.6 model while preserving application data",
    )
    local_model_remove.add_argument("profile_id")
    local_model_certify = subparsers.add_parser(
        "local-model-certify",
        help="Persist a passing clean P2.6 report for an exact installed artifact",
    )
    local_model_certify.add_argument("--report", type=Path, required=True)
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
    parser_replay = subparsers.add_parser(
        "parser-ab-replay",
        help=(
            "Replay checksum-verified parser artifacts through the current "
            "adapters and fusion policies"
        ),
    )
    parser_replay.add_argument("--source-report", type=Path, required=True)
    parser_replay.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Evaluation root (default: DATA_DIR/evaluations/parser-ab-replay)",
    )
    parser_score = subparsers.add_parser(
        "parser-ab-score",
        help="Score parser A/B artifacts against human-reviewed annotations",
    )
    parser_score.add_argument("--report", type=Path, required=True)
    parser_score.add_argument("--annotations", type=Path, required=True)
    parser_score.add_argument(
        "--case-id",
        action="append",
        default=[],
        help=(
            "Score only the selected case ID; repeat for a fixed benchmark subset"
        ),
    )
    parser_score.add_argument(
        "--label",
        default=None,
        help="Stable experiment label recorded in the score manifest",
    )
    parser_score.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Score output (default: score.json next to the parser report)",
    )
    parser_gold_validate = subparsers.add_parser(
        "parser-gold-validate",
        help="Validate a promoted parser gold set and its immutable source PDFs",
    )
    parser_gold_validate.add_argument("--gold", type=Path, required=True)
    parser_gold_validate.add_argument(
        "--source-root",
        type=Path,
        default=None,
        help="PDF directory (default: the gold file's parent directory)",
    )
    parser_benchmark_validate = subparsers.add_parser(
        "parser-benchmark-validate",
        help="Validate a checksum-frozen development or unseen promotion benchmark",
    )
    parser_benchmark_validate.add_argument("--manifest", type=Path, required=True)
    parser_benchmark_validate.add_argument(
        "--source-root",
        type=Path,
        default=None,
        help="PDF and gold directory (default: the manifest's parent directory)",
    )
    parser_benchmark_validate.add_argument(
        "--development-manifest",
        type=Path,
        default=None,
        help="Required for promotion sets to prove source-checksum disjointness",
    )
    hardware_parity = subparsers.add_parser(
        "parser-hardware-parity",
        help="Verify CPU and accelerated runs produce identical canonical selections",
    )
    hardware_parity.add_argument("--cpu-report", type=Path, required=True)
    hardware_parity.add_argument(
        "--accelerated-report", type=Path, required=True
    )
    review_outcomes = subparsers.add_parser(
        "parser-review-outcomes",
        help=(
            "Map deterministic parser uncertainty to object-linked detection, "
            "content, coordinate, and system judgements without changing "
            "strict correctness"
        ),
    )
    review_outcomes.add_argument("--report", type=Path, required=True)
    review_outcomes.add_argument("--annotations", type=Path, required=True)
    review_outcomes.add_argument(
        "--arm",
        default="grobid_plus_selective_docling",
    )
    review_outcomes.add_argument("--output", type=Path, required=True)
    review_links = subparsers.add_parser(
        "parser-review-apply-links",
        help=(
            "Apply adjudicated canonical-object links to a separate scorer "
            "annotation copy without modifying promoted gold"
        ),
    )
    review_links.add_argument("--annotations", type=Path, required=True)
    review_links.add_argument("--adjudication", type=Path, required=True)
    review_links.add_argument(
        "--arm",
        default="grobid_plus_selective_docling",
    )
    review_links.add_argument("--output", type=Path, required=True)
    milestone = subparsers.add_parser(
        "parser-milestone-report",
        help=(
            "Combine strict quality, review routing, reliability, compute, "
            "and CPU/GPU parity into one promotion report"
        ),
    )
    milestone.add_argument("--score", type=Path, required=True)
    milestone.add_argument(
        "--review-outcomes",
        type=Path,
        default=None,
        help="JSON array of strict_correct/routed_to_review outcomes",
    )
    milestone.add_argument(
        "--reliability",
        type=Path,
        default=None,
        help="JSON object with pause_resume, crash_recovery, checkpoint_integrity",
    )
    milestone.add_argument("--cpu-report", type=Path, default=None)
    milestone.add_argument("--accelerated-report", type=Path, default=None)
    milestone.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "launch":
        from verified_rag.launcher import main as launcher_main

        launcher_argv = [
            "--host",
            args.host,
            "--port",
            str(args.port),
            "--poll-seconds",
            str(args.poll_seconds),
        ]
        if args.data_dir is not None:
            launcher_argv.extend(("--data-dir", str(args.data_dir)))
        if args.no_browser:
            launcher_argv.append("--no-browser")
        if args.preflight:
            launcher_argv.append("--preflight")
        raise SystemExit(launcher_main(launcher_argv))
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
    if args.command == "phase2-evaluate":
        database = Database(settings)
        database.initialize()
        report = Phase2EvaluationHarness(database).run(
            load_phase2_suite(args.suite),
            load_phase2_observations(args.observations),
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                canonical_json(report) + "\n", encoding="utf-8"
            )
        print(canonical_json(report))
        return
    if args.command == "eval-checker":
        seed_bytes = args.seeds.read_bytes()
        cases = authored_cases(AuthoredSeedSet.model_validate_json(seed_bytes))
        sources: list[dict[str, object]] = []
        if args.pdf_dir:
            papers, sources = load_development_papers(args.pdf_dir)
            cases.extend(
                source_text_cases(papers, max_per_mutation=args.max_per_mutation)
            )
        report, outcomes = run_checker_evaluation(CurrentLedgerGuard(), cases)
        report["seeds_sha256"] = hashlib.sha256(seed_bytes).hexdigest()
        report["sources"] = sources
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        if args.cases_output:
            args.cases_output.parent.mkdir(parents=True, exist_ok=True)
            args.cases_output.write_text(
                "".join(canonical_json(outcome) + "\n" for outcome in outcomes),
                encoding="utf-8",
            )
        print(
            canonical_json(
                {
                    "output": str(args.output.resolve()),
                    "case_count": report["case_count"],
                    "overall": report["overall"],
                }
            )
        )
        return
    if args.command == "alpha-init":
        service = AlphaReadinessService(Database(settings), settings)
        print(canonical_json(service.initialize()))
        return
    if args.command == "evidence-realign":
        database = Database(settings)
        database.initialize()
        print(
            canonical_json(
                EvidenceObjectService(database).backfill_parser_grounded()
            )
        )
        return
    if args.command == "parser-grounded-recover":
        database = Database(settings)
        database.initialize()
        print(
            canonical_json(
                ParserGroundedRecoveryService(database).recover(args.run_id)
            )
        )
        return
    if args.command == "alpha-readiness":
        service = AlphaReadinessService(Database(settings), settings)
        print(
            canonical_json(
                service.status(probe_providers=not args.no_provider_probe)
            )
        )
        return
    if args.command == "alpha-promotion-certify":
        database = Database(settings)
        database.initialize()
        service = AlphaPromotionCertificationService(
            database,
            LocalModelManager(settings),
        )
        print(
            canonical_json(
                service.certify(load_alpha_promotion_report(args.report))
            )
        )
        return
    if args.command == "local-models":
        manager = LocalModelManager(settings)
        print(
            canonical_json(
                manager.inventory(probe=not args.no_provider_probe)
            )
        )
        return
    if args.command == "local-model-select":
        manager = LocalModelManager(settings)
        print(canonical_json(manager.select(args.profile_id)))
        return
    if args.command == "local-model-install":
        manager = LocalModelManager(settings)
        print(canonical_json(manager.install(args.profile_id)))
        return
    if args.command == "local-model-install-all":
        manager = LocalModelManager(settings)
        print(canonical_json(manager.install_all()))
        return
    if args.command == "local-model-remove":
        manager = LocalModelManager(settings)
        print(canonical_json(manager.remove(args.profile_id)))
        return
    if args.command == "local-model-certify":
        database = Database(settings)
        database.initialize()
        service = AccessEquityCertificationService(
            database, LocalModelManager(settings)
        )
        print(
            canonical_json(
                service.certify(
                    load_profile_certification_report(args.report)
                )
            )
        )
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
        return
    if args.command == "parser-ab-replay":
        output_root = args.output_dir or (
            settings.data_dir / "evaluations" / "parser-ab-replay"
        )
        report = replay_parser_ab(
            settings,
            args.source_report,
            output_root=output_root,
        )
        print(parser_ab_cli_summary(report))
        return
    if args.command == "parser-gold-validate":
        gold = load_parser_gold(args.gold)
        source_root = args.source_root or args.gold.parent
        result = validate_parser_gold_sources(gold, source_root)
        result["gold_path"] = str(args.gold.resolve())
        result["gold_sha256"] = _file_sha256(args.gold)
        print(canonical_json(result))
        return
    if args.command == "parser-benchmark-validate":
        manifest = load_benchmark_manifest(args.manifest)
        development = (
            load_benchmark_manifest(args.development_manifest)
            if args.development_manifest
            else None
        )
        source_root = args.source_root or args.manifest.parent
        result = validate_benchmark_manifest(
            manifest,
            source_root,
            development_manifest=development,
        )
        result["manifest_path"] = str(args.manifest.resolve())
        result["manifest_sha256"] = _file_sha256(args.manifest)
        print(canonical_json(result))
        return
    if args.command == "parser-ab-score":
        report = json.loads(args.report.read_text(encoding="utf-8"))
        annotations = ParserScoringAnnotations.model_validate_json(
            args.annotations.read_text(encoding="utf-8")
        )
        if args.case_id:
            report, annotations = select_evaluation_cases(
                report, annotations, args.case_id
            )
        score = score_parser_ab(report, annotations)
        score["inputs"] = {
            "report_path": str(args.report.resolve()),
            "report_sha256": _file_sha256(args.report),
            "annotations_path": str(args.annotations.resolve()),
            "annotations_sha256": _file_sha256(args.annotations),
        }
        score["experiment"] = {
            "label": args.label,
            "selected_case_ids": score["case_ids"],
            "case_count": len(score["case_ids"]),
            "gold_object_count": score["gold_object_count"],
            "source_sha256": {
                case["case_id"]: case["source"]["sha256"]
                for case in report["cases"]
            },
            "parser_config": report.get("config", {}),
            "environment": report.get("environment", {}),
        }
        output = args.output or args.report.with_name("score.json")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(score, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(canonical_json({"score_path": str(output.resolve()), **score["aggregate"]}))
        return
    if args.command == "parser-hardware-parity":
        cpu = json.loads(args.cpu_report.read_text(encoding="utf-8"))
        accelerated = json.loads(
            args.accelerated_report.read_text(encoding="utf-8")
        )
        print(
            canonical_json(
                compare_hardware_canonical_parity(cpu, accelerated)
            )
        )
        return
    if args.command == "parser-review-outcomes":
        report = json.loads(args.report.read_text(encoding="utf-8"))
        annotations = json.loads(args.annotations.read_text(encoding="utf-8"))
        outcomes = build_detection_review_outcomes(
            report,
            annotations,
            arm=args.arm,
        )
        outcomes["inputs"] = {
            "report_path": str(args.report.resolve()),
            "report_sha256": _file_sha256(args.report),
            "annotations_path": str(args.annotations.resolve()),
            "annotations_sha256": _file_sha256(args.annotations),
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(
                outcomes,
                indent=2,
                sort_keys=True,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        print(
            canonical_json(
                {
                    "output": str(args.output.resolve()),
                    **outcomes["score"],
                    "promotion_score": outcomes["promotion_score"],
                    "risk_score": outcomes["risk_score"],
                    "review_unit_score": outcomes["review_unit_score"],
                    "task_score": outcomes["task_score"],
                    "link_adjudication_count": len(
                        outcomes["link_adjudication_queue"]
                    ),
                }
            )
        )
        return
    if args.command == "parser-review-apply-links":
        annotations = ParserScoringAnnotations.model_validate_json(
            args.annotations.read_text(encoding="utf-8")
        )
        adjudication = ReviewObjectLinkAdjudication.model_validate_json(
            args.adjudication.read_text(encoding="utf-8")
        )
        linked, summary = apply_review_object_links(
            annotations,
            adjudication,
            arm=args.arm,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            linked.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        print(
            canonical_json(
                {
                    "output": str(args.output.resolve()),
                    **summary,
                }
            )
        )
        return
    if args.command == "parser-milestone-report":
        score = json.loads(args.score.read_text(encoding="utf-8"))
        review_outcomes = (
            json.loads(args.review_outcomes.read_text(encoding="utf-8"))
            if args.review_outcomes
            else []
        )
        reliability = (
            json.loads(args.reliability.read_text(encoding="utf-8"))
            if args.reliability
            else None
        )
        cpu = (
            json.loads(args.cpu_report.read_text(encoding="utf-8"))
            if args.cpu_report
            else None
        )
        accelerated = (
            json.loads(
                args.accelerated_report.read_text(encoding="utf-8")
            )
            if args.accelerated_report
            else None
        )
        report = build_milestone_report(
            score,
            review_outcomes=review_outcomes,
            reliability=reliability,
            cpu_report=cpu,
            accelerated_report=accelerated,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        print(
            canonical_json(
                {
                    "output": str(args.output.resolve()),
                    "promotion_passed": report["promotion"]["passed"],
                }
            )
        )
        return


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


if __name__ == "__main__":
    main()
