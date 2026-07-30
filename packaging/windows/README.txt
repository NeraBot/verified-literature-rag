Verified Literature RAG - Windows x64 alpha
============================================

This is an unsigned, local-first alpha build. It may be delivered as either
the portable folder or a current-user installer.

Start
-----
1. Extract the entire ZIP. Do not move the EXE out of its folder.
2. Double-click VerifiedLiteratureRAG.exe.
3. Docker Desktop is required for PDF ingestion. The installer offers the
   official Docker installation page when Docker Desktop is missing. Complete
   Docker's own installation and license flow, then return to the app.
4. The first-run Setup page checks RAM, disk space, Docker, Ollama, and GROBID.
5. Install Ollama from the official Windows installer if needed. An installed
   but stopped Ollama service can be started from Setup.
6. In Setup, download and start the digest-pinned GROBID 0.9.0 full container.
   The app reuses it on later launches and verifies its version before parsing.
7. The app opens at http://127.0.0.1:8000 and stores its database under:
   %LOCALAPPDATA%\VerifiedLiteratureRAG\data
8. Use Local Models in the app to install or select an 8, 16, or 32 GiB
   profile. Model downloads are separate from the application ZIP.

Local-only boundary
-------------------
Paper ingestion, storage, retrieval, prompting, and review stay on this
device. The launcher forces local-only inference and refuses non-loopback
application hosting. No telemetry or document upload service is included.

Not bundled
-----------
- Ollama
- Docker Desktop
- the GROBID Docker image
- model weights
- user papers and databases

The package manifest records the exact GROBID image digest. Docker downloads
the image separately after explicit user action, keeping the installer small.

Alpha limitations
-----------------
- Windows may warn because the executable is not yet code-signed.
- Docker Desktop requires WSL2 or Hyper-V, hardware virtualization, and its
  own user-accepted license. Larger organizations and government users should
  review Docker Desktop licensing.
- This alpha does not silently install Docker Desktop, Ollama, or models.
- The full GROBID image and Docling can use substantial memory. 16 GiB system
  RAM is strongly recommended for the current alpha.
- Missing, wrong-version, or wrong-digest parser containers fail closed.
- Keep backups of important libraries before upgrading between alpha builds.
- Human relevance and usability evaluation are part of the alpha program.

Command-line diagnostics
------------------------
VerifiedLiteratureRAG.exe --preflight
VerifiedLiteratureRAG.exe --help
