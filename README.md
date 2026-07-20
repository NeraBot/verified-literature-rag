# Verified Literature RAG

This repository implements the personal, single-researcher system described in
`verified-rag-design-revised.md`. Phase 1 provides an end-to-end trustworthy
single-paper path: authoritative SQLite state, durable ingestion, immutable
parse and claim provenance, source verification, atomic activation, verified
lookup, and local trust-facing UI views.

## Current vertical slice

An accepted upload is validated, hashed, duplicate-checked, and registered as
a durable ingestion run. The single worker then executes:

1. `I1_parse`: GROBID structure, exact page coordinates, chunks, tables,
   structured table cells, and references;
2. `I2_extract`: schema-constrained claims, study attributes, proposed verbatim
   evidence, and a separately labelled unverified navigation summary;
3. `I3_verify`: deterministic quote/source-anchor checks plus contextual model
   verification of faithfulness, qualifications, and hedges; and
4. `I6_activate`: checksum a rebuildable run index and atomically expose only
   the verified extraction in SQLite.

Pending and staged papers are never queryable. Failed fields block activation
until a changed extraction is retried or the field is explicitly excluded with
an audit record. Fast lookup returns only current verified or qualified claims
with inspectable evidence.

The first query loop is intentionally narrow: select one active paper, retrieve
matching verified claims lexically, generate a schema-constrained answer over
that ledger, and persist every answer statement's exact claim/span citations.
Questions with no matching verified claim abstain before the answer model is
called. Embeddings, multi-paper synthesis, and the answer reviewer remain later
increments; trial answers are explicitly marked `unreviewed_trial`.

## Development

```powershell
python -m pip install -e ".[dev]"
docker compose up -d grobid
verified-rag init-db
verified-rag serve
verified-rag worker
verified-rag phase1-goldens
pytest
```

Configuration uses `VRAG_` environment variables; see `.env.example`. Runtime
state defaults to `./data` and is ignored by Git.

Open `http://127.0.0.1:8000/ask` for plain-language, one-paper grounded answers,
including suggested questions and useful coverage guidance when no verified claim
matches. Open `/review` to resolve excluded claims, reject garbage extractions,
inspect the decision archive, or revoke a decision back into the queue. Accepted
claim revisions still require checking the exact evidence and original PDF. `/upload`
provides upload/activity, while `/library` contains active papers, verified claims,
and the evidence inspector. `worker-once` remains
available for development and processes one supported durable checkpoint.

The extraction, verification, and answer adapters use an OpenAI-compatible local
`/chat/completions` endpoint with strict JSON schemas. Configure the endpoint
and model names before processing reaches I2 or asking a matched question.
`VRAG_ANSWER_MODEL` may be set independently; otherwise the extraction model is
used. Compatibility-sensitive decisions
are recorded in `docs/architecture-decisions.md`.

The Compose service pins the official `grobid/grobid:0.9.0-full` image. The
full image is selected for extraction accuracy; Docker-host GPU support should
be evaluated separately on the deployment OS rather than assumed.
