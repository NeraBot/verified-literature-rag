# Alpha package and local model installation

Status: **Docker-managed parser integrated; unsigned installer validated on a
Docker-ready Windows machine**

Verified Literature RAG ships as one application package. Model weights are
separate local assets so users do not need three application downloads.

## Installation choices

- **Recommended model only:** install the profile matched to measured local
  hardware.
- **Complete local model pack:** install the 8, 16, and 32 GiB profile
  artifacts together.
- **Install another model later:** keep the existing library, evidence,
  reviews, and index metadata while adding and selecting another compatible
  profile.

The first launch routes an unconfigured installation to `/models`. After an
installed compatible profile is selected, `/` routes to `/ask`; model
management remains available from the application navigation.

## Local-first boundary

- Model inventory and downloads are user-initiated setup operations.
- Ingestion, retrieval, summarization, citations, review, and application data
  remain on the device.
- Local alpha readiness rejects non-loopback inference endpoints, cloud model
  aliases, missing exact artifacts, and uncertified profile digests.
- Normal parser-grounded ingestion uses no language model. Hardware profiles
  therefore share the same accepted evidence and review state.

## Validated workflow

On 2026-07-30, a wheel built from the current source was installed into a clean
isolated virtual environment with an isolated data/config root. The installed
package—not the source checkout—passed:

1. schema migration through version 21;
2. SQLite integrity;
3. first launch and model setup routing;
4. detection of all three installed exact model artifacts;
5. initial profile selection and later profile switching;
6. I1, model-free I2, deterministic I3, and I6 activation;
7. a citation-bound local prompt;
8. restart with identical answer and citations; and
9. duplicate-evidence and transient-state checks.

## Windows launcher candidate

The release-candidate workflow also builds
`VerifiedLiteratureRAG-win-x64.zip`. After extraction, launching
`VerifiedLiteratureRAG.exe`:

1. selects a persistent per-user data directory;
2. enforces the local-only provider boundary;
3. applies migrations;
4. checks RAM, free storage, Docker Desktop, Ollama, and GROBID;
5. routes missing dependencies to a first-run Setup page;
6. can start already-installed Docker Desktop and native Ollama services;
7. can download and supervise the digest-pinned official GROBID 0.9.0 full
   container while retaining support for an existing compatible loopback
   service;
8. starts the durable worker and web application; and
9. opens the local application in the default browser.

The same launcher is now also wrapped in an unsigned current-user installer.
It creates Start Menu shortcuts and an uninstaller without requiring
administrator rights. It does not bundle model weights, Ollama, Docker
Desktop, the GROBID image, or user data. When Docker Desktop is missing, the
interactive installer offers to open Docker's official installation page.
The user accepts Docker's license and completes that installer explicitly.
Code signing is deliberately deferred until the application is complete.

Upgrades, reinstalls, and uninstall preserve the per-user library by default.
This prevents an application update from silently deleting research. To start
with an empty library, open **Library → Reset library**, type
`RESET LIBRARY`, close the application completely, and reopen it. The restart
removes papers, PDFs, parses, evidence, reviews, query history, staged work,
and indexes before the database opens. Downloaded models, local logs, and
explicit exports remain.

The locally built candidate also passed executable-level checks for migration,
dependency preflight, constrained PDF inspection, PDF page rendering, HTTP
startup, upload of the real 15-page Adam paper, durable `I1_parse` queue
creation, run lookup, and cancellation.

Setup manages
`grobid/grobid:0.9.0-full@sha256:52774a8375b30a9bd541936964b48600c65afdb2e9120ae4764322478ab0ca0d`.
It pulls only that reference, verifies the locally resolved image identity,
creates a persistent container with an 8 GiB memory limit, two-CPU limit,
reduced capabilities, no paper mounts, and loopback-only port 8070, and checks
the GROBID version and revision before parsing. A container-name collision
with another image fails closed.

This choice replaces the blocked native Windows payload for the time-bounded
alpha. Docker Desktop is therefore a required ingestion prerequisite, not an
optional deployment mode. The application remains local-first: Docker pulls
the image during setup, but papers and application data never leave the
device.

## Unsigned installer

Build after creating the launcher:

```powershell
./packaging/windows/build_installer.ps1 `
  -LauncherDirectory dist/VerifiedLiteratureRAG `
  -OutputDirectory dist/installer `
  -Version 0.1.0-alpha.4.1
```

The build requires Inno Setup 6.7.1 and verifies that the result is not
Authenticode-signed. Validate the exact artifact with:

```powershell
./packaging/windows/validate_installer.ps1 `
  -Installer dist/installer/VerifiedLiteratureRAG-0.1.0-alpha.4.1-win-x64-unsigned.exe
```

Local validation installed under a unique current-user temporary directory,
applied schema 22, exercised upload/cancel/restart/resume, and removed the
application through its uninstaller. Release hashes are generated anew for
every exact candidate.

The exact Alpha 4.1 installer validated on 2026-07-31 is
`VerifiedLiteratureRAG-0.1.0-alpha.4.1-win-x64-unsigned.exe`
(1,758,009,076 bytes; SHA-256
`902c16d8a99ea22b5fc0f52efee8c744bfd08b0605d2247d69a96b5357c15645`).
Its frozen launcher SHA-256 is
`7572ff2b5ac74118e3a0ba8f54298d5400dc3e237900e916be58a499d2fdaf52`.
The current-user install applied schema 22, started and full-text verified the
managed parser, completed a real BERT I1 parse, preserved cancellation across
restart, resumed the run, remained local-only, and uninstalled successfully.
The pinned GROBID image was already installed, so this exact-artifact run is a
warm-image first-parse check, not a cold-image download certification.

The exact alpha.3 installer validated on 2026-07-30 is
`VerifiedLiteratureRAG-0.1.0-alpha.3-win-x64-unsigned.exe` (1,758,006,894
bytes; SHA-256
`c19367d6867946af5d6fed1b47af80634926d47a9571976ceb669bd1386bfd6a`).
Its frozen launcher SHA-256 is
`b3f2d0b864b3b8626023fd062fd832f7897b1f474b19803b3ed4220caaadd77a`.
The clean installer run passed current-user installation, schema 21, local-only
state, Docker Desktop 29.6.2 discovery, the exact pinned GROBID image check,
PDF upload and durable queue creation, cancellation, restart, resume, and
uninstall. The clean validator creates its PDF fixture using Windows APIs and
does not depend on a machine-wide Python installation.

The frozen application also ran an embedded selective-Docling page canary in
37.62 seconds. A seven-question two-paper matrix used a current hybrid corpus
index and all three deterministic evidence views. Five supported
method/results/limitations/formula/experiment questions completed in
32.65-37.52 seconds with exact cited fallback excerpts after the bounded local
model failed to return valid adjudication JSON; two unsupported or negatively
scoped questions abstained in 0.69-0.76 seconds. This is development
certification evidence, not completed end-user relevance validation.
