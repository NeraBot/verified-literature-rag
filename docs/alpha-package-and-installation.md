# Alpha package and local model installation

Status: **portable package and unsigned current-user installer validated;
managed Windows parser payload blocked**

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
4. checks RAM, free storage, Ollama, and GROBID;
5. routes missing dependencies to a first-run Setup page;
6. can start an already-installed native Ollama service;
7. can supervise a fidelity-certified private GROBID sidecar while retaining
   support for an existing compatible loopback service;
8. starts the durable worker and web application; and
9. opens the local application in the default browser.

The same launcher is now also wrapped in an unsigned current-user installer.
It creates Start Menu shortcuts and an uninstaller without requiring
administrator rights. It does not bundle model weights, Ollama, GROBID, or
user data. Code signing is deliberately deferred until the application is
complete; automatic dependency installation, upgrade UX, and broad
clean-machine coverage remain later release engineering work.

The locally built candidate also passed executable-level checks for migration,
dependency preflight, constrained PDF inspection, PDF page rendering, HTTP
startup, upload of the real 15-page Adam paper, durable `I1_parse` queue
creation, run lookup, and cancellation.

The managed-sidecar runtime contract is implemented, but the distributable
GROBID payload remains an explicit promotion gate. GROBID 0.9.0 requires Java
21 and a built native service distribution, and its highest-accuracy
configuration has additional platform-specific dependencies. The launcher
will only package a staged sidecar whose manifest pins the full accuracy
contract, critical SHA-256 values, version/revision, Windows platform and a
parser-fidelity certification ID. Until one exact native Windows artifact
reproduces the certified parser outputs, Setup detects an existing local
service but does not install or substitute a parser automatically.

The 2026-07-30 official native Windows attempt failed before paper 1 because
the upstream 0.9.0 Windows `pdfalto` binary does not accept arguments required
by the 0.9.0 service. The installer therefore contains no GROBID sidecar and
must not be described as a self-contained ingestion release.

## Unsigned installer

Build after creating the launcher:

```powershell
./packaging/windows/build_installer.ps1 `
  -LauncherDirectory dist/VerifiedLiteratureRAG `
  -OutputDirectory dist/installer `
  -Version 0.1.0-alpha.2
```

The build requires Inno Setup 6.7.3 and verifies that the result is not
Authenticode-signed. Validate the exact artifact with:

```powershell
./packaging/windows/validate_installer.ps1 `
  -Installer dist/installer/VerifiedLiteratureRAG-0.1.0-alpha.2-win-x64-unsigned.exe
```

Local validation installed under a unique current-user temporary directory,
applied schema 21, exercised upload/cancel/restart/resume, and removed the
application through its uninstaller. Release hashes are generated anew for
every exact candidate.
