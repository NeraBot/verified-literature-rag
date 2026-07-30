# Release engineering roadmap

Status: **local alpha certified; release candidate engineering prepared**

This milestone turns the certified local-first application into a reproducible,
installable, and supportable alpha release. It does not weaken the evidence
boundary, upload-to-query tests, local-only requirement, or deferred production
validation.

## Current release baseline

- package version: `0.1.0`;
- Python requirement: 3.12 or newer;
- exact v2 alpha certification:
  `er-28321de4-98ef-4e28-958f-859f0cd81e6b`;
- live `alpha-readiness-v4`: `ready`;
- all ten fresh isolated upload-to-query trials passed;
- exact 8/16/32 GiB local model artifacts installed and certified;
- one wheel already passed an isolated installation, migration, first-launch,
  ingestion, query, restart, and recovery canary; and
- normal ingestion is model-free and runtime inference remains loopback-only.

End-user human relevance and usability validation are alpha outcomes.
Checksum-disjoint parser validation remains a production-promotion dependency.

## Release-candidate pipeline

`.github/workflows/release-candidate.yml` builds a wheel and source
distribution on manual dispatch or a `v*` tag, writes SHA-256 checksums, uploads
the complete artifact set, and clean-installs the wheel on Linux and Windows.
It intentionally does not publish to PyPI or create a GitHub Release.

Before tagging a candidate:

1. merge the scoped alpha implementation through normal review;
2. confirm CI passes on Python 3.12 and 3.13;
3. run the release-candidate workflow from the exact commit;
4. download and retain the wheel, source distribution, and checksum file;
5. verify the package version and changelog/release notes;
6. repeat the isolated local alpha workflow from the built wheel; and
7. record the commit, artifact hashes, certification ID, and test machine.

## Required before inviting alpha users

- [ ] Decide the supported operating-system matrix for the first cohort.
- [ ] Choose the alpha delivery form:
  Python wheel plus bootstrap instructions, or a signed Windows bootstrapper.
- [ ] Define how the bootstrapper detects or installs Ollama, GROBID, and the
  selected local model without sending corpus data off-device.
- [ ] Add first-run disk-space, RAM, provider, and loopback health checks.
- [ ] Add backup/export guidance before migrations and an uninstall policy
  that preserves user libraries by default.
- [ ] Add release notes, known limitations, privacy statement, and issue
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
