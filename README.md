# Verified Literature RAG

This repository implements the personal, single-researcher system described in
`verified-rag-design-revised.md`. The current work is the Phase 1 foundation:
authoritative SQLite state, immutable configuration provenance, durable runs,
and upload validation/hash/document registration.

## Current vertical slice

An accepted upload is validated as a PDF, bounded by configured byte and page
limits, hashed with SHA-256, checked for exact and probable duplicates, copied
to an application-generated path, and registered as:

1. a pending paper;
2. an exact document version;
3. a queued ingestion run; and
4. a completed durable `I0_validate` checkpoint.

No pending paper is queryable. Later Phase 1 stages will parse, extract, verify,
stage index artifacts, and activate the paper in a short SQLite transaction.

## Development

```powershell
python -m pip install -e ".[dev]"
docker compose up -d grobid
verified-rag init-db
verified-rag serve
verified-rag worker-once
pytest
```

Configuration uses `VRAG_` environment variables; see `.env.example`. Runtime
state defaults to `./data` and is ignored by Git.

The evolving design-to-implementation map is in
`docs/implementation-checklist.md`. Compatibility-sensitive decisions are in
`docs/architecture-decisions.md`.

`worker-once` claims one supported durable step. At present that is I1: it sends
the registered PDF to the configured GROBID endpoint, requests paragraph,
sentence, heading, table, reference, note, and title coordinates, validates the
returned page map, stores immutable staged parse artifacts, and requeues the run
at `I2_extract`.

The Compose service pins the official `grobid/grobid:0.9.0-full` image. The
full image is selected for extraction accuracy; Docker-host GPU support should
be evaluated separately on the deployment OS rather than assumed.
