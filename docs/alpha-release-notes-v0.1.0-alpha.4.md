# Verified Literature RAG v0.1.0-alpha.4

Status: unsigned Windows alpha prerelease.

Alpha 4 improves the promptable local research library while preserving the
evidence-first, no-inference boundary.

Highlights:

- query transformation expands common research-question wording without
  sending prompts off-device;
- hybrid retrieval continues to combine dense BGE-M3 vectors, lexical search,
  and structured evidence-object ranking;
- three deterministic evidence views cover direct relevance,
  coverage/diversity, and qualifications/conflicts;
- one bounded local high-reasoning contextualizer may turn those views into a
  readable summary;
- every contextual statement must survive a deterministic atomic
  citation/support ledger, otherwise the application falls back to exact cited
  excerpts or abstains;
- users can remove one paper or schedule a complete library reset;
- duplicate upload and restart/idempotency controls remain enforced; and
- the application, GROBID parser, embeddings, model calls, prompts, and user
  documents remain local to the device.

Validation:

- the full Python test suite and the complete Ruff CI policy pass;
- the final Alpha 4 stress run completed ten isolated two-paper pipelines with
  zero off-device requests, no pipeline errors, no retries, no duplicate
  evidence groups, and 10/10 restart and unsupported-question controls;
- nine of ten automated supported-query quality gates passed; and
- Windows launcher, installer, clean-install, migration, first-launch, and
  uninstall checks are produced by the tag-triggered release workflow.

Known Alpha 4 boundary:

- the prompt `What results or advantages does each paper report?` abstained for
  the Adam plus Deep Residual Learning pair even though accepted evidence
  existed. This is a query-intent/relevance limitation, not an ingestion,
  citation-integrity, privacy, or restart failure. Human relevance evaluation
  remains part of the alpha program.

Other alpha boundaries:

- Docker Desktop is required for the digest-pinned managed GROBID service;
- Ollama supplies local embeddings and optional generation models;
- initial dependency/model downloads require user-selected network access;
- formula answers preserve accepted parser text, including defects still routed
  to parser or human review; and
- the installer is intentionally unsigned, so Windows may display a SmartScreen
  warning.

Do not treat this alpha as production certification. New unseen gold,
checksum-disjoint parser validation, code signing, and broader human usability
validation remain future promotion gates.
