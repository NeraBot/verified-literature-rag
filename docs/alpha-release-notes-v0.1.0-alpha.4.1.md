# Verified Literature RAG v0.1.0-alpha.4.1

Status: unsigned Windows alpha prerelease.

Alpha 4.1 is a focused GROBID reliability and setup-clarity release. It does
not change the evidence-first, local-only, no-inference product boundary.

## Fixes

- Treat GROBID protocol disconnects, including
  `Server disconnected without sending a response`, as retryable parser
  unavailability rather than permanent unknown failures.
- Verify managed GROBID readiness with a real full-text PDF request, not only
  lightweight liveness and version endpoints.
- Add a **Retry parse** action for failed I1 runs without creating duplicate
  documents or parse runs.
- Release the selected Ollama generation model before I1, start and verify
  GROBID on demand, then stop the managed parser after I1 so the two large
  runtimes do not remain resident together.
- Serialize Setup and worker lifecycle operations and reject overlapping
  parser-start requests.
- Run Setup startup in the background with a ten-minute cold-model budget.
  The page now shows observable download, model-initialization, and full-text
  verification phases with elapsed time.
- Rename the two Setup actions so **Download/Start and verify local parser**
  cannot be confused with **Open parser setup and troubleshooting guide**.
- Replace raw Setup `ConnectTimeout` messages during model initialization with
  an initializing/busy state and Docker OOM/restart/exit diagnostics.
- Tighten Windows validation so packaging-only checks cannot be presented as
  cold parser certification.

## Validation

- Ten forced-cold managed GROBID cycles alternated real BERT and Adam parses:
  10/10 passed, zero restarts, zero OOM kills, and 3.722 GiB maximum observed
  container usage under the 8 GiB limit.
- Parse time was 24.305–30.456 seconds after readiness; deliberately cold
  start/parse/stop cycles were 105.625–115.004 seconds.
- A separate fresh ten-trial, two-paper application suite completed all 20
  uploads/parses, ingestion, activation, BGE-M3/LanceDB hybrid indexing,
  unsupported-query abstention, and restart/idempotency checks with zero
  off-device requests.
- Nine of ten automated supported-query quality gates passed. The known
  Adam + Deep Residual Learning results/advantages query abstained when no
  local answer model was configured; the system did not invent an answer.
- The full Python test suite, Ruff F/E9/import checks, `git diff --check`,
  launcher build, unsigned installer build, and exact-artifact packaging
  validation are release gates.

## Known boundaries

- The 9/10 supported-query result remains a disclosed relevance limitation,
  not an ingestion or citation-integrity pass.
- Docker Desktop is required for the digest-pinned managed GROBID service.
- Ollama supplies local embeddings and optional local contextual summaries.
- Initial dependency/model downloads require user-selected network access.
- The hosted Windows artifact check is packaging lifecycle validation. It is
  not an exact-artifact cold-machine GROBID certification.
- The installer is intentionally unsigned, so Windows may show a SmartScreen
  warning.

Do not treat this alpha as production certification. Unseen-gold evaluation,
checksum-disjoint parser validation, code signing, and broader human usability
validation remain future promotion gates.
