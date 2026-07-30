from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import httpx
import lancedb
import pymupdf
from lancedb.index import FTS

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id
from verified_rag.retrieval import EmbeddingProvider
from verified_rag.uploads import UploadService
from verified_rag.verification import requeue_failed_verification

HEALTH_CORPUS_VERSION = "dialogue-retrieval-v1"


@dataclass(frozen=True)
class HealthPaper:
    anthology_id: str
    title: str
    url: str
    filename: str
    sha256: str
    page_count: int


@dataclass(frozen=True)
class HealthQuestion:
    question_id: str
    question: str
    expected_anthology_ids: tuple[str, ...]
    kind: Literal["recall", "negative"] = "recall"
    tier: Literal["fast", "full"] = "full"


HEALTH_PAPERS = (
    HealthPaper(
        "N09-2022",
        "Shallow Semantic Parsing for Spoken Language Understanding",
        "https://aclanthology.org/N09-2022.pdf",
        "N09-2022.pdf",
        "b20b040e9f9e23bc707ee7830ce26353b8c284be4d90f076f7aa49a9f548cf36",
        4,
    ),
    HealthPaper(
        "U18-1007",
        "Exploring Textual and Speech information in Dialogue Act Classification with Speaker Domain Adaptation",
        "https://aclanthology.org/U18-1007.pdf",
        "U18-1007.pdf",
        "e2843b91005353bd1fb92ead08cc3dd95de13cd046c0f592c2395f85efa0e4bc",
        5,
    ),
    HealthPaper(
        "W13-3915",
        "Sub-lexical Dialogue Act Classification in a Spoken Dialogue System Support for the Elderly with Cognitive Disabilities",
        "https://aclanthology.org/W13-3915.pdf",
        "W13-3915.pdf",
        "0fb1b736dd685fa628db8669f49da14ee4216219a4e349a75c4396c772bb6ab9",
        6,
    ),
    HealthPaper(
        "W02-0213",
        "Dialogue Act Recognition with Bayesian Networks for Dutch Dialogues",
        "https://aclanthology.org/W02-0213.pdf",
        "W02-0213.pdf",
        "fd74e94977aaea033e04085979ef9a0c5c736fbf351a63d79cfe9646861fc7d4",
        7,
    ),
    HealthPaper(
        "N19-2003",
        "Practical Semantic Parsing for Spoken Language Understanding",
        "https://aclanthology.org/N19-2003.pdf",
        "N19-2003.pdf",
        "14c25b8904489a23a12d3c8a877737dffbe98c1a2810aa29f5cb35262d4ac2b0",
        8,
    ),
)


HEALTH_QUESTIONS = (
    HealthQuestion(
        "q-health-v1-01",
        "Which paper uses FrameNet semantic role labelling with support vector machines and tree kernels on Italian dialogue?",
        ("N09-2022",),
        tier="fast",
    ),
    HealthQuestion(
        "q-health-v1-02",
        "Which work compares English FrameNet data with an Italian FrameNet-like corpus of spoken dialogue?",
        ("N09-2022",),
    ),
    HealthQuestion(
        "q-health-v1-03",
        "Which paper combines acoustic and textual signals for dialogue act classification when transcripts come from ASR?",
        ("U18-1007",),
        tier="fast",
    ),
    HealthQuestion(
        "q-health-v1-04",
        "Which study investigates speaker domain adaptation and compares oracle with automatic speech-recognition transcripts?",
        ("U18-1007",),
    ),
    HealthQuestion(
        "q-health-v1-05",
        "Which paper classifies dialogue acts from phoneme sequences with a string-kernel SVM instead of a word language model?",
        ("W13-3915",),
        tier="fast",
    ),
    HealthQuestion(
        "q-health-v1-06",
        "Which spoken-dialogue study was designed to support elderly people with mild dementia or cognitive disabilities?",
        ("W13-3915",),
    ),
    HealthQuestion(
        "q-health-v1-07",
        "Which paper applies Bayesian networks to dialogue-act recognition in Dutch dialogues?",
        ("W02-0213",),
        tier="fast",
    ),
    HealthQuestion(
        "q-health-v1-08",
        "Which study evaluates dialogue understanding for the Karin virtual music-centre agent and a navigation agent?",
        ("W02-0213",),
    ),
    HealthQuestion(
        "q-health-v1-09",
        "Which paper proposes executable semantic parsing as a shared framework for question answering and spoken-language understanding?",
        ("N19-2003",),
        tier="fast",
    ),
    HealthQuestion(
        "q-health-v1-10",
        "Which work studies pre-training and multi-task transfer across Overnight, NLmaps, and commercial spoken-language domains?",
        ("N19-2003",),
    ),
    HealthQuestion(
        "q-health-v1-11",
        "Which papers primarily investigate dialogue-act classification or recognition?",
        ("U18-1007", "W13-3915", "W02-0213"),
    ),
    HealthQuestion(
        "q-health-v1-12",
        "Which papers explicitly address disfluencies, noisy ASR, or spontaneous-speech robustness?",
        ("N09-2022", "U18-1007", "W13-3915"),
    ),
    HealthQuestion(
        "q-health-v1-13",
        "Which papers focus on semantic parsing rather than dialogue-act classification?",
        ("N09-2022", "N19-2003"),
    ),
    HealthQuestion(
        "q-health-v1-14",
        "Which papers evaluate transfer or adaptation across languages, domains, or speakers?",
        ("N09-2022", "U18-1007", "N19-2003"),
    ),
    HealthQuestion(
        "q-health-v1-15",
        "Which papers use support vector machines as a central part of their method?",
        ("N09-2022", "W13-3915"),
    ),
    HealthQuestion(
        "q-health-v1-16",
        "What work avoids building a word language model by classifying fragments of phoneme sequences?",
        ("W13-3915",),
    ),
    HealthQuestion(
        "q-health-v1-17",
        "What paper learns executable logical forms for both database questions and voice-assistant commands?",
        ("N19-2003",),
    ),
    HealthQuestion(
        "q-health-v1-18",
        "What study tests whether audio features help when human transcripts are unavailable?",
        ("U18-1007",),
    ),
    HealthQuestion(
        "q-health-v1-19",
        "What paper labels Dutch user intentions using a directed probabilistic graphical model?",
        ("W02-0213",),
    ),
    HealthQuestion(
        "q-health-v1-20",
        "What paper ports a FrameNet labeler from written English to Italian conversational speech?",
        ("N09-2022",),
    ),
    HealthQuestion(
        "q-health-v1-21",
        "Which paper evaluates photosynthesis in tropical plants?",
        (),
        kind="negative",
        tier="fast",
    ),
    HealthQuestion(
        "q-health-v1-22",
        "Which study tests a cancer treatment in a randomized controlled trial?",
        (),
        kind="negative",
    ),
    HealthQuestion(
        "q-health-v1-23",
        "Which papers evaluate retrieval-augmented generation with large language models?",
        (),
        kind="negative",
    ),
    HealthQuestion(
        "q-health-v1-24",
        "Which paper reports COVID-19 vaccine effectiveness?",
        (),
        kind="negative",
    ),
    HealthQuestion(
        "q-health-v1-25",
        "Which study examines planetary geology using telescope observations?",
        (),
        kind="negative",
    ),
)


class CoverageService(Protocol):
    def check(
        self,
        question: str,
        *,
        candidate_limit: int | None = None,
        selection_limit: int | None = None,
    ) -> dict[str, object]: ...


class RetrievalService(Protocol):
    def search(self, question: str, *, limit: int = 20) -> dict[str, object]: ...


class HealthCorpusManager:
    """Own the isolated, checksum-pinned health fixture corpus."""

    def __init__(
        self,
        settings: Settings,
        *,
        papers: tuple[HealthPaper, ...] = HEALTH_PAPERS,
        questions: tuple[HealthQuestion, ...] = HEALTH_QUESTIONS,
    ) -> None:
        self.settings = settings
        self.papers = papers
        self.questions = questions
        self.root = settings.health_corpus_dir.resolve() / HEALTH_CORPUS_VERSION
        self.source_dir = self.root / "sources"
        self.runtime_settings = settings.model_copy(
            update={
                "data_dir": self.root / "runtime",
                "max_pdf_pages": max(settings.max_pdf_pages, 20),
            }
        )
        self.database = Database(self.runtime_settings)

    def ensure_sources(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> int:
        self.source_dir.mkdir(parents=True, exist_ok=True)
        downloaded = 0
        with httpx.Client(
            follow_redirects=True,
            timeout=self.settings.llm_timeout_seconds,
            transport=transport,
        ) as client:
            for paper in self.papers:
                path = self.source_dir / paper.filename
                if path.is_file() and self._source_matches(path, paper):
                    continue
                response = client.get(paper.url)
                response.raise_for_status()
                temporary = path.with_suffix(".pdf.part")
                temporary.write_bytes(response.content)
                if not self._source_matches(temporary, paper):
                    temporary.unlink(missing_ok=True)
                    raise ValueError(
                        f"Health source failed integrity checks: {paper.anthology_id}"
                    )
                temporary.replace(path)
                downloaded += 1
        return downloaded

    def seed_questions(self) -> None:
        self.database.initialize()
        titles = {paper.anthology_id: paper.title for paper in self.papers}
        with self.database.connection() as connection, connection:
            for item in self.questions:
                expected = {
                    "anthology_ids": list(item.expected_anthology_ids),
                    "expected_papers": [
                        titles[paper_id] for paper_id in item.expected_anthology_ids
                    ],
                    "tier": item.tier,
                }
                connection.execute(
                    """
                    INSERT INTO golden_questions (
                      question_id, question, expected_json, kind, labels_version, active
                    ) VALUES (?, ?, ?, ?, ?, 1)
                    ON CONFLICT(question_id) DO UPDATE SET
                      question = excluded.question,
                      expected_json = excluded.expected_json,
                      kind = excluded.kind,
                      labels_version = excluded.labels_version,
                      active = 1
                    """,
                    (
                        item.question_id,
                        item.question,
                        canonical_json(expected),
                        item.kind,
                        HEALTH_CORPUS_VERSION,
                    ),
                )

    def bootstrap(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, object]:
        downloaded = self.ensure_sources(transport=transport)
        self.seed_questions()
        registered = 0
        with self.database.connection() as connection:
            existing_titles = {
                row["title"] for row in connection.execute("SELECT title FROM papers")
            }
        uploads = UploadService(self.database, self.runtime_settings)
        for paper in self.papers:
            if paper.title in existing_titles:
                continue
            with (self.source_dir / paper.filename).open("rb") as source:
                uploads.register_pdf(
                    source,
                    filename=paper.filename,
                    content_type="application/pdf",
                    title=paper.title,
                    authors=[],
                    doi=None,
                )
            registered += 1
        return {
            "health_corpus_version": HEALTH_CORPUS_VERSION,
            "source_count": len(self.papers),
            "downloaded_count": downloaded,
            "registered_count": registered,
            "question_count": len(self.questions),
            "isolation": "separate_database_and_index",
        }

    def status(self) -> dict[str, object]:
        if not self.runtime_settings.database_path.is_file():
            return {
                "configured": False,
                "health_corpus_version": HEALTH_CORPUS_VERSION,
                "paper_count": 0,
                "active_paper_count": 0,
                "question_count": 0,
                "index_active": False,
                "fast_index_ready": (
                    self.root / "fast-index" / "manifest.json"
                ).is_file(),
                "fast_ready": False,
                "full_pipeline_ready": False,
            }
        with self.database.connection() as connection:
            paper_count = connection.execute("SELECT count(*) FROM papers").fetchone()[
                0
            ]
            active_count = connection.execute(
                "SELECT count(*) FROM papers WHERE status = 'active'"
            ).fetchone()[0]
            question_count = connection.execute(
                """
                SELECT count(*) FROM golden_questions
                WHERE active = 1 AND labels_version = ?
                """,
                (HEALTH_CORPUS_VERSION,),
            ).fetchone()[0]
            index_active = (
                connection.execute(
                    "SELECT 1 FROM corpus_index_generations WHERE status = 'active' LIMIT 1"
                ).fetchone()
                is not None
            )
        fast_index_ready = (self.root / "fast-index" / "manifest.json").is_file()
        return {
            "configured": True,
            "health_corpus_version": HEALTH_CORPUS_VERSION,
            "paper_count": paper_count,
            "active_paper_count": active_count,
            "question_count": question_count,
            "index_active": index_active,
            "fast_index_ready": fast_index_ready,
            "fast_ready": question_count == len(self.questions) and fast_index_ready,
            "full_pipeline_ready": active_count == len(self.papers) and index_active,
        }

    def cancel_processing(self, *, reason: str) -> dict[str, int]:
        """Cancel untouched fixture runs and stop an active one at its safe checkpoint."""
        now = utc_now()
        cancelled = 0
        requested = 0
        with self.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                rows = connection.execute(
                    """
                    SELECT run_id, status, current_step FROM pipeline_runs
                    WHERE run_kind = 'ingestion' AND status IN ('queued','running')
                    ORDER BY run_id
                    """
                ).fetchall()
                for row in rows:
                    if row["status"] == "running":
                        connection.execute(
                            """
                            UPDATE pipeline_runs SET cancel_requested = 1, updated_at = ?
                            WHERE run_id = ? AND status = 'running'
                            """,
                            (now, row["run_id"]),
                        )
                        event_type = "cancel_requested"
                        target_status = "running"
                        requested += 1
                    else:
                        connection.execute(
                            """
                            UPDATE pipeline_runs SET status = 'cancelled', cancel_requested = 1,
                              updated_at = ?, finished_at = ?, lease_owner = NULL,
                              lease_expires_at = NULL
                            WHERE run_id = ? AND status = 'queued'
                            """,
                            (now, now, row["run_id"]),
                        )
                        event_type = "cancelled"
                        target_status = "cancelled"
                        cancelled += 1
                    connection.execute(
                        """
                        INSERT INTO pipeline_run_events (
                          event_id, run_id, event_type, from_status, to_status,
                          details_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_id("event"),
                            row["run_id"],
                            event_type,
                            row["status"],
                            target_status,
                            canonical_json(
                                {"reason": reason, "step": row["current_step"]}
                            ),
                            now,
                        ),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return {"cancelled": cancelled, "cancel_requested": requested}

    def queue_inactive_reextraction(self, *, limit: int = 1) -> int:
        """Create explicit replacement runs while preserving failed fixture history."""
        self.database.initialize()
        queued = 0
        now = utc_now()
        with self.database.connection() as connection:
            config_version = connection.execute(
                "SELECT active_config_version FROM configuration_state WHERE singleton = 1"
            ).fetchone()[0]
            papers = connection.execute(
                """
                SELECT p.paper_id, p.title, dv.document_version_id
                FROM papers p
                JOIN document_versions dv ON dv.paper_id = p.paper_id
                WHERE p.status != 'active'
                  AND NOT EXISTS (
                    SELECT 1 FROM pipeline_runs pending
                    WHERE pending.paper_id = p.paper_id
                      AND pending.status IN ('queued','running','retrying','staged')
                  )
                ORDER BY p.created_at, p.paper_id
                LIMIT ?
                """,
                (max(limit, 1),),
            ).fetchall()
            connection.execute("BEGIN IMMEDIATE")
            try:
                for paper in papers:
                    parse = connection.execute(
                        """
                        SELECT parse_id FROM document_parses
                        WHERE paper_id = ? AND document_version_id = ?
                          AND status IN ('staged','active')
                        ORDER BY created_at DESC, parse_id DESC LIMIT 1
                        """,
                        (paper["paper_id"], paper["document_version_id"]),
                    ).fetchone()
                    if parse is None:
                        continue
                    run_id = new_id("run")
                    connection.execute(
                        """
                        INSERT INTO pipeline_runs (
                          run_id, paper_id, document_version_id, run_kind, status,
                          current_step, config_version, updated_at
                        ) VALUES (?, ?, ?, 're_extraction', 'queued', 'I2_extract', ?, ?)
                        """,
                        (
                            run_id,
                            paper["paper_id"],
                            paper["document_version_id"],
                            config_version,
                            now,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO pipeline_steps (
                          run_id, step_name, status, attempt, progress_current,
                          progress_total, artifact_manifest_json, started_at, finished_at
                        ) VALUES (?, 'I1_parse', 'skipped', 1, 0, 0, ?, ?, ?)
                        """,
                        (
                            run_id,
                            canonical_json(
                                {
                                    "health_fixture": True,
                                    "reused_parse_id": parse["parse_id"],
                                }
                            ),
                            now,
                            now,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO pipeline_run_events (
                          event_id, run_id, event_type, from_status, to_status,
                          details_json, created_at
                        ) VALUES (?, ?, 'requeued', 'inactive', 'queued', ?, ?)
                        """,
                        (
                            new_id("event"),
                            run_id,
                            canonical_json(
                                {
                                    "paper_title": paper["title"],
                                    "reused_parse_id": parse["parse_id"],
                                }
                            ),
                            now,
                        ),
                    )
                    queued += 1
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return queued

    def queue_failed_verification(self, *, limit: int = 1) -> int:
        """Retry failed I3 decisions without repeating a completed extraction."""

        self.database.initialize()
        with self.database.connection() as connection:
            run_ids = [
                row["run_id"]
                for row in connection.execute(
                    """
                    SELECT run_id FROM pipeline_runs
                    WHERE status = 'failed' AND current_step = 'I3_verify'
                    ORDER BY updated_at, run_id LIMIT ?
                    """,
                    (max(limit, 1),),
                ).fetchall()
            ]
        for run_id in run_ids:
            requeue_failed_verification(self.database, run_id)
        return len(run_ids)

    def latest_summary(self) -> dict[str, object]:
        status = self.status()
        if not status["configured"]:
            return {**status, "last_evaluation": None}
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT e.evaluation_run_id, e.metrics_json, e.created_at, e.finished_at,
                       count(r.question_id) AS completed_questions
                FROM evaluation_runs e
                LEFT JOIN evaluation_results r
                  ON r.evaluation_run_id = e.evaluation_run_id
                WHERE e.labels_version = ?
                GROUP BY e.evaluation_run_id
                ORDER BY e.created_at DESC, e.evaluation_run_id DESC LIMIT 1
                """,
                (HEALTH_CORPUS_VERSION,),
            ).fetchone()
        return {
            **status,
            "last_evaluation": (
                None
                if row is None
                else {
                    "evaluation_run_id": row["evaluation_run_id"],
                    "status": "completed" if row["finished_at"] else "in_progress",
                    "metrics": (
                        json.loads(row["metrics_json"]) if row["metrics_json"] else None
                    ),
                    "completed_questions": row["completed_questions"],
                    "created_at": row["created_at"],
                    "finished_at": row["finished_at"],
                }
            ),
        }

    @staticmethod
    def _source_matches(path: Path, paper: HealthPaper) -> bool:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != paper.sha256:
            return False
        try:
            with pymupdf.open(path) as document:
                return document.page_count == paper.page_count
        except pymupdf.FileDataError:
            return False


class HealthFixtureIndexBuilder:
    """Build the fast retrieval benchmark without generative extraction."""

    def __init__(
        self,
        manager: HealthCorpusManager,
        embeddings: EmbeddingProvider,
    ) -> None:
        self.manager = manager
        self.embeddings = embeddings

    def build(self) -> dict[str, object]:
        self.manager.ensure_sources()
        records: list[dict[str, object]] = []
        for paper in self.manager.papers:
            with pymupdf.open(self.manager.source_dir / paper.filename) as document:
                for page_number, page in enumerate(document, start=1):
                    page_text = " ".join(page.get_text().split())
                    records.append(
                        {
                            "record_id": f"{paper.anthology_id}:page:{page_number}",
                            "record_kind": "chunk",
                            "paper_id": paper.anthology_id,
                            "title": paper.title,
                            "page_start": page_number,
                            "text": f"{paper.title}\n{page_text}",
                        }
                    )
        vectors = self.embeddings.embed([str(record["text"]) for record in records])
        for record, vector in zip(records, vectors, strict=True):
            record["vector"] = vector
        index_dir = self.manager.root / "fast-index"
        table = lancedb.connect(str(index_dir)).create_table(
            "pages",
            data=records,
            mode="overwrite",
        )
        table.create_index("text", config=FTS(), replace=True)
        source_hashes = {
            paper.anthology_id: paper.sha256 for paper in self.manager.papers
        }
        generation_digest = hashlib.sha256(
            canonical_json(
                {
                    "version": HEALTH_CORPUS_VERSION,
                    "embedding_model": self.embeddings.model_name,
                    "sources": source_hashes,
                }
            ).encode("utf-8")
        ).hexdigest()[:16]
        manifest = {
            "format": "verified-rag-health-index-v1",
            "health_corpus_version": HEALTH_CORPUS_VERSION,
            "generation_id": f"health-index-{generation_digest}",
            "embedding_model": self.embeddings.model_name,
            "embedding_dimension": len(vectors[0]),
            "paper_count": len(self.manager.papers),
            "page_count": len(records),
            "source_hashes": source_hashes,
            "created_at": utc_now(),
        }
        (index_dir / "manifest.json").write_text(
            canonical_json(manifest),
            encoding="utf-8",
        )
        return manifest


class HealthFixtureRetrievalService:
    """Run lexical+dense retrieval only inside the pinned fast health index."""

    def __init__(
        self,
        manager: HealthCorpusManager,
        embeddings: EmbeddingProvider,
    ) -> None:
        self.manager = manager
        self.embeddings = embeddings

    def search(self, question: str, *, limit: int = 20) -> dict[str, object]:
        index_dir = self.manager.root / "fast-index"
        manifest_path = index_dir / "manifest.json"
        if not manifest_path.is_file():
            raise RuntimeError(
                "Build the fast health index before running health goldens"
            )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest["embedding_model"] != self.embeddings.model_name:
            raise RuntimeError(
                "The fast health index embedding model changed; rebuild it"
            )
        table = lancedb.connect(str(index_dir)).open_table("pages")
        vector = self.embeddings.embed([question])[0]
        channel_limit = max(limit * 4, 20)
        channels = {
            "health_lexical": table.search(
                question,
                query_type="fts",
                fts_columns="text",
            )
            .limit(channel_limit)
            .to_list(),
            "health_dense": table.search(vector, query_type="vector")
            .limit(channel_limit)
            .to_list(),
        }
        candidates = self._fuse(channels, limit)
        expected_hashes = {
            paper.anthology_id: paper.sha256 for paper in self.manager.papers
        }
        return {
            "strategy": "health_hybrid_rrf_v1",
            "corpus_index_generation_id": manifest["generation_id"],
            "embedding_model": manifest["embedding_model"],
            "active_corpus_papers": len(self.manager.papers),
            "generation_current": manifest["source_hashes"] == expected_hashes,
            "channels": {name: len(items) for name, items in channels.items()},
            "candidates": candidates,
        }

    @staticmethod
    def _fuse(
        channels: dict[str, list[dict[str, object]]],
        limit: int,
    ) -> list[dict[str, object]]:
        papers: dict[str, dict[str, object]] = {}
        for channel, items in channels.items():
            seen: set[str] = set()
            for rank, item in enumerate(items, start=1):
                paper_id = str(item["paper_id"])
                if paper_id in seen:
                    continue
                seen.add(paper_id)
                candidate = papers.setdefault(
                    paper_id,
                    {
                        "paper_id": paper_id,
                        "title": item["title"],
                        "rrf_score": 0.0,
                        "channels": [],
                        "evidence": [],
                    },
                )
                candidate["rrf_score"] = float(candidate["rrf_score"]) + 1 / (60 + rank)
                candidate["channels"].append({"channel": channel, "rank": rank})
                if len(candidate["evidence"]) < 4:
                    candidate["evidence"].append(
                        {
                            "record_id": item["record_id"],
                            "record_kind": "chunk",
                            "text": item["text"],
                            "page_start": item["page_start"],
                            "span_id": None,
                            "channel": channel,
                        }
                    )
        ranked = sorted(
            papers.values(),
            key=lambda item: (-float(item["rrf_score"]), str(item["paper_id"])),
        )
        for item in ranked:
            item["rrf_score"] = round(float(item["rrf_score"]), 8)
        return ranked[:limit]


class Phase2HealthHarness:
    """Run hidden paper-recall and negative controls and return aggregates only."""

    def __init__(
        self,
        database: Database,
        coverage: CoverageService,
        retrieval: RetrievalService | None = None,
    ) -> None:
        self.database = database
        self.coverage = coverage
        self.retrieval = retrieval

    def run(
        self,
        *,
        tier: Literal["fast", "full"] = "fast",
        code_version: str | None = None,
    ) -> dict[str, object]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM golden_questions
                WHERE active = 1 AND labels_version = ? AND kind IN ('recall','negative')
                ORDER BY question_id
                """,
                (HEALTH_CORPUS_VERSION,),
            ).fetchall()
            config_version = connection.execute(
                "SELECT active_config_version FROM configuration_state WHERE singleton = 1"
            ).fetchone()[0]
            corpus = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT paper_id, active_run_id FROM papers
                    WHERE status = 'active' ORDER BY paper_id
                    """
                )
            ]
        questions = [
            row
            for row in rows
            if tier == "full" or json.loads(row["expected_json"])["tier"] == "fast"
        ]
        now = utc_now()
        run_id = new_id("run")
        evaluation_run_id = new_id("evaluation")
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                INSERT INTO pipeline_runs (
                  run_id, run_kind, status, current_step, config_version,
                  started_at, updated_at
                ) VALUES (?, 'evaluation', 'running', 'phase2_health_goldens', ?, ?, ?)
                """,
                (run_id, config_version, now, now),
            )
            connection.execute(
                """
                INSERT INTO pipeline_steps (
                  run_id, step_name, status, attempt, progress_current, progress_total,
                  artifact_manifest_json, started_at, finished_at
                ) VALUES (?, 'phase2_health_goldens', 'running', 1, 0, ?, '{}', ?, NULL)
                """,
                (run_id, len(questions), now),
            )
            connection.execute(
                """
                INSERT INTO evaluation_runs (
                  evaluation_run_id, pipeline_run_id, labels_version,
                  corpus_snapshot_json, config_version, code_version,
                  created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evaluation_run_id,
                    run_id,
                    HEALTH_CORPUS_VERSION,
                    canonical_json(corpus),
                    config_version,
                    code_version,
                    now,
                ),
            )
        results: list[dict[str, object]] = []
        for progress, row in enumerate(questions, start=1):
            result = self._evaluate(row, tier=tier)
            results.append(result)
            with self.database.connection() as connection, connection:
                connection.execute(
                    """
                    INSERT INTO evaluation_results (
                      evaluation_run_id, question_id, status, result_json
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        evaluation_run_id,
                        result["question_id"],
                        result["status"],
                        canonical_json(result),
                    ),
                )
                connection.execute(
                    """
                    UPDATE pipeline_steps SET progress_current = ?
                    WHERE run_id = ? AND step_name = 'phase2_health_goldens'
                      AND status = 'running'
                    """,
                    (progress, run_id),
                )
                connection.execute(
                    "UPDATE pipeline_runs SET updated_at = ? WHERE run_id = ?",
                    (utc_now(), run_id),
                )
        metrics = self._metrics(results, tier)
        finished_at = utc_now()
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                UPDATE pipeline_steps
                SET status = 'completed', artifact_manifest_json = ?, finished_at = ?
                WHERE run_id = ? AND step_name = 'phase2_health_goldens'
                  AND status = 'running'
                """,
                (canonical_json(metrics), finished_at, run_id),
            )
            connection.execute(
                """
                UPDATE pipeline_runs
                SET status = 'completed', updated_at = ?, finished_at = ?
                WHERE run_id = ? AND status = 'running'
                """,
                (finished_at, finished_at, run_id),
            )
            connection.execute(
                """
                UPDATE evaluation_runs SET metrics_json = ?, finished_at = ?
                WHERE evaluation_run_id = ?
                """,
                (canonical_json(metrics), finished_at, evaluation_run_id),
            )
        return {
            "evaluation_run_id": evaluation_run_id,
            "pipeline_run_id": run_id,
            "health_corpus_version": HEALTH_CORPUS_VERSION,
            "metrics": metrics,
        }

    def _evaluate(self, row, *, tier: str) -> dict[str, object]:
        expected = set(json.loads(row["expected_json"])["expected_papers"])
        try:
            relevance_checked = not (
                tier == "fast"
                and row["kind"] == "recall"
                and self.retrieval is not None
            )
            if relevance_checked:
                outcome = self.coverage.check(
                    row["question"],
                    candidate_limit=20,
                    selection_limit=20,
                )
            else:
                outcome = self.retrieval.search(row["question"], limit=20)
            retrieved = [candidate["title"] for candidate in outcome["candidates"]]
            relevant = (
                {
                    candidate["title"]
                    for candidate in outcome["candidates"]
                    if candidate["relevance"]["relevant"]
                }
                if relevance_checked
                else set()
            )
        except Exception as exc:  # noqa: BLE001 - each health case reports its error
            return {
                "question_id": row["question_id"],
                "kind": row["kind"],
                "status": "error",
                "error_type": type(exc).__name__,
            }
        hits = {str(rank): len(expected & set(retrieved[:rank])) for rank in (1, 3, 5)}
        passed = hits["5"] == len(expected) and (
            not relevance_checked or relevant == expected
        )
        return {
            "question_id": row["question_id"],
            "kind": row["kind"],
            "status": "passed" if passed else "failed",
            "expected_count": len(expected),
            "retrieved_count": len(retrieved),
            "relevant_count": len(relevant),
            "correct_relevant_count": len(expected & relevant),
            "relevance_checked": relevance_checked,
            "hits": hits,
        }

    @staticmethod
    def _metrics(
        results: list[dict[str, object]],
        tier: str,
    ) -> dict[str, object]:
        positives = [item for item in results if item["kind"] == "recall"]
        negatives = [item for item in results if item["kind"] == "negative"]
        expected_total = sum(int(item.get("expected_count", 0)) for item in positives)
        coverage_positives = [
            item for item in positives if item.get("relevance_checked")
        ]
        coverage_expected_total = sum(
            int(item.get("expected_count", 0)) for item in coverage_positives
        )
        relevant_total = sum(
            int(item.get("relevant_count", 0)) for item in coverage_positives
        )
        correct_total = sum(
            int(item.get("correct_relevant_count", 0)) for item in coverage_positives
        )

        def recall_at(rank: int) -> float | None:
            if not expected_total:
                return None
            return (
                sum(int(item.get("hits", {}).get(str(rank), 0)) for item in positives)
                / expected_total
            )

        return {
            "tier": tier,
            "total": len(results),
            "passed": sum(item["status"] == "passed" for item in results),
            "failed": sum(item["status"] == "failed" for item in results),
            "errors": sum(item["status"] == "error" for item in results),
            "coverage_question_count": sum(
                bool(item.get("relevance_checked")) for item in results
            ),
            "paper_recall_at_1": recall_at(1),
            "paper_recall_at_3": recall_at(3),
            "paper_recall_at_5": recall_at(5),
            "relevance_recall": (
                correct_total / coverage_expected_total
                if coverage_expected_total
                else None
            ),
            "relevance_precision": correct_total / relevant_total
            if relevant_total
            else None,
            "negative_pass_rate": (
                sum(item["status"] == "passed" for item in negatives) / len(negatives)
                if negatives
                else None
            ),
        }
