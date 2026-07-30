Verified Literature RAG - Windows x64 alpha
============================================

This is an unsigned, local-first alpha build. It may be delivered as either
the portable folder or a current-user installer.

Start
-----
1. Extract the entire ZIP. Do not move the EXE out of its folder.
2. Double-click VerifiedLiteratureRAG.exe.
3. The first-run Setup page checks RAM, disk space, Ollama, and GROBID.
4. Install Ollama from the official Windows installer if needed. An installed
   but stopped Ollama service can be started from Setup.
5. Connect the certified local GROBID 0.9.0 service. If this package includes
   a fidelity-certified private sidecar, the app verifies and manages it
   automatically. Otherwise Setup retains support for an existing compatible
   loopback service and does not substitute an unvalidated parser build.
6. The app opens at http://127.0.0.1:8000 and stores its database under:
   %LOCALAPPDATA%\VerifiedLiteratureRAG\data
7. Use Local Models in the app to install or select an 8, 16, or 32 GiB
   profile. Model downloads are separate from the application ZIP.

Local-only boundary
-------------------
Paper ingestion, storage, retrieval, prompting, and review stay on this
device. The launcher forces local-only inference and refuses non-loopback
application hosting. No telemetry or document upload service is included.

Not bundled
-----------
- Ollama
- model weights
- user papers and databases

The current package manifest discloses whether a certified GROBID sidecar is
present. A package without one reports GROBID as a separate local dependency.

Alpha limitations
-----------------
- Windows may warn because the executable is not yet code-signed.
- This alpha does not install or update Ollama, models, or GROBID
  automatically.
- A bundled GROBID sidecar is accepted only after exact-artifact parser
  fidelity validation. Missing or modified sidecars fail closed.
- The official 0.9.0 native Windows proof failed its packaging gate before
  paper 1, so the current installer has no managed GROBID payload.
- Keep backups of important libraries before upgrading between alpha builds.
- Human relevance and usability evaluation are part of the alpha program.

Command-line diagnostics
------------------------
VerifiedLiteratureRAG.exe --preflight
VerifiedLiteratureRAG.exe --help
