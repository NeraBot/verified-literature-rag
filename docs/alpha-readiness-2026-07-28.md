# Evidence-first alpha readiness

Status: **historical certification passed; next alpha build blocked on P2.7B**

Field testing of Alpha 4.1 supersedes the earlier readiness conclusion for
further tester distribution. Parser startup failed or timed out on tester
machines, indexing state could appear complete before the corpus was
query-ready, and the selected Qwen profiles did not provide dependable
contextual summarization/adjudication. Safe extractive fallback protected the
evidence boundary, but a fallback-only experience does not satisfy the RAG
product goal.

The historical certification evidence below remains valid for the exact
artifacts and deterministic safety gates it measured. It must not be described
as current release readiness. The next alpha is blocked on
[`P2.7B`](p2-7b-alpha-recovery-local-generation.md), including replacement
generation-model certification, parser deployment comparison and lifecycle
stress, truthful indexing state, and clean-machine package validation.

The `alpha-readiness-v4` policy separates development alpha eligibility from
production promotion. A passing fixture suite is not sufficient: the live
application must have a healthy database, an active evidence-bearing corpus, a
fresh vector index, exact installed-model certification, and a strictly local
provider boundary.

## Readiness contract

`verified-rag alpha-readiness` checks:

- SQLite integrity and schema version 21;
- at least one active paper, accepted evidence for every active paper, and no
  evidence object left in the transient `admitted` state;
- one active LanceDB corpus generation whose run IDs, files, and embedding
  model match the live corpus;
- a passing frozen P2.5 development evaluation;
- a persisted evidence-first alpha certification for the exact installed
  8/16/32 GiB model artifacts and ten clean end-to-end stress trials;
- zero unlinked pending parser reviews on active runs;
- maximum reasoning for every optional model call;
- model-free normal I2/I3 ingestion;
- loopback-only answer and embedding providers with no remote fallback; and
- failed pipeline history and checksum-disjoint parser validation as explicit
  non-blocking warnings.

Commands:

```powershell
verified-rag alpha-init
verified-rag alpha-promotion-certify `
  --report <passing-evidence-first-alpha-promotion-v2-report.json>
verified-rag alpha-readiness
verified-rag alpha-readiness --no-provider-probe
```

The same result is exposed at `GET /api/health/alpha`.

## Historical v1 checkpoint — 2026-07-30

The former v3 gate reported `ready`. Historical certification
`er-1a703f11-97dc-4327-be90-02b28ae2cf16` persisted report SHA-256
`ac51209cc1d5fe930193c623c8324359e6b2ee518596d04e230649f4f698fac4`.
The underlying signed-off observations remain in
[`evaluation-manifests/evidence-first-alpha-promotion-v1.json`](evaluation-manifests/evidence-first-alpha-promotion-v1.json).
That report predates the ten-trial requirement and no longer satisfies v4
readiness.

The subsequent ten-trial stress run completed every ingestion and indexing
pipeline but exposed three release blockers: only 4/10 live queries met the
120-second limit, 0/6 returned answers passed strict human relevance review,
and all ten isolated databases contained parser reviews whose native ordinal
keys were not linked to evidence objects. The application now defaults to
deterministic coverage, prioritizes author-stated central passages, labels
each paper in rendered multi-paper answers, and maps parser review ordinals
fail-closed.

## V2 certification checkpoint — 2026-07-30

The remediated fresh run covered all ten unordered pairs of the five
development papers. All ten isolated upload-to-query trials passed in 225.595
seconds total. Supported queries completed in 1.007-1.198 seconds, every
statement cited an exact accepted source object, every requested paper was
covered, every unsupported question abstained, and failed runs, retries,
duplicates, off-device requests, and unlinked pending reviews were all zero.

Codex manually audited all ten answers for relevance and confirmed that they
added no interpretation.
The user elected to conduct broader end-user human relevance and usability
validation during alpha. The v2 policy requires this deferral to remain
explicit rather than treating it as completed validation.

Certification `er-28321de4-98ef-4e28-958f-859f0cd81e6b` persisted report
SHA-256
`5edef059d71a2b8e5370b333f6f268826c20baf3f3ff186ef1872ec91312a892`.
`alpha-readiness-v4` now reports `ready` with zero blockers.

Exact installed profile parity:

| Profile | Exact artifact | Single-paper wall time | Peak process memory |
| --- | --- | ---: | ---: |
| portable 8 GiB | `qwen3.5:4b-q4_K_M` | 0.0456 s | 58,466,304 B |
| standard 16 GiB | `qwen3.5:9b-q4_K_M` | 0.0423 s | 58,630,144 B |
| workstation 32 GiB | `qwen3.5:27b-q4_K_M` | 0.0980 s | 57,991,168 B |

All three produced identical evidence-state, answer, and citation hashes. Every
profile retained high reasoning, normal ingestion made zero model requests,
and the off-device request count was zero.

Additional gates passed:

- a two-paper source-summary case preserved paper attribution, cited every
  statement, did not resolve differing reports, and abstained on an unsupported
  question in 0.0908 seconds with zero model calls;
- interruption/resume, restart, duplicate suppression, review refresh,
  rollback, and migration-upgrade checks;
- one built wheel installed into an isolated virtual environment and passed
  migrations, first launch, one-model/all-model/later-model setup, ingestion,
  query, restart, and recovery;
- the full automated suite, Ruff F/E9 checks, and `git diff --check`.

## Live Adam activation

The live Adam paper reused immutable parse
`dp-09982f3e-2a95-4347-b84b-3179874bfe54`; I1 was not rerun. The new
`parser-grounded-recover` action created normal ingestion run
`r-b68df3bd-2be9-45d7-aa90-d1909bb25bcd` from the original failed I2 boundary.
It did not resume or recreate the cancelled legacy semantic run.

- I2 admitted 158 parser-grounded candidates with zero model requests.
- I3 accepted 107 and routed 51 ambiguous objects to review with zero model
  requests.
- I6 activated the paper.
- LanceDB generation
  `cig-bdf4df6e-ee76-4af6-91a7-c821bfa21d7f` indexed 72 chunks and 107
  accepted source records using local BGE-M3 embeddings.
- The live API answered “What is the method of Adam?” in 0.186 seconds with
  two exact page-1 statements, immutable evidence citations, source-fidelity
  guard status passed, and zero generation/off-device calls.

The 51 review items are not failures and cannot support an answer until
accepted. They consist of parser objects whose fidelity cannot be proven
mechanically; future parser improvements and human review can reduce that
burden without weakening the current evidence boundary.

## Corrective alpha.3 checkpoint — 2026-07-30

Alpha.3 replaces the withdrawn alpha.2 runtime path. The frozen application
again contains the locked GROBID plus selective-Docling parser stack, consumes
the durable corpus-index refresh queue after activation, and refuses
parser-grounded questions without a current hybrid lexical/dense/vector
generation. Query construction now preserves three deterministic evidence
views and makes at most one bounded local high-reasoning adjudication attempt
before citation and source-fidelity guards.

The packaged selective-Docling page canary completed in 37.62 seconds. A
two-paper, seven-question frozen query matrix selected distinct accepted
evidence for method, empirical results, limitations, formulas, and experiment
data; unsupported and negatively scoped prompts abstained. Supported questions
completed in 32.65-37.52 seconds and unsupported questions in 0.69-0.76
seconds, within the 60-second soft target. The installed 16 GiB model exhausted
its bounded high-reasoning output allowance without valid adjudication JSON,
so every supported answer was explicitly marked `fallback_accepted` and used
an exact cited deterministic excerpt. This is a disclosed model-output
limitation, not a successful learned adjudication claim.

The exact unsigned installer (SHA-256
`c19367d6867946af5d6fed1b47af80634926d47a9571976ceb669bd1386bfd6a`)
passed current-user install, schema 21, local-only state, Docker and pinned
GROBID discovery, PDF upload, durable cancel/restart/resume, and clean
uninstall. The frozen launcher SHA-256 is
`b3f2d0b864b3b8626023fd062fd832f7897b1f474b19803b3ed4220caaadd77a`.

## Remaining boundary

Alpha use is allowed with disclosure. The following remain deliberately
unclaimed:

- completed end-user human relevance and usability validation;
- checksum-disjoint unseen parser promotion validation;
- production certification on the future independent gold set;
- UI redesign and broad performance tuning; and
- automated scientific interpretation, conflict resolution, or inference.

Historical failed semantic pipelines remain visible as an audit warning. They
do not contaminate the active corpus: only the parser-grounded active run and
its accepted evidence objects are indexed.
