# Ticket plan — concurrent dependency intelligence

Derived from `SPEC.md` v1.0, `AGENTS.md`, the public interfaces under `src/`, and
`tests/test_contract.py`. No code was edited to produce this plan.

## Starting point

Supplied and not to be reworked: `domain.py`, `ports.py`, `errors.py`, `http.py`,
`upstream_models.py`, `advisories.py`, `singleflight.py`, `manifest.py`, `api.py`,
`agent_tool.py`, `tool_cli.py`, `reporting.py`, `bootstrap.py`, `fake_upstreams.py`.

Open seams (each raises `NotImplementedError` today):

| Seam | Interface it must satisfy |
| --- | --- |
| `sources/pypi.py` | `PackageMetadataSource.fetch_metadata` |
| `sources/osv.py` | `VulnerabilitySource.fetch_vulnerabilities` |
| `sources/deps_dev.py` | `SupplyChainSource.fetch_supply_chain` |
| `cache.py` | `AssessmentCache` (`get`, `put`) plus `size` |
| `service.py` | `DependencyScanner.scan` and `.assess` |

Of the 11 contract tests, 10 depend on a seam and fail on the starter; only
`test_agent_tool_rejects_parent_escape` and the 4 tests in
`tests/test_supplied.py` pass.

## Tickets

Every ticket owns exactly one production file and one new test file, so no two
tickets edit the same file. `tests/test_contract.py`, `tests/fakes.py`, `SPEC.md`
and `checks/readiness.py` are read-only for everyone.

### T1 — PyPI metadata adapter

- **Owner:** Aimen El-Sayed
- **Branch:** `ticket/t1-pypi`
- **Goal:** turn a PyPI JSON response into `PackageMetadata`.
- **Owned files:** `src/dependency_intelligence/sources/pypi.py`, `tests/test_source_pypi.py` (new)
- **Spec / criteria:** §4.1, AC-02 (PyPI part)
- **Acceptance:**
  - calls `GET {base}/pypi/{normalized-name}/json` through `JsonHttpClient.request_json` with `ServiceName.PYPI`;
  - validates with `parse_response(PyPIResponse, …)` and returns `info.version` and `info.requires_python`;
  - an absent `requires_python` gives `None`, not a failure;
  - a missing `info`, an empty version, or an unparseable version raises `SourceRequestError` with kind `invalid_response`, service `pypi`, not retryable;
  - failures raised by the HTTP policy (404, 503, timeout) pass through unchanged.
- **Focused check:** `uv run pytest tests/test_source_pypi.py`
- **Dependencies:** none.
- **Commit:** `Implement PyPI metadata adapter`

### T2 — OSV vulnerability adapter

- **Owner:** Aimen El-Sayed
- **Branch:** `ticket/t2-osv`
- **Goal:** turn an OSV query response into a merged tuple of `Vulnerability`.
- **Owned files:** `src/dependency_intelligence/sources/osv.py`, `tests/test_source_osv.py` (new)
- **Spec / criteria:** §4.2, AC-02 (OSV part)
- **Acceptance:**
  - calls `POST {base}/v1/query` with `{"package": {"name": …, "ecosystem": "PyPI"}, "version": …}`;
  - an omitted `vulns` field returns `()` — a successful empty answer;
  - records are passed through the supplied `merge_advisories`, so transitive alias chains collapse to one advisory that keeps every alias and an available summary;
  - a wrongly typed `vulns` or an entry without `id` raises `invalid_response` attributed to `osv`.
- **Focused check:** `uv run pytest tests/test_source_osv.py`
- **Dependencies:** none. Needs ambiguity A4 settled first.
- **Commit:** `Implement OSV vulnerability adapter`

### T3 — deps.dev supply-chain adapter

- **Owner:** Aimen El-Sayed
- **Branch:** `ticket/t3-deps-dev`
- **Goal:** combine version metadata and the dependency graph into `SupplyChainInformation`.
- **Owned files:** `src/dependency_intelligence/sources/deps_dev.py`, `tests/test_source_deps_dev.py` (new)
- **Spec / criteria:** §4.3, AC-02 (deps.dev part), AC-03 (second sentence)
- **Acceptance:**
  - calls `GET {base}/v3/systems/PYPI/packages/{name}/versions/{version}` and the same path with `:dependencies`;
  - both requests are started before either is allowed to finish;
  - returns licenses as a tuple, `publishedAt` when present, and the count of nodes with relation `DIRECT`;
  - missing `licenses` gives `()`; a graph with no `SELF` root, two roots, a graph `error`, or node `errors` raises `invalid_response` attributed to `deps.dev`;
  - when one request fails the other is cancelled and one `SourceRequestError` is raised (never an `ExceptionGroup`).
- **Focused check:** `uv run pytest tests/test_source_deps_dev.py tests/test_contract.py::test_deps_dev_requests_start_concurrently`
- **Dependencies:** none. Needs ambiguity A5 settled first.
- **Commit:** `Implement deps.dev supply-chain adapter`

### T4 — TTL/LRU cache

- **Owner:** Aimen El-Sayed
- **Branch:** `ticket/t4-cache`
- **Goal:** a concurrency-safe, process-local cache with fixed expiry and LRU eviction.
- **Owned files:** `src/dependency_intelligence/cache.py`, `tests/test_cache.py` (new)
- **Spec / criteria:** §6, AC-05 (expiry and eviction)
- **Acceptance:**
  - expiry is fixed at insertion from the injected monotonic clock; a read does not extend it;
  - an entry is gone once `clock() >= inserted + ttl` (the contract test advances by exactly the TTL and expects a miss);
  - a read marks the entry most recently used; exceeding `max_entries` evicts the least recently used;
  - `size()` counts live entries after dropping expired ones;
  - the cache stores whatever it is given — the "complete only" rule belongs to T5.
- **Focused check:** `uv run pytest -m cache`
- **Dependencies:** none.
- **Commit:** `Implement TTL and LRU assessment cache`

### T5 — Scanner orchestration

- **Owner:** Aimen El-Sayed
- **Branch:** `ticket/t5-scanner`
- **Goal:** concurrent per-package source aggregation, single-flight, bounded package concurrency, cancellation.
- **Owned files:** `src/dependency_intelligence/service.py`, `tests/test_scanner.py` (new)
- **Spec / criteria:** §5, §6 ("cache only complete assessments"), §7, AC-03 (first sentence), AC-04, AC-05 (hit / miss / coalesced), AC-06, AC-07, AC-08 (cancellation)
- **Acceptance:**
  - `assess` starts all three source calls before any finishes;
  - each source outcome is either data or one `SourceFailure`; one failed source yields an assessment with `None` for that field plus the failure; three failed sources yield `assessment=None` (required for `ProjectScanReport.status` to become `failed`);
  - failures are listed in a fixed order: pypi, osv, deps.dev;
  - only complete assessments are written to the cache; a partial result re-calls its sources on the next scan;
  - cache hit → `hit`; the caller that started a load → `miss`; callers that joined it → `coalesced`; five simultaneous identical misses cause one call per source;
  - `scan` never runs more than `max_concurrent_packages` at once and returns results in input order;
  - cancelling a scan cancels and awaits its per-package tasks; cancelling one of several waiters leaves the shared load running; cancelling the last waiter cancels the source calls.
- **Focused check:** `uv run pytest -m orchestration`
- **Dependencies:** `ports.py` and `singleflight.py` only (both supplied and stable). One contract test, `test_complete_result_is_cached_and_identical_misses_coalesce`, builds a real `AsyncTTLCache`, so T5 merges after T4. Needs ambiguities A1, A2, A3, A6 settled first.
- **Commit:** `Implement concurrent dependency scanner`

### T6 — Integration, acceptance tests and evidence

- **Owner:** Aimen El-Sayed (also the integrator)
- **Branch:** `ticket/t6-acceptance`
- **Goal:** prove the merged system against the acceptance criteria that no single ticket can show alone.
- **Owned files:** `tests/test_acceptance.py` (new), `DECISIONS.md`, `EVIDENCE.md`. `bootstrap.py` (composition root) may be touched only by this owner, and only if an interface mismatch forces it.
- **Spec / criteria:** AC-01, AC-05 (second identical API scan), AC-06, AC-07, AC-08 (HTTP 504), AC-09, AC-10
- **Acceptance:**
  - end-to-end tests through the real adapters with `httpx.MockTransport` behind `create_app`: invalid input → 422 with zero upstream requests; OSV 503 → HTTP 200, `partial`, `vulnerabilities: null`, one retryable `osv` failure, and a second scan calls upstream again; second identical complete scan → all `hit`, zero new requests; all sources down → 503 `failed` with three attributed failures; deadline → 504 `scan_timeout` with source cancellation observed;
  - agent tool: valid manifest gives the same report shape; absolute path, hidden component, other filename and escaping symlink are rejected;
  - full gate green: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src tests checks`, `uv run pytest`;
  - runtime evidence collected against `dependency-fake-upstreams` and pasted into `EVIDENCE.md`.
- **Focused check:** `uv run pytest -m transport`, then the full gate.
- **Dependencies:** T1–T5.
- **Commit:** `Add acceptance tests and verification evidence`

## Merge order

1. **Baseline** (integrator): `git init`, commit the untouched starter, commit the agreed answers to A1–A6 in `DECISIONS.md`. The folder is not a Git repository yet.
2. **T4** cache — no dependencies; unblocks T5's coalescing contract test.
3. **T1** PyPI
4. **T2** OSV
5. **T3** deps.dev — after this, `test_source_adapters_translate_valid_responses` turns green.
6. **T5** scanner — after this, `-m orchestration` and the scanner-backed `-m transport` tests turn green.
7. **T6** integration and evidence.

T1–T4 each start on their own branch from the plan commit and do not touch each
other's files, so they can be worked in parallel. T5 branches from `main` once T4
is merged, because its tests need the real cache. T6 branches from `main` after
T5. Only the merge is sequential: after each merge the integrator checks the
diff against the ticket's owned files and runs its focused check before taking
the next one.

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

## Ambiguous contracts — decide before code depends on them

- **A1 — scope of the package limit (T5).** §5 and AC-04 say "no more than the configured package count runs at once" but not whether that is per `scan()` call or per scanner. Per call, two simultaneous HTTP requests run 16 packages. Recommendation: one limit per scanner instance, so it holds for the whole API process.
- **A2 — "cancels and awaits" versus the supplied single-flight (T5).** §5 requires a cancelled scan to cancel *and await* its child tasks. The supplied `SingleFlight._release` cancels the shared load when the last waiter leaves but does not await it, so a cancelled scan can return a moment before the source calls finish unwinding. Options: accept and document it (the load is shared, not a child of one scan), or change `singleflight.py`, which is outside the five seams and would need its own ticket. Recommendation: do not change supplied code; record it as a known risk.
- **A3 — gap between the cache check and joining a load (T5).** A caller that misses the cache just as a load finishes can start a second load. Decide whether the load re-checks the cache once it is inside the flight. Recommendation: yes.
- **A4 — OSV pagination (T2).** The real API can return `next_page_token`; the spec does not mention it. Ignoring it would report a truncated list as a successful answer. Options: follow pages up to a bound, treat a token as `invalid_response`, or ignore it. Recommendation: follow pages up to a small bound.
- **A5 — deps.dev details (T3).** (a) Must the adapter check that `versionKey` in both responses matches the requested coordinate? `VersionKey.coordinate()` is supplied but the spec is silent. (b) Which failure is reported when both calls fail? (c) Versions may contain `+` or `!`; are name and version percent-encoded in the path? Recommendation: verify, report the metadata call's failure first, encode.
- **A6 — who produces `unexpected` (T5).** §7 lists the kind, but the supplied HTTP policy never raises it. Recommendation: the scanner maps any non-`SourceRequestError` exception from a source to `unexpected`, not retryable, with a detail that carries only the exception type name.

## Overlapping ownership and other collisions

- **One contract test spans three tickets.** `test_source_adapters_translate_valid_responses` exercises PyPI, OSV and deps.dev together, so none of T1–T3 can make it pass alone and `uv run pytest -m sources` stays red until all three are merged. Each adapter ticket therefore proves itself with its own test file.
- **Two `transport` contract tests are really scanner tests.** `test_api_maps_complete_and_failed_reports` and `test_project_report_status_semantics` call the scanner, so `-m transport` is red until T5 merges even though the transport code is supplied.
- **`tests/fakes.py` is shared by T4, T5 and T6.** Treat it as read-only; ticket-specific helpers go in the ticket's own test file.
- **`DECISIONS.md` is needed by T2, T3 and T5.** One writer only (the integrator); ticket owners hand over their decision text with their commit.
- **Frozen for all ticket owners:** `ports.py`, `domain.py`, `upstream_models.py`, `sources/__init__.py`, `bootstrap.py`, `pyproject.toml`.

## Boundary check

- **Does every ticket prove an acceptance criterion?** Yes — see the coverage table; every AC has at least one ticket and every ticket has a runnable check.
- **Can people edit without colliding in the same files?** Yes — one production file and one new test file per ticket; the shared files above are read-only or single-writer.
- **Are interfaces settled before dependent work begins?** The `ports.py` protocols and domain records are supplied and stable. A1–A6 are the only open points and are settled in step 1 of the merge order.
- **Is the merge order explicit and executable?** Yes — seven steps, each with a focused check.

## Splitting by group size

| Group size | Suggested assignment |
| --- | --- |
| 2 | A: T4 + T5 · B: T1 + T2 + T3 + T6 |
| 3 | A: T1 + T2 · B: T3 + T4 · C: T5 + T6 |
| 4 | A: T1 + T2 · B: T3 · C: T4 + T6 · D: T5 |
| 5 | one each for T1–T5; the T4 owner also takes T6 |

Assignment used: every ticket has one named owner (see each ticket), and the
same person acts as integrator. Each ticket was still built on its own branch
and merged separately in the order above.

## Environment note (readiness)

The first readiness run failed on this machine: `uv` was not installed and the
`.venv` shipped inside the lab zip had been built on another machine. Installing
`uv` and running `uv sync --locked --extra dev` rebuilt the environment, after
which `uv run python checks/readiness.py` reported READY. The readiness output
and harness versions are recorded in `EVIDENCE.md`.
