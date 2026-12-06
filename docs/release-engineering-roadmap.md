# Release engineering roadmap

Status: **historical installer certification retained; next alpha blocked on
P2.7B field-failure remediation**

This milestone turns the certified local-first application into a reproducible,
installable, and supportable alpha release. It does not weaken the evidence
boundary, upload-to-query tests, local-only requirement, or deferred production
validation.

## Current release baseline

Current decision: **pause further Alpha 4.1 distribution pending P2.7B**.
Development certification established deterministic evidence safety and local
hybrid retrieval, but field testing exposed release-blocking contextual
generation, parser lifecycle, and readiness-state failures. See
[`p2-7b-alpha-recovery-local-generation.md`](p2-7b-alpha-recovery-local-generation.md).

- package version: `0.1.0a4.post1`;
- Python requirement: 3.12 or newer;
- exact v2 alpha certification:
  `er-28321de4-98ef-4e28-958f-859f0cd81e6b`;
- live `alpha-readiness-v4`: `ready`;
- all ten fresh isolated upload-to-query pipelines completed with local-only
  processing; the Alpha 4.1 prompt suite passed 9/10 automated quality
  gates, with the known plural results/advantages abstention disclosed in the
  release notes;
- ten forced-cold managed GROBID lifecycles alternated real BERT and Adam
  full-text parses with 10/10 success, zero restarts/OOMs, and a 3.722 GiB
  observed peak under the 8 GiB container limit;
- exact 8/16/32 GiB Qwen artifacts passed the historical deterministic safety
  matrix but are not certified for dependable contextual generation;
- one wheel already passed an isolated installation, migration, first-launch,
  ingestion, query, restart, and recovery canary; and
- the exact Alpha 4.1 unsigned installer passed current-user installation,
  schema 22, managed full-text readiness, a real BERT I1 parse,
  upload/cancel/restart/resume, local-only checks, and uninstall on a
  Docker-ready Windows machine; and
- normal ingestion is model-free and runtime inference remains loopback-only.

End-user human relevance and usability validation are alpha outcomes.
Checksum-disjoint parser validation remains a production-promotion dependency.

The next unsigned alpha must not be cut from this baseline merely by rebuilding
the installer. It requires certified replacement generation profiles, a
documented GROBID/Docling deployment decision, truthful indexing readiness,
and clean-machine lifecycle stress from the built artifact.

## Alpha delivery decision

The Windows x64 portable folder and a current-user unsigned installer are both
buildable. The installer supplies shortcuts and uninstall behavior without
administrator rights. Docker Desktop is the explicit alpha parser
prerequisite; the application manages the immutable GROBID container after
Docker is installed.

The launcher:

- stores application data under the current user's Local AppData directory;
- forces local-only inference and disables remote processing;
- applies database migrations;
- checks local Docker Desktop, Ollama, and GROBID availability;
- starts the durable ingestion worker and HTTP application together;
- opens the loopback application in the default browser; and
- detects an existing Verified Literature RAG instance before binding the port.

Ollama, Docker Desktop, and model weights remain separate local dependencies.
The installer offers Docker's official installation page when Docker Desktop
is absent; it does not silently accept third-party terms. After Docker is
ready, Setup pulls and manages the exact digest-pinned GROBID 0.9.0 full image.
Missing dependencies are reported clearly while the application and
diagnostics remain available. Code signing is explicitly deferred until the
application is complete.

## Release-candidate pipeline

`.github/workflows/release-candidate.yml` builds a wheel and source
distribution on manual dispatch or a `v*` tag, writes SHA-256 checksums, uploads
the complete artifact set, clean-installs the wheel on Linux and Windows, and
builds a zipped Windows x64 launcher plus an unsigned Inno Setup installer.
The workflow validates install, launch, migration, upload queueing, restart,
resume, and uninstall. It intentionally does not publish to PyPI or create a
GitHub Release.

Before tagging a candidate:

1. merge the scoped alpha implementation through normal review;
2. confirm CI passes on Python 3.12 and 3.13;
3. run the release-candidate workflow from the exact commit;
4. download and retain the wheel, source distribution, and checksum file;
5. verify the package version and changelog/release notes;
6. repeat the isolated local alpha workflow from the built wheel; and
7. record the commit, artifact hashes, certification ID, and test machine.

## Required before inviting alpha users

- [x] Use Windows x64 as the first end-user alpha platform; retain the Python
  wheel for development and diagnostic use.
- [x] Use an unsigned portable Windows launcher folder for the first internal
  candidate, before building a signed installer.
- [x] Build and validate an unsigned current-user Windows installer; defer
  signing until the application is complete.
- [x] Detect Ollama and GROBID locally, start an already-installed Ollama
  service on request, and keep model downloads user-initiated and off-device
  corpus count zero.
- [x] Add first-run disk-space, RAM, provider, and loopback health checks.
- [x] Implement a fail-closed managed GROBID sidecar contract with loopback
  startup, version and health checks, critical checksums, ownership-aware
  shutdown, bounded logs, and optional release-package staging.
- [x] Require Docker Desktop for alpha ingestion and manage an immutable
  GROBID 0.9.0 full container with loopback-only publication, bounded
  resources, no paper mounts, and exact version/revision checks.
- [ ] Run clean-machine Windows validation of Docker installation, first image
  pull, parser startup, ingestion, restart, and recovery.
- [x] Add backup/export guidance before migrations and an uninstall policy
  that preserves user libraries by default.
- [x] Add release notes, known limitations, privacy statement, and issue
  reporting instructions.
- [ ] Verify one-model, all-model, and later-model flows on clean machines.
- [ ] Verify CPU-only and supported NVIDIA configurations.
- [ ] Exercise interrupted model download, interrupted ingestion, restart,
  rollback, and recovery from the packaged application.
- [ ] Recruit the initial alpha cohort and define relevance/usability feedback
  fields without collecting paper content by default.

## Signing and provenance

The first distributable candidate should include:

- immutable Git commit and version;
- wheel and source-distribution SHA-256 values;
- v2 alpha certification ID and report hash;
- dependency lockfile;
- generated dependency/license inventory;
- build workflow run URL;
- supported-platform statement; and
- code-signing identity if an executable bootstrapper is selected.

Publishing to PyPI, automatic updates, telemetry, crash uploads, and a signed
OS installer require separate explicit decisions. No release workflow should
upload user documents, prompts, evidence, reviews, logs, or database files.

## Suggested sequence

1. **R1 — Source and artifact freeze:** merge, tag an internal candidate, and
   produce hashed wheel/source artifacts.
2. **R2 — Clean-machine matrix:** validate setup, local dependencies, model
   choices, ingestion, prompting, restart, recovery, and uninstall.
3. **R3 — Alpha delivery UX:** implement the selected bootstrap/install path
   with progress, resume, disk/RAM checks, and local-only explanations.
4. **R4 — Alpha operations:** publish release notes and support guidance, then
   begin the bounded cohort with human relevance/usability collection.
5. **R5 — Post-alpha hardening:** address observed defects and complete unseen
   parser validation before considering production promotion.

The Windows launcher job runs
`packaging/windows/validate_clean_install.ps1` on the fresh Actions runner
before archiving. The gate validates the frozen executable, schema migration,
dependency report, PDF upload, durable cancellation, restart, resume, and
local-only state. That hosted-runner check is a packaging lifecycle check; it
does not certify parser execution and its v2 report says
`packaging_passed_ingestion_not_run`. Its machine-readable report ships beside
the ZIP.
The same job uses pinned Inno Setup 6.7.1 and
`packaging/windows/validate_installer.ps1`; the generated executable remains
explicitly unsigned.

A release that claims cold GROBID compatibility must additionally run the
installed executable on a disposable Windows machine where Docker Desktop is
ready but the pinned GROBID image is absent:

```powershell
.\packaging\windows\validate_installer.ps1 `
  -Installer .\dist\installer\VerifiedLiteratureRAG-<version>-win-x64-unsigned.exe `
  -RequireGrobidParse `
  -RequireColdGrobid `
  -IngestionPdf C:\validation\bert.pdf
```

That gate downloads the exact pinned image, waits for a real
`processFulltextDocument` warmup, uploads the supplied real paper through the
installed application, and refuses to pass until I1 has produced its durable
parse checkpoint. A warm shared container cannot satisfy
`-RequireColdGrobid`.

The steady-state resource gate is separate: load the selected Ollama profile,
submit a real upload, confirm the generation model is unloaded before I1,
confirm the managed GROBID container is released after I1, and repeat real
BERT/Adam parses while checking Docker restart and OOM state. Parser and
generation runtimes must not remain resident together on the 8 or 16 GB
profiles.

The locally recertified alpha.3 installer is 1,758,006,894 bytes with SHA-256
`c19367d6867946af5d6fed1b47af80634926d47a9571976ceb669bd1386bfd6a`.
This recertification proves installer and application behavior on a
Docker-ready Windows machine. It does not close the separate unchecked gate
for installing Docker Desktop and pulling the pinned GROBID image on a truly
clean machine.
