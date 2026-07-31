# GROBID cold-start regression

Status: fixed and source-lifecycle stress-certified for Alpha 4.1; the prior
Alpha 4 cold-first-parse and steady-state resource-lifecycle claims remain
invalidated.

## Tester failure

The tester's BERT upload failed at I1 with:

```text
permanent_step_failure
Unhandled RemoteProtocolError:
Server disconnected without sending a response.
```

The supplied GROBID log ended while the full image was loading neural,
BidLSTM, and Wapiti models. It contained no PDF rejection or application
exception. A container restart or memory termination cannot be ruled out
without the tester's Docker inspect data, but the application-side defect is
unambiguous: an HTTP protocol disconnect escaped the retryable parser error
classification.

Subsequent evidence showed that the same disconnect can occur after normal
use, so cold initialization was not the complete diagnosis. The application
created a fresh HTTP client for each parse; stale HTTP connection reuse was
therefore not the cause. The Alpha 4 lifecycle instead kept GROBID resident at
about 5 GiB while Ollama could retain the selected 3.4, 6.6, or 17 GB
generation model. That overlap violates the practical memory boundary of the
8 and 16 GB access-equity profiles and can force the parser service out during
ordinary query-then-upload use.

A second tester symptom appeared on Setup: `ConnectTimeout: Timed out`
remained visible while **Start pinned GROBID parser** could be clicked again.
This was a setup-state defect, not a useful diagnosis. The two-second
liveness probe can legitimately time out while the full-text service is
loading or busy, and the page allowed overlapping startup requests.

## Why the previous validation missed it

1. `GrobidClient` caught timeouts and network errors but not the broader
   `httpx.TransportError` family containing `RemoteProtocolError`.
2. GROBID readiness checked only `/api/isalive` and `/api/version`. Those
   endpoints can respond before the full-text route has finished lazy model
   initialization.
3. Unit tests covered HTTP 503 but never simulated a server disconnect during
   a streamed full-text response.
4. The Windows clean-install validator uploaded and queued a PDF, then
   cancelled it before the worker parsed it.
5. The ten-trial stress run isolated application data but reused a warm
   GROBID service on a roughly 64 GiB machine. It was not a cold parser-runtime
   test.
6. Setup tests covered one successful start but not repeated clicks,
   concurrent API starts, a slow liveness response, or reopening Setup while
   startup was in progress.

## Fix

- All HTTP transport failures during GROBID parsing are retryable
  `grobid_unavailable` failures rather than permanent unknown failures.
- Managed GROBID startup now posts a real one-page text PDF to
  `/api/processFulltextDocument`, consumes the response, and retries transient
  disconnects before reporting startup success.
- The Upload page exposes **Retry parse** for a failed I1 run. It requeues the
  same registered document and refuses to create a duplicate parse.
- Diagnostics distinguish model warmup/disconnect failures from PDF
  rejection and direct users to inspect Docker restarts or memory failures if
  the retry also fails.
- Managed generation is retained for only 30 seconds after a query. Before
  I1, the selected Ollama generation model is explicitly unloaded, GROBID is
  started and revalidated on demand, and the managed GROBID container is
  stopped immediately after parsing to return roughly 5 GiB to the system.
- If GROBID disconnects mid-parse, I1 invalidates readiness, records container
  status/OOM/exit/restart/memory-limit context, releases the failed runtime,
  and lets the durable retry start and warm a clean parser instance.
- Windows validation reports packaging-only coverage honestly. Its opt-in
  cold gate requires a real paper, a missing pinned image at the start, the
  exact installed artifact, full-text warmup, and a durable I1 checkpoint.
- Setup and worker lifecycle operations share a process-wide GROBID lock.
  Setup additionally uses a non-blocking single-flight guard: an overlapping
  request reports the current operation and never issues a second Docker
  start.
- The Setup page disables dependency controls during startup, displays
  elapsed progress, polls an already-running background operation after a
  reload, and tells the user not to start it again. Cold setup gets a
  ten-minute full-model initialization budget without holding the browser's
  start request open. A timeout from the short status probe is translated
  into an initializing/busy state with container status, OOM, exit, restart,
  and memory-limit context.
- The managed action is labelled **Download and verify local parser** or
  **Start and verify local parser**. The adjacent secondary action is
  explicitly a setup/troubleshooting guide rather than another apparent
  start button.
- Live Setup progress reports the observable three-stage sequence—pinned
  image download, container/model initialization, and full-text
  verification—with elapsed time and an indeterminate animation within the
  current stage. It does not invent byte or model-load percentages that
  Docker/GROBID do not expose.
- The installed image is no longer sufficient for a green on-demand state.
  The app persists a readiness certificate only after the digest-pinned
  managed container successfully processes the packaged full-text PDF.
  Invalidated or never-warmed installations remain Setup blockers.

## Certification policy

An isolated database is not an isolated parser runtime. Future release
evidence must state separately:

- packaging lifecycle passed;
- warm end-to-end ingestion passed; and
- cold exact-artifact first parse passed.

Only the third statement covers this regression.

Steady-state certification must also exercise query followed by upload while a
generation model is resident, verify that the model is released before I1,
repeat BERT and Adam parses, and confirm zero GROBID restarts or OOM events.

## Alpha 4.1 stress result

On 2026-07-31, the managed lifecycle harness ran ten stopped-to-ready cycles,
alternating BERT and Adam. Every cycle processed a real full-text document and
then stopped the managed container. Results: 10/10 parses passed, zero Docker
restarts, zero OOM kills, 3.722 GiB maximum observed container usage under the
8 GiB limit, 24.305–30.456 seconds per parse, and 105.625–115.004 seconds per
deliberately cold start/parse/stop cycle. The full raw report SHA-256 is
`39769f74923d7d41a1521700ae65baa044d1d8dd757394317d8231dc48e05876`.

This proves the checked-out source lifecycle on this Docker-ready machine. The
hosted Windows packaging job still labels its artifact check
`packaging_lifecycle_only`; it must not be described as an exact-artifact cold
machine certification.
