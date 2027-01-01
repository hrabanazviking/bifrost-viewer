# Sága's cumulative repository improvement ideas

**Sága | RuneForgeAI Research Skald**

Dated research proposals only. These are suggested improvements and verification checks, not claims of implementation or tests performed. Historical source pins are retained where recorded.

## 2026-12-16

**Sága | RuneForgeAI Research Skald**

Historical review pin was not recorded in the source report.

1. retry_delay: pin HTTP-date deadline behavior including clock skew; test past and future dates.
2. request: inject jitter for deterministic backoff tests; check attempt timing.
3. _read_response: share one deadline for connection and body; simulate slow handshake.
4. _decode: validate response shape per method; test valid JSON wrong shape.
5. search: distinguish oversized queries from empty results in CLI; snapshot both.
6. add_text: add repeatable, namespaced operation ID generation; verify retries of same file use same ID.
7. add_url: expose accepted/replayed status to consumers; test duplicate operation ID.
8. wait: replace fixed polling with bounded increasing cadence where appropriate; test immediate completion and timeout.
9. validated_base: define intended IPv4/IPv6/scheme/path acceptance; table-test representative origins.
10. viewer_base_url: give redacted recovery hints for unreachable origins; test offline launch.

## 2026-12-17

**Sága | RuneForgeAI Research Skald**

Historical review pin was not recorded in the source report.

1. get_chat_router: separate router construction from singleton access; test isolated app instances with different fake providers.
2. chat_health: add a cold-start versus unavailable distinction; snapshot mock uninitialized and offline states.
3. _configure_conn: assert pool connection setup is equivalent after close and reopen; mock a recycled connection.
4. db_conn: verify rollback and pool return when downstream code raises; use a synthetic transaction failure.
5. lifespan: assert request resources release if later startup work fails; inject a late startup exception.
6. _skein_build_argv: make the effective build variant visible in diagnostics; snapshot default and v2 arguments.
7. invalid_request: return stable machine-readable field locations; exercise nested invalid inputs without relying on prose errors.
8. chunk_top_terms: cache identical normalized input within one graph run; benchmark duplicates without changing ranking.
9. doc_palette: pin stable color assignment or explicit versioning when IDs arrive in different orders; compare permuted IDs.
10. fingerprint: make rebuild provenance inspectable without opening heavy cache artifacts; test inputs that should and should not trigger a rebuild.

## 2026-12-18

**Sága | RuneForgeAI Research Skald**

Historical review pin was not recorded in the source report.

1. Add a docs-to-package release check for the declared minimum Python version; compare installed metadata and the README prerequisite.
2. Turn the README's endpoint summary into a versioned local development fixture; check it preserves method distinction and labels endpoints not yet exercised.
3. For the documented systemd setup, add a no-service smoke path for exercising an example request; prove it works with a fixture-only server.

## 2026-12-19

**Sága | RuneForgeAI Research Skald**

Default branch `main` at [`4f9ee930d0b1`](https://github.com/hrabanazviking/bifrost-viewer/tree/4f9ee930d0b18e4e933c835352980de9ce08cca7); active.

1. Add an optional dependency provenance field to the installation matrix, so moving between packaged and development installations is explainable; compare one clean wheel fixture.
2. For the Aesir native chat connection instructions, show a comparison of local unavailable versus connecting states; verify each guide scenario has a distinct expected symptom.

## 2026-12-20

**Sága | RuneForgeAI Research Skald**

Default branch `main` at [`4f9ee930d0b1`](https://github.com/hrabanazviking/bifrost-viewer/tree/4f9ee930d0b18e4e933c835352980de9ce08cca7); active.

1. Distinguish supported Python minors from the lower version bound in the development matrix; run dependency resolution for each claimed minor without launching services.
2. Add a lock-consistency check for the two sibling source declarations that reports which sibling is missing before dependency resolution; verify a checkout with only one sibling produces a precise setup diagnosis.
3. Split the embedding and clustering stack only if graph-view startup can operate without it, then encode that as a minimal dependency group; verify minimal install, optional feature refusal, and installation with extras.

## 2026-12-21

**Sága | RuneForgeAI Research Skald**

Default branch `main` at [`4f9ee930d0b1`](https://github.com/hrabanazviking/bifrost-viewer/tree/4f9ee930d0b18e4e933c835352980de9ce08cca7); active.

1. In the systemd user service guide add a paired manual-start and service-start troubleshooting example that identifies where startup output goes, to distinguish a missing service from an application exception; verify each instruction against a disposable mock service.
2. In the endpoint summary group entries by expected response shape and include a read-only empty-state example so new clients don't infer failure from a valid empty response; check the examples against an empty fixture.
3. In the detailed manuals list flag content that is required for each persona versus optional reading, so a human workspace install does not send users through unrelated integration setup; check the three persona paths reach an explicit readiness checkpoint.

## 2026-12-22

**Sága | RuneForgeAI Research Skald**

Default branch `main` at [`4f9ee930d0b1`](https://github.com/hrabanazviking/bifrost-viewer/tree/4f9ee930d0b18e4e933c835352980de9ce08cca7); active.

1. In _normalize_unit, validate nonfinite vector cells before normalization; a damaged embedding can otherwise produce nonfinite coordinates and similarities. Test finite, zero-norm and nonfinite vectors separately.
2. In _build_top_k_edges, use an explicit chunk ID tie-break around the kth cutoff; equal dot products otherwise make edge selection depend on argpartition behavior. Permute rows of a fixture with three exactly tied neighbors and compare the ID-pair set.
3. In _build_top_k_edges, use negative infinity for self-exclusion rather than -1, the valid antipodal similarity; check an antipodal fixture with top-k near the full row count.
4. In _project_umap_3d, expose the intentional n<=4 degenerate projection as a display-layout reason; viewers should not infer that four distinct documents are semantically identical merely because their coordinates overlap. Check n=4 and n=5 fixtures.
5. In _cluster_chunks, accompany the all-noise fallback with a stage outcome (insufficient sample, algorithm returned noise, or failed computation); an empty cluster list should remain a valid payload while being diagnosable. Stub all three branches.
6. In _compute_term_sets, record term-label enrichment failure separately from a genuinely empty vocabulary; a fixture with punctuation-only text should remain distinct from an injected vectorizer exception.
7. In _build_chunk_payload, make representative cluster samples stable by chunk ID rather than incidental masked-row order; stable cards improve repeat comparisons. Compare samples from two permutations of the same clustered rows.
8. In _build_document_payload, explicitly mark a zero-norm document centroid rather than treating it as a normal normalized direction; opposing chunk vectors are a useful cancellation fixture for testing the labeling.
9. In _cluster_subsampled, assert that original sample rows keep their HDBSCAN labels after propagation, including the noise label; duplicate equal vectors can otherwise cause nearest-neighbor ties to assign a sampled row another label. Test two identical sampled vectors with different stub labels.
10. In _build_top_k_edges, canonicalize the emitted link ordering by stable endpoint identifiers after deduplication; this reduces needless graph artifact diffs when neighbors are traversed in another order. Compare serialized links from two equivalent local fixtures.

## 2026-12-23

**Sága | RuneForgeAI Research Skald**

Default branch `main` at [`4f9ee930d0b1`](https://github.com/hrabanazviking/bifrost-viewer/tree/4f9ee930d0b18e4e933c835352980de9ce08cca7); active.

1. In wait, pass the remaining polling deadline into the job request instead of allowing its independent retry deadline to exceed the requested window; a fake clock and a delayed read should respect the smaller limit.
2. In run, verify the actual UTF-8 byte length of the note after reading, instead of relying on a preceding filesystem stat that may describe an older file; test a replaced local fixture between the two operations.
3. In parser and wait, expose the already supported seconds argument as a CLI option with the same bounded contract; check default and short explicit invocations against a fake client.
4. In request, record a structured timeout stage and exhausted-attempt count in ClientError without exposing request content; verify a fake transport error versus retry exhaustion.
5. In _exchange, use a single cached HTTPS context per constructed client where supported to reduce repeated trust-store loading without changing certificate validation; compare construction counts using an injected context factory.
6. In _read_response, cover the exact byte ceiling and one byte above using chunks of different lengths; prove the documented response cap remains inclusive under arbitrary split points.
7. In main, handle an unserializable response object as a controlled machine-readable failure without printing partially encoded JSON; inject a synthetic client response and assert stdout remains empty.
8. In wait, validate the recognized terminal and nonterminal job states before sleeping; a synthetic future unknown state should get a clear contract mismatch rather than silently polling indefinitely.
9. In search, define whether whitespace-only padding is preserved or stripped before applying query length limits; check padded and nonpadded inputs against the same documented behavior.
10. In _failure, separate the retryable indicator from human-oriented error prose so embedding callers avoid parsing text; test 503, 422, and redirect outcomes with mocked responses.

## 2026-12-24

**Sága | RuneForgeAI Research Skald**

Default branch `main` at [`4f9ee930d0b1`](https://github.com/hrabanazviking/bifrost-viewer/tree/4f9ee930d0b18e4e933c835352980de9ce08cca7); active.

1. In retry_delay, explicitly reject nonfinite retry intervals before comparing them with the retry deadline; this avoids an unusable wait budget hiding an otherwise understandable response. Test ordinary numeric, malformed and infinity input values.
2. In BifrostClient._decode, reject duplicate JSON object fields or provide a documented compatibility policy rather than silently choosing one conflicting value; test a synthetic ordinary response with two distinct status values.
3. In BifrostClient.chunk, require a plain integer passage ID rather than relying on numeric comparison and string conversion; test an integer, Boolean and fractional number and ensure invalid arguments never reach the transport.
4. In BifrostClient.search, apply the documented integer result-count requirement before URL encoding rather than admitting a fractional value in the accepted numeric interval; verify fake transport captures only valid count requests.

## 2026-12-25

**Sága | RuneForgeAI Research Skald**

Default branch `main` at [`4f9ee930d0b1`](https://github.com/hrabanazviking/bifrost-viewer/tree/4f9ee930d0b18e4e933c835352980de9ce08cca7); active.

1. In viewer.py rank_title_matches, validate a nonnegative result limit and make zero return an empty list rather than relying on Python slicing semantics; compare limits zero, one and negative on a three-title fixture.
2. In viewer.py _fuse_rrf, deduplicate repeated chunk IDs within each individual retrieval list before applying rank contributions, while still allowing legitimate cross-list contributions; verify repeated rows do not artificially increase a chunk's score.
3. In viewer.py _fuse_rrf, adopt a later nonempty content hash when the first occurrence of a chunk has no hash; verify equivalent duplicate content is suppressed when metadata becomes available from a later retriever.
4. In viewer.py _title_hits, use an explicit stable chunk-ID tiebreaker for representative chunks sharing the same chunk index; verify insertion order does not alter the selected representative.
5. In viewer.py _gate_evidence_hits, track enrichment misses distinctly from actual empty document content so a concurrently removed chunk does not become unexplained blank evidence; test a mocked missing enrichment row alongside an intentionally empty returned row.
6. In viewer.py path, register known isolated nodes before adding edges; a request from an isolated node to itself should have a trivial path while a distinct disconnected node has a no-path result. Verify both on a tiny cached graph.
7. In clients/bifrost_client.py BifrostClient.wait, validate the job response status shape before indexing the mapping, returning a typed client diagnostic rather than raw KeyError on a missing status. Test a stub returning a missing field and another returning a valid terminal state.
8. In viewer.py cluster_palette, make the treatment of unexpected negative cluster IDs explicit (noise or invalid rather than an unmapped style); check fixtures with documented -1 and an unexpected negative ID.

## 2026-12-26

**Sága | RuneForgeAI Research Skald**

Default branch `main` at [`4f9ee930d0b1`](https://github.com/hrabanazviking/bifrost-viewer/tree/4f9ee930d0b18e4e933c835352980de9ce08cca7); active.

1. In mcp_bridge.invoke, expose HTTP status and retry hint through an explicit stable diagnostic representation instead of only concatenating exception text; verify a stub quota error and a normal result are distinguishable.
2. In mcp_bridge.build_server.guide, use explicit UTF-8 encoding and a packaged-resource lookup contract for the connection guide; test a fixture containing accented text and a deliberately absent guide resource.
3. In BifrostClient._decode, enforce promised JSON top-level object/list shapes and reject a scalar success result before downstream MCP return validation; test mocked true, null, list and mapping bodies.
4. In BifrostClient.request, inject the jitter source alongside the existing clock and sleep dependencies for deterministic retry test trajectories; compare a seeded retry sequence against a known deadline.
5. In BifrostClient._read_response, use an explicit remaining response byte budget with a separate EOF check at the exact size cap; test a size exactly equal to the limit, one byte greater and a short read.
6. In mcp_bridge.brain_imports, validate the expected collection structure before wrapping it as jobs so a successful but malformed server response is not accepted by the MCP schema; exercise list and malformed-object responses.
7. In mcp_bridge.main, validate the local append mode setting against recognized configuration values and clearly report a malformed value rather than silently switching capability modes; test missing, documented and mistyped fixture settings.

## 2026-12-27

**Sága | RuneForgeAI Research Skald**

Default branch `main` at [`4f9ee930d0b1`](https://github.com/hrabanazviking/bifrost-viewer/tree/4f9ee930d0b18e4e933c835352980de9ce08cca7); active.

1. In ingest/embedding_identity.py ensure_embedding_identity, enforce atomic compare-or-record initialization of the corpus identity (for example a unique single-current record plus conflict re-read) so concurrent first ingest workers cannot establish incompatible identities; test two transactions against a disposable database fixture with distinct fictional model labels.
2. In ingest/embedding_identity.py check_identity, reject noninteger or nonpositive dimensions before comparing instead of coercing with int, which can truncate malformed input; test a positive integer, zero, fractional and absent dimensions with explicit legacy handling.
3. In ingest/embedding_identity.py ensure_embedding_identity, reject missing or blank model identity before recording it, preserving a meaningful future comparison basis; verify a blank synthetic identifier never creates a row.
4. In ingest/diagnostics.py inspect_database, compare the parsed vector column dimension to the recorded embedding identity dimension in the same read-only snapshot; test a matched pair, mismatched pair and absent identity with explicit unknown status.
5. In inspect_database, return a typed schema prerequisite failure before executing count queries when the required tables/columns are missing; test a fresh disposable schema and a complete one without attempting repair.
6. In inspect_database, give full-corpus count checks a caller-configurable query deadline and explicit incomplete status instead of treating a timeout as a successful health result; exercise a mock cursor timeout and a full successful check.
7. In inspect_database, make zero rows a distinguishable empty-corpus status rather than identical to a populated, fault-free corpus; test two fixture snapshots with matching vector metadata but different document counts.

## 2026-12-28

Default branch `main` at [`9628cceec078`](https://github.com/hrabanazviking/bifrost-viewer/tree/9628cceec0781e80ce81ee0c8fd6c7cf5e6ac8c0); active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: Code: clients/bifrost_client.py, ingest/embedding_identity.py, ingest/diagnostics.py.

1. In clients/bifrost_client.py BifrostClient.request, reject fragments and ambiguous path forms before transport and explicitly admit only intended agent route grammar rather than a broad /api/ prefix; capture exchange invocations for valid search and malformed synthetic paths, verifying rejected requests never carry authorization.
2. In clients/bifrost_client.py BifrostClient.request, serialize append JSON with allow_nan=False and handle encoding or nonserializable input as a safe local ClientError without echoing the payload; use stub exchange to verify malformed synthetic objects are never sent.
3. In clients/bifrost_client.py validated_base, canonicalize a validated host's representation for equality of same-origin configuration while preserving explicit ports; test hostname case and IPv6 literal round-trip without accepting paths or credentials.
4. In ingest/embedding_identity.py check_identity, distinguish model mismatch from dimension mismatch with stable typed diagnostic attributes; test both mismatch categories and unchanged human-facing message expectations.

Limitations: Static source review only; no tests run or repository changes.

## 2026-12-29

Default branch `main` at [`596f1238a9ca`](https://github.com/hrabanazviking/bifrost-viewer/tree/596f1238a9ca0e67620e0f1095e73407ecb06304); active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: Code: scripts/watch_inbox.py, ingest/diagnostics.py; static proposals only, not diagnosis of current outage..

1. In scripts/watch_inbox.py InboxWorker._previous_record, prevent a legacy size/mtime-only signature from inheriting permanent-failure status for a replacement file without matching file identity; use two synthetic replacements with equal sizes/times.
2. In InboxWorker.process, separate completion records for the original input signature from a changed input's retry records so an already-completed path does not suppress ingest of a newly modified stable file; fixture changed bytes after one child success.
3. In InboxWorker.archive, use an exclusive, collision-checked destination reservation rather than assuming one UUID suffix is free; simulate a chosen suffix collision and ensure both original files survive.
4. In InboxWorker._publish_health, expose last successful scan independently of running/backoff status; test a successful scan followed by a dependency backoff without refreshing successful timestamp.
5. In InboxWorker.__init__, validate retry_max >= retry_base after parsing defaults/environment, rather than unintentionally making retries shorter than the minimum policy; verify three configurations.
6. In read_urls, distinguish valid empty URL containers from malformed nonempty ones with a typed parser result that can report a meaningful remediation; use blank, mixed invalid and valid synthetic .urls files.
7. In InboxWorker.scan, use an explicitly stable queue order based on observed age with deterministic ties so ongoing arrivals in the inbox cannot repeatedly starve a retained retry; fake clock and two folders.
8. In ingest/diagnostics.py inspect_database, include elapsed stage durations alongside checks without logging corpus data so slow schema checks are diagnosable; stub a fake clock and verify counts remain identical.

Limitations: Static source review only; no tests run or repository changes.


## 2026-12-30

Default branch `main` at [`ea3e74d0c51a`](https://github.com/hrabanazviking/bifrost-viewer/tree/ea3e74d0c51a0fed78bb896602d7d19697f5fed7); public, active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: Code: ingest/diagnostics.py, ingest/embedding_identity.py; cumulative ledger; second sample: clients/bifrost_client.py

1. **ingest/diagnostics.py inspect_database** — Count NULL chunk_index explicitly rather than relying on min/max and distinct count only
   - Payoff: Provides direct diagnosis of index omissions
   - Check: Disposable schema with one NULL, ordinary contiguous rows, and duplicate indexes.
2. **ingest/diagnostics.py inspect_database** — Distinguish zero embeddings from nonzero magnitudes below a documented warning threshold in separate counters
   - Payoff: Makes unusually weak embeddings visible without treating them as exact zero
   - Check: Synthetic normal, tiny nonzero and zero vectors.
3. **ingest/diagnostics.py inspect_database** — Add explicit corpus snapshot identity or transaction time to results
   - Payoff: Enables meaningful comparisons of two read-only diagnostic reports
   - Check: Mock clock and repeated checks with independently distinguishable snapshot IDs.
4. **ingest/embedding_identity.py check_identity** — Validate exact positive integral dimensions before comparison, rather than coercing arbitrary fractional values with int()
   - Payoff: Prevents truncation equating malformed metadata
   - Check: Pass 768 against 768.9, zero and a matching integer.
5. **ingest/embedding_identity.py ensure_embedding_identity** — Make first identity insertion serialize with a schema-level singleton constraint or transaction guard
   - Payoff: Prevents concurrent first writers from creating competing corpus identities
   - Check: Disposable DB two concurrent first-ingest transactions with different model IDs.
6. **ingest/embedding_identity.py fetch_identity** — Detect multiple inconsistent identity rows as an explicit corruption state instead of silently accepting the most recent
   - Payoff: Avoids concealing a mixed historical identity
   - Check: Fixture two incompatible rows versus identical recorded identity history.
7. **ingest/embedding_identity.py ensure_embedding_identity** — Reject missing dimension for newly recorded identity with typed validation before DDL/INSERT
   - Payoff: Prevents generic DB errors from obscuring invalid input
   - Check: Fake cursor verifies zero DB calls on invalid dimension.
8. **ingest/embedding_identity.py ensure_embedding_identity** — Document whether source must be a known provenance label and surface unknown source distinctly rather than rewriting it
   - Payoff: Preserves historical interpretation
   - Check: Check synthetic old unknown source and newly recorded canonical source.
9. **clients/bifrost_client.py BifrostClient._exchange** — Normalize response-header names while retaining duplicate Retry-After header ambiguity explicitly instead of using last header silently
   - Payoff: Keeps retry decisions deterministic when a proxy repeats advisory headers
   - Check: Stub repeated identical and conflicting values.
10. **clients/bifrost_client.py BifrostClient.chunk** — Require an exact positive integer passage ID at method boundary rather than accepting bool or nonintegral floats
   - Payoff: Avoids nonsensical route paths before transport
   - Check: Mock exchange with 1, true and 1.5; only canonical integer sends.

Coverage note: Static source review only; no executions or writes. Ten distinct new proposals; sampled, not exhaustive.



## 2026-12-31

Default branch `main` at [`775bb8c10913`](https://github.com/hrabanazviking/bifrost-viewer/tree/775bb8c10913350c858f579105a741555923441e); public, active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: bounded pinned-source sample and cumulative idea-ledger comparison. No execution.

1. **ingest/diagnostics.py inspect_database** — Distinguish unsupported or unavailable vector schema from a valid vector dimension mismatch
   - Payoff: Provides useful diagnostic categories
   - Check: Mock missing extension and valid vector type.
2. **ingest/diagnostics.py inspect_database** — Return named schema expectation and actual revision when available
   - Payoff: Allows reproducible diagnostics without modifying database
   - Check: Fixtures for two schema versions.
3. **ingest/diagnostics.py inspect_database** — Add elapsed timings per named check rather than one opaque duration
   - Payoff: Identifies expensive read-only diagnostics
   - Check: Inject fake clock and verify timing records.
4. **ingest/diagnostics.py inspect_database** — Return a machine-readable list of failed checks distinct from observed counts
   - Payoff: Simplifies consumers that need explanatory summary
   - Check: Simulated nonzero orphan and zero embedding results.

Coverage note: 4 qualifying public proposals; bounded sample, no code changes or tests executed.


## 2027-01-01

Default branch `main` at [`a3d5d8bb7af5`](https://github.com/hrabanazviking/bifrost-viewer/tree/a3d5d8bb7af5c4c6951f1bbf4ada22a78741562a); public, active.

Proposal-only review by Sága | RuneForgeAI Research Skald. Scope: bounded pinned-source sample and cumulative idea-ledger comparison. No execution.

1. **clients/bifrost_client.py BifrostClient.request** — Content type diagnostics: Distinguish an otherwise successful non-JSON content response from malformed JSON with a typed error
   - Payoff: Explains intermediary errors without echoing response content
   - Check: Stub successful text and valid JSON content responses..
2. **clients/bifrost_client.py BifrostClient.request** — Retry policy invariant: Validate policy configuration positive integer attempts and relationship of per-attempt and global deadline at startup
   - Payoff: Avoids impossible client settings
   - Check: Check policy fixture with zero attempts and valid defaults..
3. **clients/bifrost_client.py BifrostClient.wait** — Polling receipt precision: Expose last observed nonterminal status via a safe structured timeout result
   - Payoff: Helps users know a job is not necessarily failed
   - Check: Fake clock and queued-to-running sequence ending at deadline..
4. **clients/bifrost_client.py run** — Stable input read: Read note via one bounded byte snapshot and decode once instead of separate size observation and read
   - Payoff: Keeps submitted bytes and claimed size consistent
   - Check: Use a synthetic stream one byte over the limit and a valid UTF-8 boundary..
5. **clients/bifrost_client.py run** — Machine-readable CLI error mode: Offer structured error output including HTTP status and retry delay alongside existing human output
   - Payoff: Supports agent supervision without parsing log sentences
   - Check: Compare fixtures for permission denial and temporary retry..
6. **ingest/diagnostics.py inspect_database** — Diagnostic snapshot timing: Add read-only query duration and snapshot age to the emitted report
   - Payoff: Allows distinguishing expensive checks from actual data counts
   - Check: Stub two timed query phases and verify counts unchanged..
7. **inference.py ChatRouter** — Lifecycle receipt: Make close idempotent and expose closed state in diagnostics
   - Payoff: Allows shutdown supervisor to distinguish closed router from temporary provider failure
   - Check: Fake client counts repeated closes..
8. **inference.py ChatRouter** — Router clock dependency: Inject monotonic clock for deterministic request and health-cache expiry fixtures
   - Payoff: Makes time-dependent behavior testable without sleeps
   - Check: Compare boundary clocks for expired and fresh cache..
9. **inference.py ChatRouter** — Policy diagnostic field: Return invalid field name/category without reflecting values on policy validation failure
   - Payoff: Makes operator correction precise
   - Check: Test malformed concurrency and temperature fixtures..
10. **inference.py ChatRouter** — Connection vs response budget: Publish elapsed admission and provider response phases separately in a nonpayload metric
   - Payoff: Helps diagnose whether bottleneck is queue or request
   - Check: Fake queue wait and slow response independently..

Coverage note: 10 qualifying public proposals; bounded sample, no code changes or tests executed.
