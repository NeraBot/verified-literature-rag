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
4. `I6_activate`: checksum a rebuildable run index, create provenance-bearing
   verified retrieval records, schedule corpus refresh, and atomically expose
   only the verified extraction in SQLite.

Reusable extraction and verification results are keyed by source and complete
runtime-policy fingerprints. Each production stage records wall/CPU time, peak
memory, I/O, routed pages, artifact sizes, and its policy fingerprint. Local
history improves ETA and routing-cost estimates but never lowers configured
document safety limits.

Each parse is an immutable bundle of versioned parser components. GROBID provides
scholarly structure, while the optional pinned Docling layout extra can provide
specialist tables, formulas, and a hidden machine-facing Markdown projection.
Every component region is normalized to PDF-page coordinates. Docling tables that
materially disagree with an overlapping GROBID table remain as immutable
alternatives. The `table-cell-v3` reconciler validates both grids and compares
cell text, semantic row/header keys, and signed numeric multisets before the
`review-aware-fusion-v4` selector chooses a payload. Missing numeric evidence or
material row/header keys remains a hard GROBID fallback. Non-authoritative
structure-only fragments no longer veto a cleaner specialist grid; they instead
create an auditable parser-review item.
The original PDF is always the human citation authority, and structured numeric
values must occur in their exact supporting quotation before contextual model
verification.

Overlapping GROBID and Docling formulas are also reconciled deterministically.
The `formula-symbol-v2` policy renders available MathML structure, removes
LaTeX-only formatting differences, and compares normalized symbols, sequence
order, operators, identifiers, numbers, signed numbers, delimiters, and
superscript/subscript markers. Exact and symbolically equivalent specialist
formulas remain structured; material conflicts are marked failed; unmatched
specialist formulas remain partial and require later verification.

`inline-formula-consensus-v1` recovers equations that Docling preserved inside
ordinary body-text items instead of labelling as formulas. Recovery requires an
explicit equation-introducing cue plus symbol-dense mathematical syntax;
variable-heavy prose alone is not promoted. Related score/decision fragments on
one page are kept as a compound formula, source prose and PDF geometry remain
attached, and unresolved or conflicting recovery enters the review queue
without changing strict correctness.

The `tei-prose-fidelity-v1` adapter preserves more of the GROBID response instead
of flattening it: front-matter metadata, sentence boundaries and coordinates,
nested section paths, TEI identifiers, citation targets, notes, table spans,
MathML/equation labels, and internal figure labels. Raw GROBID prose remains the
immutable parser projection. A separate normalized projection repairs only
Unicode, soft-hyphen, whitespace, and line-break hyphenation noise; it does not
silently rewrite evidence or make an inexact transcription exact.

Docling is routed rather than run blindly over every long paper. The default
`region-value-v2` policy sends GROBID table/formula regions and independent
caption/math text signals to the specialist, records allowed object kinds per
page, and filters unrelated specialist objects before fusion. Existing GROBID
figures remain precision-preserving fallbacks unless independent caption text
nominates Docling; blank sparse pages and blanket neighbors are not sufficient.
Tables touching a page margin can still nominate the adjacent page. Papers of six
pages or fewer receive a conservative full scan. The immutable page map records
the routing policy, pages, reasons, and allowed kinds. The prior
`page-recall-v1` policy remains available for controlled comparisons.

Docling conversion geometry and worker lifetime are controlled independently.
`VRAG_DOCLING_SEGMENT_MAX_PAGES` bounds the pages in each conversion, while
`VRAG_DOCLING_WORKER_BATCH_MAX_PAGES` lets one isolated worker reuse its loaded
models across several conversions. Each conversion remains an atomic,
checksum-verified checkpoint even when multiple one-page conversions share a
worker. A failed batched worker is retried with isolated batches before the
existing single-page and optional CPU recovery paths. Runs can be paused and
resumed through the run API. The execution profile is `auto`, `cpu`, or `cuda`;
`auto` uses CUDA when available and records any CPU fallback. CPU and GPU runs
must produce identical canonical-selection hashes before accelerated execution
can be promoted.

For wide tables, a narrowly gated repair expands a metric header and matching
all-numeric body tails that Docling collapsed into single cells. At least two
body rows must agree on the inferred width, and the repaired cells retain
derived source coordinates. Table captions can be repaired from a nearby
same-page `Table N` caption when Docling attached a figure caption instead.
Both repairs are recorded through the same cell-validation audit data.

Pending and staged papers are never queryable. Failed fields block activation
until a changed extraction is retried or the field is explicitly excluded with
an audit record. Uncertain parser objects are quarantined in
`parser_review_items`; verified claims may still activate, but unresolved parser
objects are never counted as strict successes or admitted as verified retrieval
records. Fast lookup returns only current verified or qualified claims with
inspectable evidence.

`verified-rag parser-milestone-report` combines strict precision/recall/F1 and
exact-content metrics with review capture, unsafe escape rate, reviewer burden,
post-review quality, crash recovery, checkpoint integrity, compute, and
CPU/GPU canonical parity. Strict scoring is never weakened: “usable ingestion”
means either strictly correct or safely quarantined for review.

The first query loop remains available for one active paper. Phase 2 also
supports coverage-gated multi-paper synthesis over a deterministic verified
evidence ledger. Questions with no matching verified claim abstain before the
answer model is called. Every generated answer begins as
`unreviewed_trial`; P2.4 can then append an independent review decision and,
when needed, an accepted linked revision without rewriting the original answer.

Phase 2 has begun with a versioned embedded LanceDB corpus index. The first
increment builds dense and full-text chunk, verified-evidence, and summary
collections from active SQLite records, searches them alongside structured
verified claims, fuses paper candidates with reciprocal-rank fusion, and retains
retrieval-channel provenance and verification status. Deterministic verified
summaries and unverified navigation summaries remain separate ranking channels.
SQLite still filters every result through the active paper/run boundary. Build the
local corpus generation with `verified-rag phase2-rebuild-index`; the preview API
is `GET /api/retrieval/preview?q=...`. Paper-level coverage then uses a bounded
local model call to distinguish a retrieved candidate from a paper judged
relevant. `GET /api/retrieval/coverage?q=...` reports candidates, relevance
decisions, the selection budget, and relevant-but-unselected papers separately.
P2.1 adds SHA-256-addressed retrieval and coverage manifests, labels
unverified chunks and navigation summaries as nomination-only, rejects stale
active-run/index boundaries, and blocks corpus synthesis when a relevant paper
falls outside the selection budget. Negative controls and incomplete coverage
therefore abstain before the answer model is called.
P2.2 then builds a canonical multi-paper evidence ledger containing verified
claims, relevant study attributes, linked table cells, complete source
provenance, explicit omissions, and candidate-only cross-paper relationships.
Fair budgeting preserves at least one verified claim per supported paper;
unsupported or budget-excluded papers block partial synthesis.
P2.3 constrains generation to that ledger with typed paper, agreement, and
numeric-difference statements; explicit qualification and relationship
requirements; deterministic guards against invented numbers, causality, and
aggregation; and persisted prompt, model, schema, raw-output, and final-answer
manifests.
P2.4 independently rechecks manifest and citation identity, active-run
integrity, support, qualification, comparison safety, and answer-level
coverage. Review decisions and corrected answer revisions are immutable;
accepted corrections remain linked to the original answer and evidence ledger.
Parser feature development is paused at development-validated M4.5 until the
checksum-disjoint human-gold set is adjudicated. Phase 2 now proceeds through a
deterministic multi-paper evidence ledger, schema-constrained synthesis, and an
independent answer reviewer; the staged plan and component gates are tracked in
[`docs/phase2-roadmap.md`](docs/phase2-roadmap.md).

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
uv sync --extra dev
# Optional local table/formula specialist on CPU:
uv sync --extra dev --extra layout
# Optional Windows NVIDIA acceleration using the locked CUDA 12.6 wheels:
uv sync --extra dev --extra layout-cuda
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
parser versions, timing, structural counts, table and formula reconciliation verdicts,
checksums, TEI, Docling JSON, and hidden Markdown under
`data/evaluations/parser-ab/`. Use `--repetitions 2` for basic run-to-run timing
variance or `--output-dir` for a dedicated evaluation location. Count increases
are deliberately labelled as discoveries rather than accuracy: score useful,
missed, distorted, or invented content against the original PDF before deciding
whether the specialist path wins.

Future runs also record isolated Docling CPU time, peak committed memory, I/O,
wall time, artifact sizes, and the combined-to-GROBID time multiplier where the
operating system exposes those values. GROBID container CPU and memory remain an
external-service measurement and are labelled separately from client request
wall time.

For deterministic adapter and fusion development, replay an existing acquisition
without invoking either parser again:

```powershell
verified-rag parser-ab-replay `
  --source-report .\data\evaluations\parser-ab\<evaluation-id>\report.json `
  --output-dir .\data\evaluations\parser-ab-replay
```

Replay verifies the recorded TEI and Docling JSON checksums, records its source
report, and labels compute as adapter/fusion-only. It cannot satisfy the clean
end-to-end run required for promotion.

Score a completed report against human-reviewed, checksum-bound annotations:

```powershell
verified-rag parser-ab-score `
  --report .\data\evaluations\parser-ab\<evaluation-id>\report.json `
  --annotations .\annotations.json
```

Apply reviewed canonical-object links to a separate annotation copy, then score
review routing without modifying promoted gold:

```powershell
verified-rag parser-review-apply-links `
  --annotations .\source-annotations.json `
  --adjudication .\review-object-link-adjudication.json `
  --output .\linked-annotations.json

verified-rag parser-review-outcomes `
  --report .\data\evaluations\parser-ab\<evaluation-id>\report.json `
  --annotations .\linked-annotations.json `
  --output .\review-outcomes.json
```

Review outcomes expose separate `promotion_score`, `risk_score`, and
`review_unit_score` views. Promotion covers detection and parser-system
integrity; strict content and coordinate diagnostics remain visible in
`risk_score`. Candidates marked `queue_disposition=telemetry` are retained for
calibration evidence but do not enter the active human-review queue.

Validate the promoted five-paper human gold and all five immutable source PDFs:

```powershell
verified-rag parser-gold-validate `
  --gold .\data\evaluations\source-papers\five-paper\human-gold-v2.json
```

Validate the checksum-frozen development split (and require a future promotion
set to be source-disjoint):

```powershell
verified-rag parser-benchmark-validate `
  --manifest .\docs\evaluation-manifests\m3-5-development-v1.json `
  --source-root .\data\evaluations\source-papers\five-paper
```

The promoted gold preserves the frozen Codex v1 and independent Claude
annotations as provenance. Human adjudication resolves the crosswalk, adopts
approved object splits and additions, and gives captioned pseudocode floats
their own `algorithm` kind.

The staged parser-improvement sequence, including the implemented M3.5
utilization package and M4.2 canonical GROBID prose/metadata coordinate-review
routing, is tracked in
[`docs/parser-improvement-roadmap.md`](docs/parser-improvement-roadmap.md).

The annotation protocol records each expected table, formula, algorithm,
figure, chart, or prose item; its original-PDF pages; both parser-arm
judgements; named quality checks; and explicit false positives. For every kind
and arm, the score keeps:

- object precision, recall, and F1 with TP/FP/FN counts;
- page-presence accuracy with a finite TP/FP/FN/TN page universe;
- exact-content and coordinate accuracy, where a missed gold item is incorrect;
- optional raw/normalized exact, token precision/recall/F1, and character
  similarity diagnostics when gold and predicted transcriptions are supplied;
- independently named checks such as table grid/header/span/numeric accuracy or
  formula symbol/operator/superscript accuracy;
- per-paper, micro-average, and macro-average results.

Object extraction does not have a defensible unbounded true-negative universe,
so the scorer never reports conventional object accuracy by inventing background
regions. Its top-level `accuracy` is explicitly page-level presence/absence:
`(TP + TN) / (TP + TN + FP + FN)`. The raw PDF remains the scoring authority.

Minimal annotation shape:

```json
{
  "protocol": "parser_ab_annotations_v1",
  "evaluation_id": "er-example",
  "cases": [{
    "case_id": "case-01-example-<checksum-prefix>",
    "source_sha256": "<64 lowercase hex characters>",
    "page_count": 10,
    "gold_items": [{
      "item_id": "table-1",
      "kind": "table",
      "pages": [3],
      "required_checks": ["grid_structure", "header_roles", "numeric_exact"],
      "judgements": {
        "grobid_only": {
          "detected": true,
          "predicted_pages": [3],
          "content_exact": false,
          "coordinates_correct": true,
          "checks": {
            "grid_structure": false,
            "header_roles": false,
            "numeric_exact": true
          }
        },
        "grobid_plus_selective_docling": {
          "detected": true,
          "predicted_pages": [3],
          "content_exact": true,
          "coordinates_correct": true,
          "checks": {
            "grid_structure": true,
            "header_roles": true,
            "numeric_exact": true
          }
        }
      }
    }],
    "false_positives": []
  }]
}
```

Docling is deliberately disabled by default. After installing the `layout` or
`layout-cuda` extra,
set `VRAG_DOCLING_ENABLED=true` and increase `VRAG_WORKER_LEASE_SECONDS` to more
than the Docling timeout plus 15 seconds. On Windows, install `layout-cuda` as
shown above to select the checksum-locked CUDA 12.6 Torch and Torchvision wheels.
The `layout` and `layout-cuda` profiles are mutually exclusive, keeping the large
GPU runtime opt-in for CPU-only and low-storage machines.
`VRAG_DOCLING_EXECUTION_PROFILE=auto` selects CUDA when available and records a
CPU fallback; use `cuda` with `VRAG_DOCLING_ALLOW_CPU_FALLBACK=false` when a run
must fail instead of silently using CPU. `VRAG_DOCLING_CUDA_DEVICE` selects the
zero-based GPU. FlashAttention2 is enabled only when both the optional package
and a compatible GPU are present; ordinary CUDA remains active without it.
`VRAG_DOCLING_FORMULA_EXECUTION_PROFILE=cpu` is an opt-in hybrid diagnostic:
layout and table models stay on the selected accelerator while formula
enrichment runs on CPU. The default `same` keeps formula enrichment on the
pipeline accelerator. Every artifact records both resolved profiles.

The CUDA wheels are large and need several gigabytes of temporary extraction
space. If the system drive is constrained, set `UV_CACHE_DIR` to a path on a
larger drive for `uv sync`.

The subprocess has a hard wall-clock limit, a memory/process limit, bounded
output, no remote services, and no external plugins. Its JSON and Markdown
artifacts remain private local processing outputs; they are never substituted
for the raw-PDF evidence view.
The 8 GB subprocess ceiling is the low-memory target. Conversion segmentation
keeps page geometry bounded, while the independently bounded worker batch
amortizes model initialization. Larger batches improve throughput but increase
the amount of checkpoint work retried after a worker failure; batch isolation is
the automatic recovery path. The limit is a hard allocation ceiling, not
expected resident usage.
`VRAG_DOCLING_ROUTING_POLICY`, `VRAG_DOCLING_MAX_ROUTED_PAGES`,
`VRAG_DOCLING_NEIGHBOR_PAGES`, and
`VRAG_DOCLING_SHORT_DOCUMENT_FULL_SCAN_PAGES` bound and tune selective processing.
The configured outer timeout may be raised to 7,260 seconds so a document can
receive a full two-hour Docling window while retaining one minute for isolated
worker shutdown and artifact validation.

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
