from __future__ import annotations

from uuid import uuid4

PREFIXES = {
    "paper": "p",
    "document_version": "dv",
    "run": "r",
    "extraction": "e",
    "claim": "cl",
    "span": "sp",
    "attribute": "a",
    "contradiction": "x",
    "correction": "c",
    "query": "qr",
    "question": "q",
    "event": "ev",
    "link": "ln",
    "artifact": "ar",
    "evaluation": "er",
    "parse": "dp",
    "table": "tb",
    "note": "nt",
    "reference": "rf",
    "chunk": "ch",
    "verification": "vf",
    "exclusion": "ex",
    "index_generation": "ig",
    "corpus_index_generation": "cig",
    "pattern": "pe",
    "parser_component": "pc",
    "source_region": "sr",
    "region_extraction": "rx",
    "reconciliation": "rc",
    "equivalence": "eq",
    "telemetry": "tm",
    "retrieval_record": "rr",
    "retrieval_refresh": "rrf",
    "citation_candidate": "cc",
    "answer_feedback": "af",
    "answer_review": "arv",
    "answer_revision": "avr",
    "fixture_candidate": "fc",
    "parser_review": "prv",
    "checkpoint": "ck",
    "evidence_object": "eo",
    "evidence_object_event": "eoe",
}


def new_id(kind: str) -> str:
    """Return an opaque, stable identifier with the design's type prefix."""
    try:
        prefix = PREFIXES[kind]
    except KeyError as exc:
        raise ValueError(f"Unknown ID kind: {kind}") from exc
    return f"{prefix}-{uuid4()}"
