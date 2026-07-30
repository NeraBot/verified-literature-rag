# Verified Literature RAG v0.1.0-alpha.2

Status: **Docker-managed parser candidate; signing deferred**

## What changed

- Added Docker Desktop as the explicit Windows alpha ingestion prerequisite.
- Added managed startup of the immutable official GROBID 0.9.0 full image,
  loopback enforcement, version/revision verification, health checks, an
  8 GiB memory ceiling, two-CPU limit, reduced capabilities, and no paper
  mounts.
- Added fail-closed image identity and container-name collision checks.
- Preserved externally managed compatible loopback GROBID services.
- Added Setup/API controls for starting Docker Desktop and downloading or
  starting the pinned GROBID container.
- Extended clean Windows validation and release manifests to disclose the
  Docker prerequisite, exact GROBID image, runtime ownership, and readiness.
- Added a current-user Windows installer, deterministic build script, CI
  artifact generation, isolated install/first-launch/restart/uninstall
  validation, and explicit unsigned metadata.
- Added a fixed five-paper packaging-parity harness that preserves the frozen
  gold and source hashes and records parser startup or extraction failures
  without producing a passing certification.

## Important boundary

The application installer does not embed Docker Desktop or the GROBID image.
When Docker Desktop is missing, the interactive installer offers the official
Docker installation page. The user explicitly accepts Docker's terms and
installs it. Setup then pulls only the digest-pinned GROBID image and refuses a
different image under the managed container name. This is a local-first
dependency download, not off-device document processing.

Ollama and model weights remain separate, user-approved local downloads.
Papers, indexes, prompts, evidence, reviews, and answers remain on the device.

## Validation

- Full Python regression suite.
- Pinned-image, container collision, loopback, resource, and version guards.
- Managed Docker Desktop and GROBID startup tests.
- External loopback service compatibility tests.
- Windows PowerShell staging test.
- Frozen Windows executable build.
- Unsigned Inno Setup 6.7.3 current-user installer build.
- Isolated install, schema, upload, cancellation, restart, resume, uninstall,
  and Authenticode `NotSigned` validation.

## Still pending

- Clean-machine Docker Desktop and first-image-pull validation.
- One-model, all-model and later-model clean-machine exercises.
- CPU-only and supported NVIDIA clean-machine exercises.
- Code-signing identity and signing after the application is complete.
- Human alpha relevance and usability feedback.
