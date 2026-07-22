# Verified Literature RAG

This repository implements the personal, single-researcher system described in
`verified-rag-design-revised.md`. Phase 1 provides an end-to-end trustworthy
single-paper path: authoritative SQLite state, durable ingestion, immutable
parse and claim provenance, source verification, atomic activation, verified
lookup, and local trust-facing UI views.

## Current vertical slice

An accepted upload is validated, hashed, duplicate-checked, and registered as
a durable ingestion run. The single worker then executes:

1. `I1_parse`: GROBID structure, exact page coordinates, chunks, tables,
   structured table cells, and references;
2. `I2_extract`: section-checkpointed, schema-constrained claims and study
   attributes. The model selects bounded sentence/table-cell aliases; application
   code reconstructs exact immutable evidence spans. Navigation summaries remain
   separately labelled and unverified;
3. `I3_verify`: deterministic quote/source-anchor checks plus contextual model
   verification of faithfulness, qualifications, and hedges; and
4. `I6_activate`: checksum a rebuildable run index and atomically expose only
   the verified extraction in SQLite.

Each parse is an immutable bundle of versioned parser components. GROBID provides
scholarly structure, while the optional pinned Docling layout extra can provide
specialist tables, formulas, and a hidden machine-facing Markdown projection.
Every component region is normalized to PDF-page coordinates. Docling tables that
materially disagree with an overlapping GROBID table are retained in the audit
bundle but marked failed and excluded from claim extraction. The original PDF is
always the human citation authority, and structured numeric values must occur in
their exact supporting quotation before contextual model verification.

Docling is routed rather than run blindly over every long paper. GROBID table,
formula, figure, and chart regions are combined with caption/math text signals and
sparse-body-page detection. Adjacent pages are included for continued tables and
captions. Papers of six pages or fewer receive a conservative full scan; longer
papers process only the selected contiguous page ranges. The immutable page map
records every routed page and reason. Docling-detected pictures/charts are retained
as inspectable regions, but plotted values are not treated as extracted data.

Pending and staged papers are never queryable. Failed fields block activation
until a changed extraction is retried or the field is explicitly excluded with
an audit record. Fast lookup returns only current verified or qualified claims
with inspectable evidence.

The first query loop is intentionally narrow: select one active paper, retrieve
matching verified claims lexically, generate a schema-constrained answer over
that ledger, and persist every answer statement's exact claim/span citations.
Questions with no matching verified claim abstain before the answer model is
called. Multi-paper synthesis and the answer reviewer remain later increments;
trial answers are explicitly marked `unreviewed_trial`.

Phase 2 has begun with a versioned embedded LanceDB corpus index. The first
increment builds dense and full-text chunk and summary collections from active
SQLite records, searches them alongside structured verified claims, fuses paper
candidates with reciprocal-rank fusion, and retains retrieval-channel provenance.
SQLite still filters every result through the active paper/run boundary. Build the
local corpus generation with `verified-rag phase2-rebuild-index`; the preview API
is `GET /api/retrieval/preview?q=...`. Paper-level coverage then uses a bounded
local model call to distinguish a retrieved candidate from a paper judged
relevant. `GET /api/retrieval/coverage?q=...` reports candidates, relevance
decisions, the selection budget, and relevant-but-unselected papers separately.

An isolated health corpus provides a stable retrieval regression check without
appearing in the Library, Review queue, or normal Ask index. Five checksum-pinned
ACL papers and 25 internal questions use a separate SQLite database and LanceDB
directory. `health-corpus-fast-index` builds a deterministic page-text index;
`health-corpus-check --tier fast` runs five paper-recall checks plus one negative
relevance control and returns aggregate metrics only. The full tier remains an
explicit slower diagnostic. `GET /api/health/retrieval` exposes readiness and the
latest aggregate result, never the hidden question text.

## Development

```powershell
python -m pip install -e ".[dev]"
# Optional local table/formula specialist:
python -m pip install -e ".[dev,layout]"
docker compose up -d grobid
verified-rag init-db
verified-rag serve
verified-rag worker
verified-rag phase1-goldens
verified-rag health-corpus-bootstrap
verified-rag health-corpus-fast-index
verified-rag health-corpus-check --tier fast
pytest
```

Configuration uses `VRAG_` environment variables; see `.env.example`. Runtime
state defaults to `./data` and is ignored by Git.

### Parser A/B evaluation

Use the isolated parser benchmark to compare GROBID alone with GROBID plus
selectively routed Docling without registering papers or touching the active
SQLite/LanceDB library:

```powershell
verified-rag parser-ab --pdf .\papers\table.pdf .\papers\formula.pdf
```

Each repetition performs one whole-document GROBID parse and gives that exact
same immutable parse to both comparison arms. The report records routed pages,
parser versions, timing, structural counts, table reconciliation verdicts,
checksums, TEI, Docling JSON, and hidden Markdown under
`data/evaluations/parser-ab/`. Use `--repetitions 2` for basic run-to-run timing
variance or `--output-dir` for a dedicated evaluation location. Count increases
are deliberately labelled as discoveries rather than accuracy: score useful,
missed, distorted, or invented content against the original PDF before deciding
whether the specialist path wins.

Docling is deliberately disabled by default. After installing the `layout` extra,
set `VRAG_DOCLING_ENABLED=true` and increase `VRAG_WORKER_LEASE_SECONDS` to more
than the Docling timeout plus 15 seconds. The subprocess has a hard wall-clock
limit, a memory/process limit, bounded output, no remote services, and no external
plugins. Its JSON and Markdown artifacts remain private local processing outputs;
they are never substituted for the raw-PDF evidence view.
The 8 GB subprocess ceiling is a measured safe default for combined table/formula
processing on the current Windows test machine; a 4 GB ceiling failed safely with
an allocation error. This is a hard ceiling, not expected steady-state usage.
`VRAG_DOCLING_MAX_ROUTED_PAGES`, `VRAG_DOCLING_NEIGHBOR_PAGES`, and
`VRAG_DOCLING_SHORT_DOCUMENT_FULL_SCAN_PAGES` bound and tune selective processing.

Open `http://127.0.0.1:8000/ask` for plain-language, one-paper grounded answers,
including suggested questions and useful coverage guidance when no verified claim
matches. Open `/review` to resolve excluded claims, reject garbage extractions,
inspect the decision archive, or revoke a decision back into the queue. Accepted
claim revisions still require checking the exact evidence and original PDF. `/upload`
provides upload/activity, while `/library` contains active papers, verified claims,
and the evidence inspector. `worker-once` remains
available for development and processes one supported durable checkpoint.

Extraction, verification, answering, coverage, and embeddings each resolve an
independent OpenAI-compatible provider endpoint. They default to the local
`VRAG_LLM_BASE_URL`; role-specific base URLs, model names, and API keys may be
configured independently. External processing is always blocked unless
`VRAG_REMOTE_PROCESSING_ENABLED=true` and the affected role is explicitly marked
`remote`. API keys remain environment-only; durable run configuration records
credential-free provider/model provenance. All providers use the same strict
schemas, evidence checks, and activation boundary. Compatibility-sensitive
decisions are recorded in `docs/architecture-decisions.md`.

I2 groups immutable parse sources into bounded section units. Each successful
unit is saved durably before the next model call, so retries reuse completed work
and cancellation stops at a safe section boundary. I3 performs deterministic
existence and page-anchor checks first, then batches only the eligible contextual
model judgments. `VRAG_EXTRACTION_UNIT_MAX_CHARS` and
`VRAG_EXTRACTION_EVIDENCE_BATCH_SIZE` bound input and structured output inside
each durable extraction unit; `VRAG_VERIFICATION_BATCH_SIZE` bounds contextual
verification calls. These provide conservative laptop tuning controls without
discarding source material.

The Compose service pins the official `grobid/grobid:0.9.0-full` image. The
full image is selected for extraction accuracy; Docker-host GPU support should
be evaluated separately on the deployment OS rather than assumed.
