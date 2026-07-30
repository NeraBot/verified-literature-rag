# Verified Literature RAG v0.1.0-alpha.2

Status: **managed parser lifecycle candidate; installer and signing pending**

## What changed

- Added a supervised native GROBID sidecar architecture without Docker or an
  in-process Python-to-Java bridge.
- Added strict sidecar discovery, loopback enforcement, GROBID 0.9.0 version
  verification, health checks, bounded JVM memory, rotating local logs, and
  ownership-aware shutdown.
- Added a fail-closed sidecar manifest covering the Windows platform,
  full-accuracy parser contract, source revision, fidelity-certification ID,
  private Java and GROBID paths, and critical SHA-256 values.
- Preserved externally managed compatible loopback GROBID services.
- Added Setup/API controls for starting an installed certified sidecar.
- Added deterministic PowerShell staging and optional portable-package hooks.
- Extended clean Windows validation and release manifests to disclose managed
  sidecar support, presence, runtime ownership, and certification identity.

## Important boundary

This source candidate implements the complete lifecycle and packaging contract,
but it does not yet include a native GROBID payload. A sidecar will be bundled
only after an exact Windows GROBID 0.9.0 full-accuracy distribution reproduces
the locked parser evaluation and receives a recorded fidelity certification.
The application does not install or select a degraded substitute.

Ollama and model weights remain separate, user-approved local downloads.
Papers, indexes, prompts, evidence, reviews, and answers remain on the device.

## Validation

- Full Python regression suite.
- Manifest tamper, certification, path-containment and version guards.
- Managed startup, timeout cleanup and ownership-aware shutdown tests.
- External loopback service compatibility tests.
- Windows PowerShell staging test.
- Frozen Windows executable build.
- Isolated schema, upload, cancellation, restart and resume validation.

## Still pending

- Reproducible native GROBID full-accuracy payload assembly.
- Parser-fidelity certification of that exact payload.
- One-model, all-model and later-model clean-machine exercises.
- CPU-only and supported NVIDIA clean-machine exercises.
- Signed Windows installer and code-signing identity.
- Human alpha relevance and usability feedback.
