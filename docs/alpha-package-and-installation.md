# Alpha package and local model installation

Status: **package validated; Windows launcher candidate added**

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
4. checks Ollama and GROBID;
5. starts the durable worker and web application; and
6. opens the local application in the default browser.

This is an unsigned portable alpha launcher, not a signed installer. It does
not bundle model weights, Ollama, GROBID, Docker, or user data. The signed
installer, dependency bootstrap, upgrade UX, and broad clean-machine coverage
remain later release engineering work.

The locally built candidate also passed executable-level checks for migration,
dependency preflight, constrained PDF inspection, PDF page rendering, HTTP
startup, upload of the real 15-page Adam paper, durable `I1_parse` queue
creation, run lookup, and cancellation.
