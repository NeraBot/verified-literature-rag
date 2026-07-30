# P2.6 access-equitable local inference

Status: **implementation complete through the profile, management, adaptive
execution, and certification contracts; clean model acquisition and matrix
remain pending**

P2.6 makes local hardware capacity affect processing time and review burden,
not the application's evidence standard or available research features. A
portable machine and a strong workstation must use the same source-resolution,
qualification, citation, review, provenance, and abstention contracts. Larger
hardware may complete work in fewer calls and route fewer ambiguous cases to
review, but a smaller profile may not bypass a gate or guess in order to
appear equally capable.

This milestone is local-only. Model downloads are allowed as an explicit
installation action; documents, evidence, prompts, outputs, and telemetry may
not leave the device during operation.

## Existing foundation to retain

P2.6 extends the current implementation rather than creating a second
pipeline:

- parser execution already has locked portable CPU and accelerated hybrid
  profiles under an 8 GiB isolated ceiling;
- generation roles already resolve through one OpenAI-compatible provider
  boundary and default to local loopback endpoints;
- extraction already plans bounded evidence units, batches evidence, persists
  immutable unit checkpoints, resumes completed units, reuses
  fingerprint-matched cache entries, and merges payloads deterministically;
- verification and coverage already expose bounded batch settings;
- P2.1 through P2.4 already enforce active-run provenance, verified-evidence
  ledgers, schema-constrained answers, citations, abstention, and independent
  review;
- P2.5 already records component quality, model calls, tokens, wall time, and
  peak memory; and
- alpha readiness already checks database integrity, the active corpus/index
  boundary, configured generation roles, and provider reachability.

These contracts remain authoritative. Access-equity work must not reopen
parser selection or weaken Phase 2 safety rules.

## Hardware and model profile contract

The user-facing profiles describe supported hardware, not reasoning effort.
Native thinking or the maximum supported reasoning effort is always enabled.
The initial model names are candidates until clean local measurements certify
their actual peak memory and quality.

| Profile | Intended boundary | Initial candidate | Required behavior |
|---|---|---|---|
| `portable-8g-system-v1` | A machine with about 8 GiB total system memory | A 3-4 GB-class local model | CPU-capable, small context, sequential multi-pass work |
| `standard-16g-system-v1` | A machine with about 16 GiB total system memory | A 14 GB-class high-reasoning model, subject to measured headroom | Local high reasoning with moderate batching |
| `workstation-32g-system-v1` | A machine with about 32 GiB total system memory | A 20-24 GB-class thinking model | Largest certified local model and wider batches |

An 8 GiB model-process allowance is not the same as an 8 GiB computer. Profile
selection must use measured available RAM, VRAM, disk, model residency,
context-cache cost, and operating-system headroom. Download size alone is not
a compatibility claim.

Every certified profile records:

- stable profile ID and profile schema version;
- exact model name, artifact digest, revision, quantization, and license;
- runtime and provider version;
- total and available memory requirements;
- context and output-token ceilings;
- extraction, verification, coverage, and answer batch strategies;
- native thinking or maximum reasoning configuration;
- supported CPU/GPU execution paths;
- evaluation report and certification state; and
- installation, update, and retirement status.

The application uses a stable logical role alias. Selecting another installed
profile changes the local resolution behind the alias; it does not change
schemas, prompts, evidence rules, or API contracts.

## Required adaptations

| Current implementation | P2.6 adaptation |
|---|---|
| Each generation role is configured with an independent model string. | Add a versioned local model-profile registry and a selected default profile. Allow an explicit role override only when it names another installed, certified local profile. |
| Local and explicitly enabled remote providers share the provider abstraction. | Add a strict local-alpha policy that rejects non-loopback generation and embedding endpoints, cloud model aliases, and hidden remote fallback. Keep cloud-disabled state visible in readiness. |
| Alpha readiness verifies model configuration and `/models` reachability. | Verify installed artifact digests, profile compatibility, available RAM/VRAM/disk, reasoning state, context and concurrency limits, loopback-only endpoints, and local-only runtime configuration. |
| Extraction uses one all-claim prompt over configurable evidence batches. | Preserve the existing evidence units and checkpoints, but add a capacity planner. Portable execution uses smaller units, sequential claim-type passes, deterministic merge, and more explicit verification; larger profiles may use wider batches and fewer passes. |
| Verification and coverage have global batch sizes. | Move batch size, concurrency, context packing, and retry policy into the selected profile. Portable execution remains sequential and may perform additional focused checks instead of receiving fewer safety checks. |
| Coverage and synthesis operate within fixed evidence budgets. | Preserve paper coverage and ledger semantics. When context is constrained, process supported papers in deterministic sub-batches and merge schema-valid intermediate results rather than silently dropping a relevant paper. |
| Provider timeout is the main generative resource control. | Add generation memory and residency controls, one-model-at-a-time loading, bounded queueing, safe unload around parser GPU work, cancellation, and measured peak process/system/GPU memory. |
| Configuration fingerprints include runtime model names. | Extend immutable provenance with profile ID, artifact digest, quantization, context limit, reasoning state, adaptive strategy, runtime version, and actual resolved hardware. |
| Model installation is an external operator task. | Add a local model manager supporting recommended-one, custom selection, install-all, later download, verified resume, safe removal, disk forecasting, and explicit default selection. |
| The application has readiness APIs but no user-facing hardware explanation. | Report why a profile is recommended or blocked, expected memory and disk use, estimated local processing time after measurements exist, and whether CPU-only execution is available. |
| P2.5 has one frozen development observation set. | Run the same real-provider development cases for every profile and add access-equity extraction, interruption/resume, resource, and semantic-parity observations. Do not create labels from model output. |

## Memory-for-time execution policy

Portable execution trades additional sequential work for lower peak memory:

1. retain the deterministic parser and canonical evidence objects;
2. plan smaller source-resolvable extraction units;
3. extract one bounded claim class or relationship task at a time when needed;
4. persist each completed atomic result before continuing;
5. merge only schema-valid, source-resolvable payloads;
6. verify every accepted claim under the same rules as larger profiles;
7. route unresolved ambiguity to local review; and
8. reuse the resulting structured database for later questions.

Stronger profiles may combine compatible steps or process wider batches, but
must produce the same output schema and pass the same deterministic guards.
Profile changes may reduce latency and review burden; they may not unlock a
feature that the portable profile is forbidden to use.

## Installation and model-management behavior

One application build supports all profiles. Setup offers:

1. **Recommended**: detect hardware and install exactly one highest-safe
   certified profile.
2. **Custom**: install one or more selected profiles.
3. **Complete local pack**: install every compatible certified profile.

Users may download another model later, change the default, or select another
installed model for a new run. Existing extraction and answer records retain
their original provenance and are never relabelled after a profile change.
Removing an inactive model does not remove papers, evidence, reviews, or past
results.

Offline distribution may provide profile-specific model packs because weights
must physically reach the device. The application and database format remain
identical across packs.

## Local-only enforcement

The alpha build must:

- bind generative and embedding services to loopback;
- reject non-loopback provider resolution while local-alpha policy is active;
- disable cloud-model features and automatic remote fallback;
- make model downloads a separate, user-visible installation operation;
- never include prompts, evidence, documents, answers, or review content in
  update checks or telemetry; and
- fail readiness when the local-only boundary cannot be proven.

Local-only is a gate, not a preference or warning.

## Evaluation and promotion gates

Each profile is evaluated independently. Installing a larger model does not
transfer certification to a smaller model, a different quantization, or a new
digest.

All profiles must pass the same correctness floor:

- 100% source-resolvable accepted statements on the frozen development cases;
- 100% citation identity and active-run integrity;
- 100% qualification and contradiction preservation on covered cases;
- 100% negative-control abstention;
- 100% reviewer capture of injected unsafe answers;
- 0% reviewer unsafe escape;
- no unverified navigation text in factual synthesis;
- no silent paper loss caused by a smaller context window;
- no off-device generation, embedding, telemetry, or fallback; and
- successful interruption and checkpoint resume without duplicate accepted
  records.

The profile report must also disclose:

- extraction membership and unsupported-extraction rate;
- evidence-span validity and verification outcomes;
- answer semantic agreement, abstention, and review-routing differences;
- total model calls, prompt/completion tokens, and wall/CPU/GPU time;
- peak process, system, and GPU memory;
- model load/unload and queue behavior; and
- cold-install disk use and incremental-model download size.

Canonical byte identity across different models is not required. Semantic
differences must be adjudicated against the existing fixed evidence and
development expectations, never against another model's output. A smaller
profile may abstain or route more cases to review, but it may not pass an
unsupported result.

## Work order

### P2.6a - Profile and provenance contract

- Add the registry, stable IDs, exact digest pinning, reasoning invariants, and
  configuration/provenance changes.
- Preserve the current fixed role settings as a migration-compatible custom
  profile.

### P2.6b - Local model manager and readiness

- Implement hardware probing, recommended selection, one/custom/all install
  paths, later download/removal, integrity verification, and local-only
  readiness gates.

### P2.6c - Capacity-adaptive execution

- Parameterize extraction units, claim-type passes, verification batches,
  coverage sub-batches, context, concurrency, and model residency.
- Preserve existing checkpoints and add focused resume tests for every
  strategy.

### P2.6d - Clean profile matrix

- Run real local providers through the frozen Phase 2 development cases and
  the existing development papers.
- Record strict quality, review behavior, semantic differences, latency, and
  measured memory for every exact artifact.
- Certify only profiles that meet the common correctness and local-only gates.

### P2.6e - Alpha packaging

- Produce one application package with recommended, custom, and complete local
  model installation flows.
- Publish profile capability cards and keep parser unseen-gold promotion as a
  separate disclosed dependency.

## Exit condition

P2.6 is complete when a CPU-capable portable installation and the larger local
profiles can ingest, resume, retrieve, answer, and review the same frozen
development scenarios under one application build; every exact profile passes
the common safety floor and local-only gate; measured memory stays within its
declared hardware boundary; and users can install one model, all models, or an
additional model later without changing or invalidating prior records.

## Implementation checkpoint

The application now includes:

- three candidate total-system-memory profiles and a migration-compatible
  `custom` path;
- persisted local profile selection with one application-level role
  resolution;
- maximum-reasoning and bounded-context request controls, using Ollama's
  native local chat API where the OpenAI-compatible endpoint cannot enforce
  per-request context;
- profile-controlled extraction unit size, focused portable claim passes,
  evidence batches, verification batches, coverage batches, and output limits;
- strict loopback/non-cloud provider enforcement in local-only mode;
- local inventory, compatibility, install-one, install-all, select, later
  install, and inactive-model removal services through CLI/API surfaces;
- a first-launch `/models` experience with hardware summaries, an explicit
  local-only boundary, recommended/custom/compatible-pack paths, individual
  profile controls, exact installed digests, and alpha-readiness feedback;
- root routing that keeps unconfigured users in model setup and returns
  configured users to the normal Ask workflow;
- exact profile/model/runtime provenance and profile-sensitive stage cache
  fingerprints;
- schema version 21 storage for exact-artifact evidence-first certification;
- a certification gate that requires all P2.5 gates, zero off-device requests,
  model-free normal ingestion, successful interruption/resume, zero duplicate
  accepted records, exact installed digests, profile parity, multi-paper
  fidelity, and package validation; and
- alpha-readiness v3 blockers for custom, incompatible, uninstalled, or
  uncertified profiles and any non-local inference configuration.

The exact installed portable, standard, and workstation artifacts passed the
clean evidence-first matrix on 2026-07-30. They produced identical
evidence-state, answer, and citation hashes, retained high reasoning for every
optional call, and recorded zero off-device requests. Single-paper wall times
were 0.0456, 0.0423, and 0.0980 seconds respectively because accepted evidence
answered directly without generation. The clean installed-wheel workflow also
passed install-one, detect-all, select-later, ingestion, query, restart, and
recovery checks. `alpha-readiness-v3` now reports `ready` for bounded local
alpha use.

## Standard-profile real-provider smoke (2026-07-29)

The installed `standard-16g-system-v1` artifact
`6488c96fa5faab64bb65cbd30d4289e20e6130ef535a93ef9a49f42eda893ea7`
passed a real local answer-provider smoke using maximum reasoning, the
application's strict JSON schema, and exact claim/span citation resolution.
The accepted response completed in 20.782 seconds, returned one supported
paper-finding statement, preserved its supplied citation identity, and ended
with `finish_reason=stop`.

The first attempt exposed an important configuration defect: the old custom
answer default silently capped the profile at 768 tokens. The model spent that
entire allowance on high reasoning and correctly produced no final content,
which the application rejected. Profile output budgets are now authoritative
when a P2.6 profile is selected. The standard answer budget is 4096 tokens, and
the portable/standard/workstation role budgets were raised consistently to
leave room for both mandatory reasoning and the schema-constrained final
payload. A regression test proves that custom defaults no longer cap a selected
profile.

This earlier smoke remains provider-contract evidence rather than the final
answer route. The later evidence-first certification supersedes the requirement
to make extraction and verification generation calls during normal ingestion:
I2/I3 are model-free, and exact profile parity is measured on evidence state,
answers, citations, recovery, package behavior, memory, and local-only
operation.

The subsequent P2.7 adjudicator smoke showed that Ollama's OpenAI-compatible
endpoint does not apply a per-request context option. Managed answer,
synthesis, and adjudication calls therefore use the loopback-only native
`/api/chat` endpoint, which enforces each selected profile's `num_ctx`,
high-reasoning state, output ceiling, and JSON-schema format. Custom providers
remain on the OpenAI-compatible contract. This transport correction does not
certify a profile; it makes the configured context boundary real and auditable.
Optional managed generation roles retain native context enforcement. Normal
parser-grounded extraction and fidelity verification no longer require those
roles, so their absence cannot silently weaken ingestion correctness.
