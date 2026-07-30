Verified Literature RAG - Windows x64 alpha
============================================

This is an unsigned, local-first alpha build.

Start
-----
1. Extract the entire ZIP. Do not move the EXE out of its folder.
2. Start local Ollama and GROBID.
3. Double-click VerifiedLiteratureRAG.exe.
4. The app opens at http://127.0.0.1:8000 and stores its database under:
   %LOCALAPPDATA%\VerifiedLiteratureRAG\data
5. Use Local Models in the app to install or select an 8, 16, or 32 GiB
   profile. Model downloads are separate from the application ZIP.

Local-only boundary
-------------------
Paper ingestion, storage, retrieval, prompting, and review stay on this
device. The launcher forces local-only inference and refuses non-loopback
application hosting. No telemetry or document upload service is included.

Not bundled
-----------
- Ollama
- GROBID
- model weights
- Docker or another GROBID runtime
- user papers and databases

Alpha limitations
-----------------
- Windows may warn because the executable is not yet code-signed.
- This portable build does not install or update dependencies automatically.
- Keep backups of important libraries before upgrading between alpha builds.
- Human relevance and usability evaluation are part of the alpha program.

Command-line diagnostics
------------------------
VerifiedLiteratureRAG.exe --preflight
VerifiedLiteratureRAG.exe --help
