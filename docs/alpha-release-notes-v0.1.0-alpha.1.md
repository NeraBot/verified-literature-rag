# Verified Literature RAG v0.1.0-alpha.1

Status: **internal Windows x64 release candidate**

This release is a local-first, evidence-grounded research database for a
bounded alpha cohort. It supports PDF upload, parser-grounded evidence,
review, hybrid dense/lexical retrieval, locally generated summaries, citations,
and persistent model/profile selection.

## Install and first launch

1. Extract the complete `VerifiedLiteratureRAG-win-x64.zip`.
2. Run `VerifiedLiteratureRAG.exe` from inside that folder.
3. Complete the first-run Setup checks for RAM, disk, Ollama, and GROBID.
4. Install or select one compatible 8, 16, or 32 GiB local model profile.

The application listens on `127.0.0.1` only. Its default library is
`%LOCALAPPDATA%\VerifiedLiteratureRAG\data`.

## Privacy

- Papers, prompts, extracted evidence, reviews, indexes, and answers stay on
  the device.
- The application has no document telemetry, cloud inference, crash upload, or
  remote paper-processing service.
- User-initiated Ollama model installation downloads public model artifacts;
  it does not transmit corpus content.
- Issue reports must not include papers, prompts, database files, logs, or
  screenshots containing private research unless the user deliberately
  redacts and chooses to share them.

## Backup and uninstall

Before upgrading, copy the entire data directory while the application is
closed. Removing the portable application folder does not remove the library,
models, or local dependencies. To remove the library, the user must separately
delete the data directory after confirming that a backup is no longer needed.

## Known limitations

- The executable is not code-signed, so Windows may show a warning.
- Ollama and GROBID are separate local dependencies.
- Ollama has a supported native Windows installer. GROBID 0.9.0 does not have
  an equivalent one-click native installer; automatic GROBID installation is
  blocked until an exact Windows sidecar passes parser-fidelity parity.
- Model downloads can be large. The app reports compatible profiles and free
  storage before the user begins.
- Human answer relevance and usability are alpha evaluation outcomes.
- New checksum-disjoint parser gold remains required before production
  promotion.

## Validation

The candidate workflow builds on a fresh Windows runner and must pass:

- frozen executable startup and schema migration;
- dependency-bootstrap reporting;
- PDF upload and durable `I1_parse` run creation;
- cancellation, restart, resume, and recovery;
- local-only state;
- full Python tests, Ruff, and artifact checksum generation.

Report defects through the repository issue tracker using software version,
Windows version, hardware profile, and reproducible steps without attaching
private corpus content.
