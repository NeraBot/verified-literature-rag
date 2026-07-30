# Verified Literature RAG v0.1.0-alpha.3

Status: corrective, unsigned Windows alpha.

Alpha.3 withdraws the alpha.2 query and parser runtime path. Alpha.2 could
finish an ingestion without invoking the required selective Docling
specialist, left corpus-index refresh work pending, and routed ordinary
parser-grounded prompts through a centrality-biased extractive shortcut.
Those defects could make unrelated prompts repeat a paper's method passage.

Alpha.3:

- restores the locked GROBID plus selective Docling 8 GiB parser profiles;
- packages the Docling, PyTorch, and Transformers runtime instead of
  explicitly excluding it;
- consumes the durable corpus-index refresh queue automatically after
  activation;
- requires a current hybrid lexical/dense/vector corpus generation for
  parser-grounded questions;
- constructs direct-relevance, coverage-diversity, and
  qualification/conflict evidence views without three LLM calls;
- performs one bounded local source adjudication, followed by deterministic
  citation, numeric, qualification, attribution, and no-inference guards;
- treats a paper-title match as a paper boundary rather than evidence that
  every object in the paper answers the question;
- restricts document centrality to method/overview questions so formulas,
  experiments, results, and limitations retain their own intent ranking;
- abstains when accepted source evidence does not support the prompt; and
- retains the 60-second target and 120-second hard query boundary.

The application remains local-first. Docker Desktop supplies the managed
digest-pinned GROBID service, Ollama supplies local embeddings and generation,
and user documents, prompts, evidence, and reviews are not sent off-device.
Initial dependency and model downloads require user-selected network access;
runtime document processing remains local.

Known alpha boundaries:

- the standard 16 GiB Qwen profile can consume its bounded output allowance
  in high-reasoning tokens without returning the required final JSON payload;
  the request is then rejected and the answer uses an exact, cited,
  deterministic source excerpt instead. The query trace identifies this as
  `fallback_accepted`; it is not represented as successful model
  adjudication;
- formula answers reproduce accepted parser text faithfully, including any
  visible symbol or encoding defect that still requires parser improvement or
  human review; and
- Docker Desktop remains required for the managed GROBID ingestion service.

This build is intentionally unsigned. Windows may show a SmartScreen warning.
Code signing remains deferred until the application is complete.

Exact Windows artifact:

- file: `VerifiedLiteratureRAG-0.1.0-alpha.3-win-x64-unsigned.exe`;
- size: 1,758,006,894 bytes;
- SHA-256:
  `c19367d6867946af5d6fed1b47af80634926d47a9571976ceb669bd1386bfd6a`;
- frozen launcher SHA-256:
  `b3f2d0b864b3b8626023fd062fd832f7897b1f474b19803b3ed4220caaadd77a`.

The exact artifact passed current-user install, first launch, schema migration,
local-only dependency checks, PDF upload, durable cancel/restart/resume, and
uninstall on a Docker-ready Windows system. A clean-machine Docker Desktop
installation and first GROBID image pull remain a separate alpha observation.
