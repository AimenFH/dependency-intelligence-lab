# Ticket plan: concurrent dependency intelligence

This plan was derived from `SPEC.md` v1.0, `AGENTS.md`, the public interfaces
under `src/`, and `tests/test_contract.py`. No code was edited to produce it.

## Starting point

These modules are supplied and are not reworked: `domain.py`, `ports.py`,
`errors.py`, `http.py`, `upstream_models.py`, `advisories.py`, `singleflight.py`,
`manifest.py`, `api.py`, `agent_tool.py`, `tool_cli.py`, `reporting.py`,
`bootstrap.py`, `fake_upstreams.py`.

Five seams are open. Each raises `NotImplementedError` in the starter.

| Seam | Interface it must satisfy |
| --- | --- |
| `sources/pypi.py` | `PackageMetadataSource.fetch_metadata` |
| `sources/osv.py` | `VulnerabilitySource.fetch_vulnerabilities` |
| `sources/deps_dev.py` | `SupplyChainSource.fetch_supply_chain` |
| `cache.py` | `AssessmentCache` (`get`, `put`) plus `size` |
| `service.py` | `DependencyScanner.scan` and `.assess` |

Of the 11 contract tests, 10 depend on a seam and fail on the starter. Only
`test_agent_tool_rejects_parent_escape` and the 4 tests in
`tests/test_supplied.py` pass.

## Tickets

T1 to T5 each own one production file and one new test file. T6 owns one new
test file and the two documents, and no production file. No two tickets edit the
same file. `tests/test_contract.py`, `tests/fakes.py`, `SPEC.md` and
`checks/readiness.py` are read-only for everyone.

### T1: PyPI metadata adapter

- Owner: Aimen El-Sayed
- Branch: `ticket/t1-pypi`
- Goal: turn a PyPI JSON response into `PackageMetadata`.
- Owned files: `src/dependency_intelligence/sources/pypi.py`, `tests/test_source_pypi.py` (new)
- Spec and criteria: §4.1, AC-02 (PyPI part)
- Acceptance:
  - calls `GET {base}/pypi/{normalized-name}/json` through `JsonHttpClient.request_json` with `ServiceName.PYPI`;
  - validates with `parse_response(PyPIResponse, …)` and returns `info.version` and `info.requires_python`;
  - accepts an absent `requires_python` and returns `None` for it;
  - raises `SourceRequestError` with kind `invalid_response`, service `pypi`, not retryable, for a missing `info`, an empty version, or an unparseable version;
  - lets failures raised by the HTTP policy (404, 503, timeout) pass through unchanged.
- Focused check: `uv run pytest tests/test_source_pypi.py`
- Dependencies: none.
- Commit: `Implement PyPI metadata adapter`

### T2: OSV vulnerability adapter

- Owner: Aimen El-Sayed
- Branch: `ticket/t2-osv`
- Goal: turn an OSV query response into a merged tuple of `Vulnerability`.
- Owned files: `src/dependency_intelligence/sources/osv.py`, `tests/test_source_osv.py` (new)
- Spec and criteria: §4.2, AC-02 (OSV part)
- Acceptance:
  - calls `POST {base}/v1/query` with `{"package": {"name": …, "ecosystem": "PyPI"}, "version": …}`;
  - returns `()` when the `vulns` field is omitted, which is a successful empty answer;
  - passes the records through the supplied `merge_advisories`, so transitive alias chains collapse to one advisory that keeps every alias and an available summary;
  - raises `invalid_response` attributed to `osv` for a wrongly typed `vulns` or an entry without `id`.
- Focused check: `uv run pytest tests/test_source_osv.py`
- Dependencies: none. Ambiguity A4 must be settled first.
- Commit: `Implement OSV vulnerability adapter`

### T3: deps.dev supply-chain adapter

- Owner: Aimen El-Sayed
- Branch: `ticket/t3-deps-dev`
- Goal: combine version metadata and the dependency graph into `SupplyChainInformation`.
- Owned files: `src/dependency_intelligence/sources/deps_dev.py`, `tests/test_source_deps_dev.py` (new)
- Spec and criteria: §4.3, AC-02 (deps.dev part), AC-03 (second sentence)
- Acceptance:
  - calls `GET {base}/v3/systems/PYPI/packages/{name}/versions/{version}` and the same path with `:dependencies`;
  - starts both requests before either is allowed to finish;
  - returns licenses as a tuple, `publishedAt` when present, and the count of nodes with relation `DIRECT`;
  - returns `()` for missing `licenses`;
  - raises `invalid_response` attributed to `deps.dev` for a graph with no `SELF` root, two roots, a graph `error`, or node `errors`;
  - cancels the other request when one fails and raises one `SourceRequestError` (never an `ExceptionGroup`).
- Focused check: `uv run pytest tests/test_source_deps_dev.py tests/test_contract.py::test_deps_dev_requests_start_concurrently`
- Dependencies: none. Ambiguity A5 must be settled first.
- Commit: `Implement deps.dev supply-chain adapter`

### T4: TTL/LRU cache

- Owner: Aimen El-Sayed
- Branch: `ticket/t4-cache`
- Goal: a concurrency-safe, process-local cache with fixed expiry and LRU eviction.
- Owned files: `src/dependency_intelligence/cache.py`, `tests/test_cache.py` (new)
- Spec and criteria: §6, AC-05 (expiry and eviction)
- Acceptance:
  - fixes expiry at insertion from the injected monotonic clock, and a read does not extend it;
  - drops an entry once `clock() >= inserted + ttl` (the contract test advances by exactly the TTL and expects a miss);
  - marks an entry most recently used on a read, and evicts the least recently used entry when `max_entries` is exceeded;
  - `size()` counts live entries after dropping expired ones;
  - stores whatever it is given. The "complete only" rule belongs to T5.
- Focused check: `uv run pytest -m cache`
- Dependencies: none.
- Commit: `Implement TTL and LRU assessment cache`

### T5: scanner orchestration

- Owner: Aimen El-Sayed
- Branch: `ticket/t5-scanner`
- Goal: concurrent source aggregation per package, single-flight, bounded package concurrency, cancellation.
- Owned files: `src/dependency_intelligence/service.py`, `tests/test_scanner.py` (new)
- Spec and criteria: §5, §6 ("cache only complete assessments"), §7, AC-03 (first sentence), AC-04, AC-05 (hit, miss, coalesced), AC-06, AC-07, AC-08 (cancellation)
- Acceptance:
  - `assess` starts all three source calls before any finishes;
  - each source outcome is either data or one `SourceFailure`;
  - one failed source yields an assessment with `None` for that field plus the failure, and three failed sources yield `assessment=None`, which `ProjectScanReport.status` needs in order to become `failed`;
  - failures are listed in a fixed order: pypi, osv, deps.dev;
  - only complete assessments are written to the cache, so a partial result calls its sources again on the next scan;
  - a cache hit reports `hit`, the caller that started a load reports `miss`, and callers that joined it report `coalesced`. Five simultaneous identical misses cause one call per source;
  - `scan` never runs more than `max_concurrent_packages` at once and returns results in input order;
  - cancelling a scan cancels and awaits its package tasks. Cancelling one of several waiters leaves the shared load running, and cancelling the last waiter cancels the source calls.
- Focused check: `uv run pytest -m orchestration`
- Dependencies: `ports.py` and `singleflight.py`, both supplied and stable. The contract test `test_complete_result_is_cached_and_identical_misses_coalesce` builds a real `AsyncTTLCache`, so T5 merges after T4. Ambiguities A1, A2, A3 and A6 must be settled first.
- Commit: `Implement concurrent dependency scanner`

### T6: integration, acceptance tests and evidence

- Owner: Aimen El-Sayed (also the integrator)
- Branch: `ticket/t6-acceptance`
- Goal: prove the merged system against the acceptance criteria that no single ticket can show alone.
- Owned files: `tests/test_acceptance.py` (new), `DECISIONS.md`, `EVIDENCE.md`. Only this owner may touch `bootstrap.py` (the composition root), and only if an interface mismatch forces it.
- Spec and criteria: AC-01, AC-05 (second identical API scan), AC-06, AC-07, AC-08 (HTTP 504), AC-09, AC-10
- Acceptance:
  - end-to-end tests run through the real adapters with `httpx.MockTransport` behind `create_app`:
    - invalid input returns 422 with zero upstream requests;
    - OSV 503 returns HTTP 200, `partial`, `vulnerabilities: null` and one retryable `osv` failure, and a second scan calls upstream again;
    - a second identical complete scan reports `hit` for every package and makes zero new requests;
    - all sources down returns 503 `failed` with three attributed failures;
  - the deadline case uses gated fake sources behind `create_app`, so the test can count each source starting and being cancelled: it returns 504 `scan_timeout` and the sources observe cancellation;
  - the agent tool gives the same report shape for a valid manifest and rejects an absolute path, a hidden component, another filename and an escaping symlink;
  - the full gate is green: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src tests checks`, `uv run pytest`;
  - runtime evidence is collected against `dependency-fake-upstreams` and pasted into `EVIDENCE.md`.
- Focused check: `uv run pytest -m transport`, then the full gate.
- Dependencies: T1 to T5.
- Commit: `Add end-to-end acceptance tests`

## Merge order

1. Baseline (integrator): `git init`, commit the untouched starter, then commit this plan and the agreed answers to A1 to A6 in `DECISIONS.md`.
2. T4 cache. It has no dependencies and unblocks T5's coalescing contract test.
3. T1 PyPI.
4. T2 OSV.
5. T3 deps.dev. After this merge `test_source_adapters_translate_valid_responses` turns green.
6. T5 scanner. After this merge `-m orchestration` and the scanner-backed `-m transport` tests turn green.
7. T6 integration and evidence.

T1 to T4 each start on their own branch from the plan commit and do not touch
each other's files, so they can be worked in parallel. T5 branches from `main`
once T4 is merged, because its tests need the real cache. T6 branches from
`main` after T5. Only the merge is sequential: after each merge the integrator
checks the diff against the ticket's owned files and runs its focused check
before taking the next one.

## Acceptance-criteria coverage

| Criterion | Ticket(s) | Notes |
| --- | --- | --- |
| AC-01 validated coordinates | supplied, T6 | parser and API validation exist; T6 adds the "no upstream work" proof |
| AC-02 real source adapters | T1, T2, T3 | each adapter tests its own `invalid_response` path |
| AC-03 source concurrency | T5, T3 | three sources in T5; the two deps.dev calls in T3 |
| AC-04 package bound and order | T5 | |
| AC-05 cache and single-flight | T4, T5, T6 | storage in T4, policy in T5, API-level proof in T6 |
| AC-06 partial failure | T5, T6 | |
| AC-07 complete failure | T5, T6 | |
| AC-08 deadline and cancellation | T5, T6 | 504 mapping is supplied in `api.py` |
| AC-09 agent boundary | supplied, T6 | contract test covers only the `../` case |
| AC-10 engineering quality | T6 | |

The review round adds to these rows: T7 to AC-04, AC-05 and AC-08, T8 to AC-02,
and T9 to AC-05.

## Ambiguous contracts

Each of these had to be decided before code depended on it. The decisions are
recorded in `DECISIONS.md`.

### A1: scope of the package limit (T5)

§5 and AC-04 say "no more than the configured package count runs at once" but
do not say whether that is per `scan()` call or per scanner. Per call, two
simultaneous HTTP requests run 16 packages. Recommendation: one limit per
scanner instance, so it holds for the whole API process.

### A2: "cancels and awaits" and the supplied single-flight (T5)

§5 requires a cancelled scan to cancel and await its child tasks. The supplied
`SingleFlight._release` cancels the shared load when the last waiter leaves but
does not await it, so a cancelled scan can return a moment before the source
calls finish unwinding. One option is to accept and document this, since the
load is shared between scans. The other is to change `singleflight.py`, which
is outside the five seams and would need its own ticket. Recommendation: leave
the supplied code alone and record the behavior as a known risk.

### A3: gap between the cache check and joining a load (T5)

A caller that misses the cache just as a load finishes can start a second load.
The question is whether the load checks the cache again once it is inside the
flight. Recommendation: yes.

### A4: OSV pagination (T2)

The real API can return `next_page_token`, which the spec does not mention.
Ignoring it would report a truncated list as a successful answer. The options
are to follow pages up to a bound, to treat a token as `invalid_response`, or to
ignore it. Recommendation: follow pages up to a small bound.

### A5: deps.dev details (T3)

Three points are open. The spec does not say whether the adapter must check
that `versionKey` in both responses matches the requested coordinate, although
`VersionKey.coordinate()` is supplied. It does not say which failure is
reported when both calls fail. And versions may contain `+` or `!`, so name and
version may need percent-encoding in the path. Recommendation: verify the
coordinate, report the metadata call's failure first, and encode.

### A6: who produces `unexpected` (T5)

§7 lists the kind, but the supplied HTTP policy never raises it.
Recommendation: the scanner maps any exception from a source that is not a
`SourceRequestError` to `unexpected`, not retryable, with a detail that carries
only the exception type name.

## Overlapping ownership and other collisions

One contract test spans three tickets.
`test_source_adapters_translate_valid_responses` exercises PyPI, OSV and
deps.dev together, so none of T1 to T3 can make it pass alone, and
`uv run pytest -m sources` stays red until all three are merged. Each adapter
ticket therefore proves itself with its own test file.

Two `transport` contract tests are really scanner tests.
`test_api_maps_complete_and_failed_reports` and
`test_project_report_status_semantics` call the scanner, so `-m transport` is
red until T5 merges even though the transport code is supplied.

`tests/fakes.py` is shared by T4, T5 and T6. It is treated as read-only, and
ticket-specific helpers go in the ticket's own test file.

`DECISIONS.md` is needed by T2, T3 and T5. The integrator is its only writer,
and ticket owners hand over their decision text with their commit.

These files are frozen for all ticket owners: `ports.py`, `domain.py`,
`upstream_models.py`, `sources/__init__.py`, `bootstrap.py`, `pyproject.toml`.

## Boundary check

Does every ticket prove an acceptance criterion? Yes. In the coverage table
every criterion has at least one ticket, and every ticket has a runnable check.

Can people edit without colliding in the same files? Yes. T1 to T5 have one
production file and one new test file each, T6 has its test file and the two
documents, and the shared files above are read-only or have a single writer.

Are interfaces settled before dependent work begins? The `ports.py` protocols
and domain records are supplied and stable. A1 to A6 were the only open points
and are settled in step 1 of the merge order.

Is the merge order explicit and executable? Yes. It has seven steps, each with
a focused check.

## Splitting by group size

| Group size | Suggested assignment |
| --- | --- |
| 2 | A: T4 + T5; B: T1 + T2 + T3 + T6 |
| 3 | A: T1 + T2; B: T3 + T4; C: T5 + T6 |
| 4 | A: T1 + T2; B: T3; C: T4 + T6; D: T5 |
| 5 | one each for T1 to T5; the T4 owner also takes T6 |

Assignment used: every ticket has one named owner (see each ticket), and the
same person acts as integrator. Each ticket's code was still committed on its
own branch and merged separately in the order above. If the `ticket/*` branches
are not on the remote, each ticket commit is still reachable as the second
parent of its merge commit.

## Review round: T7 to T9

After T6 was merged, the merged code and the three documents were reviewed
against `SPEC.md` again, one area at a time: the adapters, the scanner with the
cache, and the documents. The review found no failing acceptance criterion. It
found one throughput problem, one place where the code did less than §5 asks,
loose validation in two adapters and in the cache constructor, and tests that
kept passing when the behavior they name was broken on purpose. The three
tickets below fix those. They touch different files, so they follow the same
rules as T1 to T6: own branch, one commit, focused check after the merge.

### T7: scanner review fixes

- Owner: Aimen El-Sayed
- Branch: `ticket/t7-scanner-review`
- Goal: hold a package slot only while a load works, and return from a cancelled scan only after its source calls have unwound.
- Owned files: `src/dependency_intelligence/service.py`, `tests/test_scanner.py`
- Spec and criteria: §5, AC-04, AC-05 (coalesced), AC-08
- Findings addressed:
  - a caller waiting on another caller's load held a slot, so two scans of one slow package could block an unrelated package at a limit of 2;
  - at a limit of 1, two simultaneous identical scans reported `miss` and `hit`, where AC-05 expects `miss` and `coalesced`;
  - a cancelled scan returned while the shared load's source calls were still cleaning up, although §5 says "cancels and awaits".
- Acceptance:
  - the slot is taken inside the shared load, after the cache re-check, and callers that wait or are served from the cache take none;
  - two simultaneous identical scans at a limit of 1 report `miss` and `coalesced` with one call per source;
  - a waiter whose cancellation cancels the load awaits that load before it re-raises, and `singleflight.py` stays unchanged;
  - cancelling a scan with packages still queued for a slot leaves the scanner usable.
- Focused check: `uv run pytest -m orchestration`
- Dependencies: Decisions 1 and 2 are revised first.
- Commit: `Hold package slots per load and await cancelled loads`

### T8: adapter review fixes

- Owner: Aimen El-Sayed
- Branch: `ticket/t8-adapter-review`
- Goal: stop free-text fields from passing through unchecked, and make the adapter tests fail when the documented behavior breaks.
- Owned files: `src/dependency_intelligence/sources/pypi.py`, `src/dependency_intelligence/sources/deps_dev.py`, `tests/test_source_pypi.py`, `tests/test_source_osv.py`, `tests/test_source_deps_dev.py`. This ticket has two production files. No other open ticket touches either of them.
- Spec and criteria: §4.1, §4.2, §4.3, AC-02
- Findings addressed:
  - PyPI `requires_python` of `""` or blanks was reported as a requirement, while `null` was reported as none;
  - a PyPI answer naming another package was accepted, although deps.dev answers are checked (Decision 6);
  - a deps.dev `publishedAt` that is not a timestamp was returned as data;
  - the OSV tests passed with a page limit of 5000, with a follow-up request that dropped the package, and with an empty page token treated as a real one.
- Acceptance:
  - PyPI returns `None` for an empty or blank `requires_python`, and `invalid_response` when `info.name` is present and is not the requested package after normalization;
  - deps.dev returns `invalid_response` for a `publishedAt` that does not parse as an ISO 8601 timestamp;
  - the OSV tests assert the full body of the follow-up request, that five pages succeed, that the sixth page is never requested, and that an empty token ends the result;
  - `sources/osv.py` is not changed.
- Focused check: `uv run pytest -m sources`
- Dependencies: Decision 7 is recorded first.
- Commit: `Validate free-text adapter fields and pin the OSV page limit`

### T9: cache review fixes

- Owner: Aimen El-Sayed
- Branch: `ticket/t9-cache-review`
- Goal: reject bounds the cache cannot honor, and pin the cache behavior the tests did not check.
- Owned files: `src/dependency_intelligence/cache.py`, `tests/test_cache.py`
- Spec and criteria: §6, AC-05 (expiry and eviction)
- Findings addressed:
  - `ttl_seconds=nan` or `inf` gave entries that never expire, and `max_entries=nan` gave an unbounded cache (reachable only by building the cache directly, since `Settings` validates its input);
  - the tests passed when a rewritten key was not moved to most recently used, when an expired entry was left in place by a read, and with a wall clock as the default.
- Acceptance:
  - the constructor raises `ValueError` for a TTL that is not finite and positive, and for a capacity that is not a positive integer;
  - tests cover the three behaviors above.
- Focused check: `uv run pytest -m cache`
- Dependencies: Decision 8 is recorded first.
- Commit: `Reject non-finite cache bounds and pin LRU and clock behavior`

### Merge order for the review round

8. Plan (integrator): commit this section and the revised and new decisions.
9. T7 scanner review.
10. T8 adapter review.
11. T9 cache review.
12. Integrator: run the full gate and the fixture scenarios again, then update `EVIDENCE.md`.

### What the review left alone

- `test_concurrent_writers_never_exceed_capacity` cannot fail if the cache lock is removed, because `put` never suspends and asyncio runs the writers one after another. The lock is kept as a guard for a later change that awaits inside the cache. No honest test for it exists today.
- An error raised by the cache port itself leaves `scan()` as an `ExceptionGroup`, and the API answers 500. The supplied cache does not raise, so this was not changed.
- Decision 4's second cache check cannot be reached with the supplied cache and single-flight (see the decision). It stays as a guard.

## Environment note (readiness)

The first readiness run failed on this machine. `uv` was not installed, and the
`.venv` shipped inside the lab zip had been built on another machine. Installing
`uv` and running `uv sync --locked --extra dev` rebuilt the environment, after
which `uv run python checks/readiness.py` reported READY. The readiness output
and harness versions are recorded in `EVIDENCE.md`.
