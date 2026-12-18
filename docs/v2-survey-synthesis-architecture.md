# V2 — Survey-first verified literature synthesis

Status: **proposed (2026-12-06); not yet accepted as an architecture decision**

This plan redesigns the architecture, tooling, and evaluation of Verified
Literature RAG around the researcher's actual workflow while keeping the
project's founding objective: a private, local research database whose every
factual statement is traceable to exact source text, and which leaves
scientific judgment to the human.

It is written as a fresh perspective, not a rewrite order. Section 14 lays out
an incremental path that measures each change against the current system
before anything is retired.

---

## 1. Target workflow

1. **Upload.** The researcher adds one or more papers to their library.
2. **Ask.** The researcher asks a corpus-wide question, typically
   survey-shaped: *"What are the current methods for temporal models?"*
3. **Synthesize.** The system answers from **every relevant paper in the
   library**, attributing each statement to its paper: *"Paper X uses ABC;
   Paper Y uses 123."*
4. **Verify and cite.** Every statement carries evidence that opens the
   original PDF with the exact region highlighted, and a **Cite** button turns
   that evidence into a formatted citation the researcher can paste or export.

### What this workflow implies

| Implication | Consequence for the design |
| --- | --- |
| Questions are survey-shaped, not lookups | The dominant failure is **omitting a relevant paper**, not inventing a fact. Paper-level recall becomes the headline metric. |
| Answers span many papers | Retrieval must be **paper-first** (decide which papers are relevant, then pull evidence inside them), not global top-k passages. |
| Answer time is fixed; ingestion time is elastic | Every expensive, checkable step moves to ingestion. Query time only selects, phrases, and checks. |
| "Current" methods | The system can only speak for the library. It says so and orders papers by publication year. |
| Citation export | Bibliographic metadata (title, authors, year, venue, DOI) becomes a first-class, accuracy-measured output. |

---

## 2. Principles

### Kept from the current system

- **Local-only.** Paper content, evidence, prompts, and answers never leave the
  machine. Any network request (model download, optional DOI lookup) is
  explicit and opt-in.
- **Immutability and audit.** Evidence is never edited in place. Corrections
  and review decisions append new records with history.
- **No scientific inference.** The system reports what papers state. It may
  attribute differing reports to their papers; it may not judge validity,
  infer mechanisms, resolve conflicts, rank methods as "best", recommend
  actions, or perform an implicit meta-analysis.
- **Fail visibly.** Anything the checks reject is withheld and disclosed, never
  silently repaired.
- **Access equity.** Portable, standard, and workstation hardware tiers share
  the same evidence, checks, and abstention behaviour. Smaller hardware may be
  slower to ingest; it may not be less honest.

### New

1. **Elastic ingestion, fixed answering.** Answering keeps the existing
   **60-second target and 120-second hard limit**. Ingestion may take as long
   as it needs, in the background, resumably.
2. **The PDF's own text layer is the evidence.** Parsers and layout models only
   *segment and label* the PDF's characters. An evidence quote is, by
   definition, the characters at a stored range in the original PDF, so its
   text and highlight boxes are exact by construction.
3. **Paper cards are an index, not evidence.** Each paper gets a structured,
   pre-verified card at ingestion. Cards make survey questions fast; answers
   still cite the underlying source text.
4. **The model writes; code counts.** Counts, year ordering, and set membership
   are computed deterministically. The model only phrases.
5. **Degrade per sentence, not per answer.** A failed sentence is dropped and
   disclosed; the rest of the answer survives.
6. **Always answer fast, then improve.** A deterministic per-paper draft
   appears within seconds; the generated synthesis replaces it only after it
   passes the checks.
7. **Coverage is always disclosed.** Every answer states which papers were
   considered, used, and excluded, and why.

---

## 3. What changes from the current architecture

| Area | Current (alpha.4.1 / P2.7B) | V2 |
| --- | --- | --- |
| Evidence authority | Immutable GROBID/Docling parser objects, reconciled and fidelity-checked | PDF text-layer character spans; parsers only label them |
| Parser runtime | GROBID 0.9.0 in Docker Desktop (Java) + optional Docling subprocess | Docling layout/table models in-process (Python); no Docker, no Java |
| Model use at ingestion | None (ADR-039/040) | Paper-card extraction with ID-selection and fact checking (index only) |
| Store | SQLite (authority) + LanceDB generations, synced via refresh queue | Single SQLite file: tables + FTS5 + `sqlite-vec`; activation and indexing in one transaction |
| Retrieval | Global hybrid passage retrieval + deterministic intent/keyword relevance rules | Paper-first: card/fact retrieval → per-paper relevance gate → fact selection; cross-encoder reranking |
| Answer generation | One high-reasoning call producing atomic claims with verbatim quotes; whole-answer fallback | One low-reasoning call that phrases pre-verified facts by ID; per-sentence checks |
| Checking | Deterministic quote, number, negation, and qualifier guards | Same deterministic guards **plus** a local entailment checker, calibrated by a mutation suite |
| Fallback | Extractive excerpts replace the whole answer | Deterministic per-paper draft shown first; checked synthesis replaces it |
| Citations | Paper title + page in the UI | CSL-formatted citations with page pinpoint, citation basket, BibTeX/RIS/CSL-JSON export |
| Evaluation | Small frozen suites (5 papers, 6 cases, 10 trials), pass/fail gates | Layered harness: public benchmarks, survey-derived multi-paper gold, mutation suite, confidence intervals |

### Architecture decisions affected

- **ADR-039 / ADR-040** (no model at ingestion): superseded *for indexing
  only*. Model output at ingestion never becomes evidence.
- **ADR-043 / ADR-045** (GROBID sidecar / Docker): superseded if Phase 1 shows
  the text-layer path meets fidelity gates.
- **ADR-016** (LanceDB generations): superseded by single-store indexing if
  Phase 1 meets latency gates at target library size.
- **ADR-036** (maximum reasoning on every profile): amended. Synthesis over
  pre-verified facts uses low or no hidden reasoning to fit the answer budget;
  card extraction at ingestion may use high reasoning.
- **ADR-048** (one contextual call with verbatim quotes): replaced by fact-ID
  phrasing plus per-sentence checking.

Proposed new ADRs are listed in section 16.

---

## 4. Architecture overview

```
                 INGESTION (background, resumable, elastic time)
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ I0 Register ─► I1 Text layer + layout ─► I2 Evidence units ─► I3 Metadata │
 │                                                     │                     │
 │                         I4 Card + fact extraction ◄─┘                     │
 │                                   │                                       │
 │                         I5 Fact checking ─► I6 Index + activate (1 txn)   │
 └──────────────────────────────────────────────────────────────────────────┘
                                     │  SQLite: units, facts, cards,
                                     │  FTS5, sqlite-vec, jobs, audit
                 ANSWERING (≤60 s target, 120 s hard stop)
 ┌──────────────────────────────────────────────────────────────────────────┐
 │ Q0 Interpret ─► Q1 Paper retrieval ─► Q2 Fact selection ─► Q3 Draft (fast)│
 │                                                   │                       │
 │                            Q4 Synthesis call ─► Q5 Per-sentence checks    │
 │                                                   │                       │
 │                                   Q6 Render + coverage note + Cite        │
 └──────────────────────────────────────────────────────────────────────────┘
```

One Python process hosts the web UI, API, and a durable background worker.
Ollama (or embedded llama.cpp) serves local models over loopback.

---

## 5. Ingestion pipeline

Ingestion is a durable, checkpointed job per paper (reusing the existing run,
step, and lease machinery). Each stage records policy fingerprints, timings,
and memory, and can resume after a crash or restart.

### I0 — Register

Hash the PDF, reject exact duplicates, record provisional metadata, queue the
job. Unchanged from today.

### I1 — Text layer and layout

- **Characters and coordinates** come from the PDF text layer via PyMuPDF
  (`rawdict`/character-level extraction): every glyph with its page, box, and
  font. This is the evidence authority.
- **Layout and reading order** come from Docling's layout model running
  in-process: region labels (title, section header, paragraph, caption,
  table, figure, formula, footnote, reference list, page header/footer) and
  reading order across columns.
- **Tables** use Docling's table-structure model for the grid; each cell's
  text is the text-layer characters inside that cell's box, so numbers are
  exact.
- **Formulas** are stored as page regions. Any LaTeX conversion is an optional
  convenience labelled *not evidence*.
- **Scanned or text-less pages** are detected (no or garbage text layer) and
  OCR'd. OCR-derived units carry a visible *lower-trust: OCR* label and a
  stricter checking threshold.
- **Normalization** (ligatures, soft hyphens, line-break dehyphenation) is a
  separate display/search projection. The exact character range stays
  authoritative.

### I2 — Evidence units

Every paper becomes a list of addressable **evidence units**:

| Unit kind | Content | Anchor |
| --- | --- | --- |
| `sentence` | One sentence of body prose | Character range(s) + boxes |
| `table_cell` / `table_row` | Cell text and its row/column headers | Cell boxes |
| `caption` | Table/figure caption | Boxes |
| `formula` | Formula region (+ optional labelled LaTeX) | Region box |
| `reference` | One bibliography entry | Boxes — **never answer evidence** |

Each unit is content-addressed: `(document_sha256, unit_kind, char_ranges)`.
Deterministic quality filters (kept from the A4 work in
`evidence_presentation.py`) classify bibliography entries, headings,
ellipses, publisher boilerplate, and exact duplicates as not answer-eligible.
Every answer-eligible unit has a real page and box; nothing falls back to page 1.

### I3 — Bibliographic metadata

Needed for the Cite button, so its accuracy is measured (section 12, E5).

1. Embedded PDF metadata (often wrong; low weight).
2. First-page layout: title, authors, affiliations, venue/year lines, DOI
   regex.
3. **Optional, opt-in** DOI or title lookup via Crossref. Sends only the DOI or
   title string, never paper content. Off by default; the UI explains what is
   sent.
4. User correction: any field can be edited once, and the edit wins for every
   future citation (append-only edit history).

Each field records its source and confidence. Low-confidence or missing fields
(e.g. no year) are flagged on the paper and in the Cite dialog.

### I4 — Paper card and fact extraction

The core new stage. A local model reads the paper **section by section** and
produces a **paper card** made of **atomic facts**.

- The model never types quotations. It receives units with short
  request-local IDs (`u17`) and **selects** the IDs that support each fact
  (the approach ADR-020 already proved works for small models).
- Each fact is one plain sentence about this paper, with a fact `aspect` and
  the unit IDs that support it.
- Sections are processed independently and checkpointed, so a failure retries
  only that section.
- After all sections, one consolidation call merges duplicate facts and fills
  card-level fields from the facts already extracted (it may not introduce
  new content).

**Card schema**

| Field | Content | Notes |
| --- | --- | --- |
| `task` | Problem(s) the paper addresses | Facts with aspect `task` |
| `method` | The paper's own proposed approach | Distinguished from baselines/background |
| `method_family` | Short labels, e.g. "transformer", "state-space model" | Model-assigned; shown as *label*, used for grouping |
| `datasets` | Datasets the authors use | Must be the authors' own use |
| `results` | Author-reported outcomes and metrics | Numbers must appear in cited units |
| `baselines` | Methods compared against | Kept separate from `method` |
| `limitations` | Author-stated limitations | Not inferred weaknesses |
| `contributions` | Author-stated contributions | |
| `metadata` | From I3 | |

Facts are an **index**. They are what makes survey questions fast, but the
answer's citation always points at the source units, never at the card.

### I5 — Fact checking

Every fact is checked before it is usable:

1. **Structural:** every cited unit exists, belongs to this paper, and is
   answer-eligible.
2. **Deterministic guards** (reuse `numeric_validation.py` and the ledger
   guards): numbers, comparison operators, percentages, negation, and result
   direction must match the cited units; qualifiers in the source (e.g. "on
   small datasets") must not be dropped.
3. **Entailment:** a local grounding checker scores whether the cited units
   support the fact. The threshold is set by the mutation suite (E3).
4. **Role check:** a `method` fact must be supported by units describing the
   authors' own approach (section, cue phrases such as "we propose"), not by
   related-work units.

Outcomes: `verified`, `needs_review` (shown in the Review workbench), or
`rejected` (kept for audit, never used). Formula facts are restricted to
statements supported by captions or nearby prose, because image regions cannot
be entailment-checked.

### I6 — Index and activate

In **one SQLite transaction**: insert units, facts, card, FTS5 rows, and
vectors, and flip the paper to active. There is no separate index-refresh
queue, so the UI can never claim "ready" while the index is stale.

- **Dense vectors** (BGE-M3) for facts, card fields, and abstracts — compact
  enough for exact search at library scale.
- **Units** are indexed lexically (FTS5) for the whole library and embedded
  for dense search *within selected papers* at query time (or precomputed and
  quantized if E6 shows it is needed).

### Readiness levels shown to the user

| Level | Meaning |
| --- | --- |
| `Processing` | I0–I3 in progress, with stage and ETA |
| `Searchable` | Units indexed; the paper can appear in excerpt-only answers |
| `Synthesis-ready` | Card verified; the paper participates fully |
| `Needs review` | Some facts await review; verified facts are already usable |
| `Failed` | With an actionable reason and retry |

### Ingestion budgets (targets, to be confirmed by E6)

| Tier | Per-paper target | Notes |
| --- | --- | --- |
| Workstation (~32 GiB) | ≤ 5 min | GPU layout; larger card model |
| Standard (~16 GiB) | ≤ 15 min | |
| Portable (~8 GiB) | ≤ 45 min | Batch/overnight queue supported |

The card-extraction model may be **larger and slower** than the answering
model, because ingestion time is elastic. When the card model or policy
changes, papers are re-carded in the background with versioned cards; the old
card stays active until the new one is verified.

---

## 6. Answering pipeline

### Latency budget (standard tier; all stages bounded)

| Stage | Budget | Running total |
| --- | --- | --- |
| Q0 Interpret question | ≤ 1 s | 1 s |
| Q1 Paper retrieval + relevance gate | ≤ 6 s | 7 s |
| Q2 Fact selection + reranking | ≤ 5 s | 12 s |
| Q3 Deterministic draft rendered | ≤ 1 s | **≤ 13 s first answer** |
| Q4 Synthesis call (streamed) | ≤ 35 s | 48 s |
| Q5 Per-sentence checks | ≤ 8 s | 56 s |
| Q6 Render checked synthesis | ≤ 1 s | **≤ 60 s target** |
| Hard stop | — | **120 s: show whatever passed; the draft remains** |

### Q0 — Interpret

Deterministic, no model call:

- **Aspect detection** (method / task / dataset / result / limitation /
  comparison / definition) by embedding similarity to aspect prototypes plus
  cue words ("methods", "approaches", "how do they" → method).
- **Topic terms**: the question minus aspect and stop words.
- **Scope words**: "each", "all", "compare", "current", explicit paper names
  or years.
- **"Current"** sets year ordering and triggers the library-scope disclosure.

### Q1 — Paper retrieval and relevance gate

1. Hybrid search (BM25 over FTS5 + dense over facts/cards/abstracts), fused
   with reciprocal-rank fusion, nominates candidate **papers**.
2. A cross-encoder reranker scores (question, fact) pairs for each candidate's
   facts in the requested aspect.
3. A paper is **relevant** if at least one *verified* fact in the requested
   aspect clears the calibrated threshold. A paper that only mentions the
   topic in background or related work is **excluded with a reason**.
4. **Ambiguity:** if relevant papers' `task` facts split into clearly separate
   clusters (e.g. time-series forecasting vs. video vs. temporal knowledge
   graphs), the answer is grouped by sense, and the UI offers to narrow the
   question.

### Q2 — Fact selection

For each relevant paper, choose its top facts for the requested aspect
(bounded per paper so every paper gets represented), plus any qualifier facts
linked to them. This forms the **answer bundle**. No paper is dropped to fit a
budget: if there are more relevant papers than the synthesis can phrase, the
extra papers still appear in the draft table and the coverage note.

### Q3 — Deterministic draft

Rendered immediately from the bundle, with no model call:

> **Temporal modelling methods in your library (7 papers, newest first)**
> - **Paper Y (2024)** — *method:* uses 123 … [evidence]
> - **Paper X (2022)** — *method:* uses ABC … [evidence]

This is the guaranteed answer. It is labelled *draft — listing verified
facts*, and it is fully cited and checkable.

### Q4 — Synthesis call

One local model call with **low or no hidden reasoning** (the hard thinking
happened at ingestion). Input: the question, the bundle (facts with IDs,
paper labels, years, method-family labels). Output (small strict schema):

```json
{"sentences": [
  {"text": "...", "fact_ids": ["f3", "f9"], "kind": "paper_statement"},
  {"text": "...", "fact_ids": ["f3", "f12", "f20"], "kind": "grouping",
   "group_label": "recurrent models"}
]}
```

Allowed sentence kinds:

| Kind | Rule |
| --- | --- |
| `paper_statement` | About exactly one paper; every fact cited belongs to it |
| `grouping` | Lists papers sharing a label; each member must have a supporting fact; the label is shown as *grouping by the assistant* |
| `contrast` | Places two papers' statements side by side without judging; each half cites its own paper |
| `count` | Not written by the model. Counts ("4 of 7 papers …") are generated by code from the bundle |

Forbidden: "best", "state of the art", "outperforms" unless a paper states it
(and then attributed), causal claims not in the source, conclusions about the
field, recommendations.

The output streams; checked sentences replace the draft progressively.

### Q5 — Per-sentence checks

For each sentence:

1. Cited fact IDs exist in the bundle; the kind rules above hold.
2. Deterministic guards against the cited facts' **source units**: numbers,
   operators, negation, direction, qualifiers, paper attribution.
3. Entailment checker: the source units of the cited facts support the
   sentence (short premises keep this fast).
4. Any model-written count or year is replaced by the computed value, or the
   sentence is rejected.

A sentence that fails is **dropped** and listed under *"Removed: could not be
verified"* with the reason. If nothing passes, the draft stays as the answer.

### Q6 — Render

- Each sentence shows evidence chips; clicking opens the shared PDF inspector
  with the exact units highlighted (reusing the A4 inspector).
- Each chip and each sentence has a **Cite** button (section 8).
- A **coverage note** under every answer:
  *"7 papers matched 'temporal models'. 5 describe a method and are included.
  2 mention it only in background (Paper P, Paper Q) and were left out.
  Answer reflects your library only, newest first."*
- Query provenance (bundle, prompt, model digest, outputs, check results) is
  persisted append-only, as today.

### Single-paper and factual questions

The same pipeline handles "What dataset does Paper X use?": Q1 resolves to one
paper, Q2 selects facts and, when no fact fits, falls back to unit-level
retrieval inside that paper with the same checks. Unsupported questions
abstain with the coverage note explaining what was searched.

---

## 7. Synthesis rules (the inference boundary, made operational)

| The system may | The system may not |
| --- | --- |
| State what each paper reports, attributed | Decide which paper is right |
| Group papers under a visible, labelled category | Present the category as a finding |
| Place differing reports side by side | Reconcile or explain the difference |
| Report counts computed from the library | Generalize beyond the library ("the field uses…") |
| Order by year when asked for "current" | Call anything state of the art unless a paper says so, attributed |
| Abstain or disclose partial coverage | Fill gaps from model knowledge |

These rules are enforced by the sentence-kind schema, the forbidden-phrase and
attribution guards, and the evaluation suite — not by prompting alone.

---

## 8. Evidence and citation features

### Evidence inspector

Reuse the A4 shared inspector: original PDF page, exact highlighted boxes,
multi-box and multi-page support, honest *"exact region unavailable"* states,
keyboard-accessible controls.

### Cite button

From any evidence chip or answer sentence:

- **In-text citation with pinpoint page**: *(Smith et al., 2023, p. 4)*.
- **Full reference** in the chosen style, rendered with **CSL**
  (`citeproc-py` + the standard CSL style repository): APA, IEEE, Harvard,
  Chicago, Vancouver, and others.
- Optional **quotation** of the exact evidence text, with page.
- Copy as plain text or rich text.
- Warning when metadata is low-confidence or missing, with an inline edit.

### Citation basket

- Add citations while reading answers; the basket persists across sessions.
- Export as **BibTeX**, **RIS** (Zotero, Mendeley, EndNote), or
  **CSL-JSON**; or copy a formatted bibliography.
- Each basket entry keeps a link back to its evidence and answer.

---

## 9. Review workbench

Keep the unified A4 Review workbench and extend it with the new item types:

- facts in `needs_review` (accept, edit wording, re-select supporting units,
  reject);
- metadata conflicts (e.g. first-page year ≠ Crossref year);
- layout uncertainty that affects answer-eligible units (low-confidence table
  structure, OCR pages).

Decisions are append-only, take effect immediately (single-transaction
re-activation), and become evaluation candidates (never silent policy changes).

---

## 10. Tooling

| Concern | Choice | Why | Fallback / alternative |
| --- | --- | --- | --- |
| PDF text and rendering | PyMuPDF | Character-level text, boxes, fast rendering; already a dependency | `pypdfium2` for rendering. **Note:** PyMuPDF is AGPL-3.0 (or commercial); fine for personal/academic use, must be revisited before any wider distribution |
| Layout, reading order, tables | Docling (in-process) | Python-native, MIT-licensed, layout + TableFormer; already pinned | Run in an isolated subprocess on low-memory tiers |
| OCR | Docling's OCR integration (e.g. RapidOCR/Tesseract backend) | Only for text-less pages | Mark paper as OCR-limited |
| Store | SQLite (WAL) + FTS5 + `sqlite-vec` | One file, one transaction for activation + indexing, trivial backup | Keep LanceDB behind SQLite visibility if `sqlite-vec` fails latency at target scale |
| Embeddings | BGE-M3 | Current baseline; multilingual; dense + sparse | Smaller embedder on portable tier only if E2/E6 show parity |
| Reranker | `bge-reranker-v2-m3` | Strong cross-encoder matched to BGE-M3 | `bge-reranker-base` or a MiniLM cross-encoder on CPU-only portable tier |
| Entailment checker | Small grounding fact-checker (MiniCheck family or a DeBERTa-v3 NLI model) | Fast on CPU with short premises | Chosen by E3; licences to be confirmed |
| LLM runtime | Ollama (loopback) | Existing integration; model management | Embedded `llama.cpp` to remove the extra prerequisite |
| Card-extraction models | From the `generation_candidates` registry, chosen per tier by E4 | Elastic time allows larger models | — |
| Synthesis models | Chosen per tier by E1/E6 | Must fit the answer budget | — |
| Citations | `citeproc-py` + CSL styles | Standard, many styles | Built-in APA/IEEE templates |
| Web app | FastAPI + server-rendered UI (current) | Already built | — |
| Packaging | Current Windows installer **without Docker** | Removes the main field failure | — |
| Evaluation harness | `pytest` for contracts + a standalone `verified-rag eval` runner producing versioned JSON reports | Reproducible, CI-friendly | — |

---

## 11. Hardware tiers

| Tier | Card model (ingest) | Synthesis model (answer) | Reranker / checker | Notes |
| --- | --- | --- | --- | --- |
| Workstation ~32 GiB | Largest candidate that passes E4 | Mid/large candidate within 60 s | Full-size on GPU | |
| Standard ~16 GiB | Mid candidate | Mid candidate | Full-size, CPU or GPU | |
| Portable ~8 GiB | Small candidate, possibly slower overnight | Small candidate | Smaller reranker on CPU | Ingestion budget largest |

All tiers share the same evidence units, fact checks, sentence checks,
abstention behaviour, and coverage disclosure. A tier whose synthesis model
cannot meet the gates still answers with the deterministic draft and is
labelled *draft-only*, never as certified synthesis.

---

## 12. Evaluation plan

The evaluation harness is built **first** (Phase 0) and run against the
current system to establish a baseline. Every later phase must beat or match
that baseline on the same harness.

### E1 — Survey-derived multi-paper gold (headline)

Published survey papers usually contain a taxonomy table classifying the
papers they cover by method, task, or dataset. That table is ready-made
multi-paper gold.

1. Pick 3–5 surveys in different fields (one on temporal/sequence modelling
   to match the target workflow).
2. Collect the open-access papers each survey cites in its taxonomy (aim for
   30–60 per topic), plus **distractors**: near-topic papers outside the
   taxonomy and clearly off-topic papers.
3. Convert each taxonomy into questions ("What methods are used for X?",
   "Which papers use dataset D?") with the gold set of papers and their
   labels. Hand-check the gold against the papers (the survey can be wrong).
4. Freeze by checksum; split topics into development and held-out test.

Metrics: **paper recall**, paper precision (distractors excluded), attribution
accuracy (each statement on the right paper), aspect correctness (method vs.
baseline vs. background), coverage-note accuracy.

### E2 — Single-paper QA and abstention (QASPER)

QASPER provides questions over full NLP papers with annotated evidence
paragraphs and unanswerable questions. Use it for evidence recall,
answer correctness, and abstention on unanswerable questions; report a
coverage-versus-error curve to set abstention thresholds deliberately.

### E3 — Checker validity (mutation suite + SciFact)

- **Mutation suite:** take supported sentences/facts and automatically
  corrupt them: swap or perturb numbers, flip negation, reverse comparison
  direction, drop a qualifier, attribute to the wrong paper, add an
  unsupported cause, merge two papers' claims. Measure the **escape rate**
  (corruptions that pass all checks) per mutation type, and the
  **false-rejection rate** on unmodified supported sentences.
- **SciFact** (claims with rationale sentences) as an external check of the
  entailment model.
- The entailment threshold is set on development mutations and confirmed on
  held-out mutations.

### E4 — Card and fact quality

- Fact precision: sampled human audit (is each verified fact supported and
  correctly aspected?).
- Card recall: does the `method`/`datasets` field cover what the E1 taxonomy
  says about the paper?
- Review burden: share of facts routed to review per paper.

### E5 — Metadata and citation accuracy

Compare extracted title, authors, year, venue, and DOI against Crossref on all
E1 papers (Crossref used only in this offline evaluation). Validate CSL output
for the supported styles with golden files.

### E6 — Operations

- Answer latency p50/p95 per tier and library size (10, 100, 500 papers);
  time to first draft; 120-second hard-stop compliance.
- Ingestion time and peak memory per paper and tier.
- Crash/restart/resume trials during ingestion; upgrade with preserved data.
- Off-device request count (must be zero apart from opt-in actions).

### E7 — Usefulness

A small human study: researchers rate checked synthesis vs. the deterministic
draft vs. the current system on the same questions (blinded order). During
development only, a stronger model may act as judge **on public benchmark
papers only**, so no private library content leaves the machine.

### Proposed gates

| Metric | Gate (held-out) |
| --- | --- |
| Paper recall (E1) | ≥ 0.90 |
| Paper precision / distractor exclusion (E1) | ≥ 0.90 |
| Attribution accuracy (E1) | ≥ 0.98 |
| Sentence citation support after checks (E1/E2) | ≥ 0.97 |
| Mutation escape rate, every mutation type (E3) | ≤ 1% (upper 95% bound) |
| False rejection of supported sentences (E3) | ≤ 10% |
| Unanswerable-question abstention (E2) | ≥ 0.90 |
| Metadata exact-match: title/year/first author (E5) | ≥ 0.95 |
| Time to first draft p95 (E6) | ≤ 15 s |
| Full answer p95 (E6) | ≤ 60 s; 100% ≤ 120 s |
| Off-device requests (E6) | 0 |

### Statistics and hygiene

- Report every rate with a **95% Wilson interval**. Claims like "≤ 1% escape"
  need enough trials: with zero failures, 381 trials bring the upper Wilson
  bound down to 1%. A sample too small to decide is reported as inconclusive,
  never as a pass.
- Development and test splits are disjoint by PDF hash and by topic; tuning
  only on development.
- Reviewer feedback from real use becomes future evaluation candidates, never
  training data for the test split.
- **CI tiers:** a fast subset on every commit (contracts, mutation sample,
  small E1 topic); the full harness nightly or before a release.

---

## 13. Reuse map

| Keep (adapt) | Replace | Retire after parity |
| --- | --- | --- |
| `db.py`, `runs.py`, `worker.py`, migrations framework | `retrieval.py` (LanceDB) → SQLite FTS5 + `sqlite-vec` | `grobid_docker.py`, `grobid_sidecar.py`, `grobid_parity.py` |
| `uploads.py`, `paper_removal.py`, `library_reset.py` | `ask.py` intent/keyword rules → Q0–Q6 pipeline | `parser_ab.py`, table/formula reconciliation in `docling.py` |
| `pdf_render.py`, `pdf_rendering.py`, `pdf_probe.py` | `parsing.py` (TEI) → text-layer + layout units | `extraction.py` (legacy semantic claims; ideas reused in I4) |
| `numeric_validation.py`, ledger guards | `source_summary.py` → paper cards | Health corpus v1 (superseded by E1–E6 harness) |
| `evidence_presentation.py`, A4 inspector and Review workbench in `ui.py` | `answer_review.py` → Q5 per-sentence checks | |
| `model_profiles.py`, `generation_candidates.py`, `providers.py` | | |
| `telemetry.py`, `timing.py`, `launcher.py`, Windows packaging (minus Docker) | | |

Nothing is retired until the replacement passes the same harness at parity or
better.

---

## 14. Delivery phases

### Phase 0 — Evaluation harness and baseline

- Build E1 for one topic (temporal/sequence modelling) plus distractors; E2
  QASPER subset; E3 mutation generator; E5 metadata check; E6 latency runner.
- Run against the current system; publish the baseline report.
- **Exit:** reproducible `verified-rag eval` report on the current system.
- **Progress:** the E3 checker baseline is complete and fails its gate; see
  [`evaluation-baselines/v2-checker-baseline-2026-12-17.md`](evaluation-baselines/v2-checker-baseline-2026-12-17.md).
  E1, E2, E5, and E6 are still to be built.

### Phase 1 — Text-layer evidence units and single store

- Implement I1–I2 alongside the existing parser; store units, FTS5, and
  vectors in SQLite.
- Compare unit fidelity, table cell accuracy, and retrieval against GROBID on
  the same papers.
- **Exit:** unit-level retrieval recall and table numeric fidelity ≥ current;
  query-time retrieval within budget at 500 papers; ADRs for parser and store
  decisions.

### Phase 2 — Paper cards and fact checking

- Implement I3–I6 with the Review workbench integration.
- Choose the entailment checker and threshold via E3; choose card models per
  tier via E4.
- **Exit:** E3 escape gates met; E4 fact precision ≥ 0.95 on audit; ingestion
  within tier budgets.

### Phase 3 — Survey answering

- Implement Q0–Q6: paper-first retrieval, reranker, draft, synthesis,
  per-sentence checks, coverage note, ambiguity grouping.
- **Exit:** E1 recall/precision/attribution gates and E6 latency gates on the
  held-out topic; E2 abstention gate.

### Phase 4 — Citations

- I3 metadata pipeline, Cite button, CSL styles, citation basket, exports.
- **Exit:** E5 metadata gate; golden-file CSL tests; basket round-trips into
  Zotero via RIS/BibTeX.

### Phase 5 — Packaging and alpha

- Remove Docker from the installer; first-run model download per tier.
- Clean-machine install, restart, upgrade-with-data, reset, and offline trials.
- E7 usefulness study with alpha users.
- **Exit:** all gates in section 12 on held-out data; clean-machine report;
  release notes.

Phases 1 and 2 can overlap once Phase 0 exists; Phase 4's metadata work can
start in parallel with Phase 2.

---

## 15. Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Text layer wrong for some PDFs (bad encodings, missing ToUnicode maps, scans) | Detect garbage/empty text per page; OCR with lower-trust label; measure share of affected pages in E1 |
| Reading order errors in multi-column layouts merge sentences across columns | Layout-model reading order; sentence units never span regions; E1/E2 catch retrieval impact |
| Card extraction misses a paper's method (hurts recall) | Unit-level retrieval as a second nomination channel in Q1; E4 card recall gate; review of low-fact papers |
| Entailment checker false negatives drop good sentences | Draft always shown; false-rejection gate in E3; per-sentence disclosure |
| Entailment checker false positives let bad sentences through | Deterministic guards run first; mutation-suite escape gate; periodic human audit |
| Synthesis too slow on portable CPU | Low-reasoning calls over short fact bundles; streaming; draft-only label when gates fail |
| `sqlite-vec` latency at large libraries | Vectors only for facts/cards library-wide; quantization; LanceDB fallback behind SQLite visibility |
| Model-assigned `method_family` labels are inconsistent | Labels shown as assistant groupings; normalization list per library; never used as evidence |
| Licensing (PyMuPDF AGPL, model licences) | Licence inventory before any distribution beyond personal/academic use |
| Survey-derived gold is wrong or incomplete | Hand-check gold; distractors; multiple surveys per topic where possible |

---

## 16. Proposed architecture decisions

- **ADR-049** — PDF text-layer spans are the evidence authority; parsers label
  only.
- **ADR-050** — Model-assisted paper cards at ingestion are an index, never
  evidence (amends ADR-039/040).
- **ADR-051** — Single SQLite store; activation and indexing share one
  transaction (supersedes ADR-016 if Phase 1 passes).
- **ADR-052** — Paper-first retrieval with explicit per-paper relevance and a
  mandatory coverage note.
- **ADR-053** — Draft-then-synthesis answering with per-sentence checks and
  computed counts (replaces ADR-048).
- **ADR-054** — Low-reasoning synthesis over pre-verified facts (amends
  ADR-036).
- **ADR-055** — Docker-free parsing runtime (supersedes ADR-045 if Phase 1
  passes).
- **ADR-056** — CSL-based citation export with append-only metadata
  corrections and opt-in DOI lookup.

---

## 17. Open questions

1. **Library size target:** 100, 500, or 2,000+ papers? This sets the vector
   strategy and latency tests.
2. **Ingestion budget on portable hardware:** is ≤ 45 minutes per paper (or
   overnight batches) acceptable?
3. **Crossref lookup default:** off (strictly local) or prompted once on first
   upload?
4. **Citation styles for the first release:** which 3–5 styles matter most?
5. **OCR scope:** support scanned papers in the first release, or flag and
   exclude them?
6. **Survey topics for E1:** which fields should the gold corpora cover beyond
   temporal/sequence modelling?
