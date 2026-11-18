# Verification evidence and acceptance decision

Environment: macOS arm64, Python 3.12.15, uv 0.13.9, with dependencies installed
by `uv sync --locked --extra dev`. Runtime evidence was collected against
`uv run dependency-fake-upstreams` (port 8090) and `uv run dependency-api`
(port 8000), started with the three base URLs pointing at the fixtures.

## Readiness and harness

```text
$ uv run python checks/readiness.py
PASS: Python 3.12.15
PASS: imports fastapi=0.156.1 httpx=0.28.1 pydantic=2.14.1
PASS: parsed 2 exact sample dependencies
READY: the implementation starter may still have expected failing tests

$ claude --version
2.1.312 (Claude Code)
```

The first readiness run failed because `uv` was missing and the `.venv` shipped
in the lab zip had been built on another machine. Installing `uv` and running
`uv sync --locked --extra dev` fixed it. The untouched starter then gave
`10 failed, 5 passed`, which matches the README.

One harness was used for the whole lab: Claude Code, a commercial harness under
a personal subscription, which `HANDOUT.md` permits. Aider and Pi were not used,
and the FH Lion API was not configured because no Lion API key was available.
No harness was switched during the lab.

## Quality gate

| Command | Exit | Concise result |
| --- | ---: | --- |
| `uv run ruff check .` | 0 | All checks passed! |
| `uv run ruff format --check .` | 0 | 39 files already formatted |
| `uv run mypy src tests checks` | 0 | Success: no issues found in 32 source files |
| `uv run pytest` | 0 | 87 passed in 0.69s |

The same four commands, and each marker group on its own, also pass on a fresh
clone of the repository after `uv sync --locked --extra dev`.

## Concurrency evidence

Command or test:

```bash
curl -s -X POST http://127.0.0.1:8090/_admin/reset
curl -s -o /dev/null -w "http=%{http_code} time=%{time_total}s\n" \
  -X POST http://127.0.0.1:8000/v1/scans -H 'Content-Type: application/json' \
  -d '{"dependencies":[{"name":"slow-a","version":"1.0"},{"name":"slow-b","version":"1.0"},{"name":"slow-c","version":"1.0"}]}'
curl -s http://127.0.0.1:8090/_admin/calls
```

Start-order tests: `test_three_sources_start_concurrently`,
`test_deps_dev_requests_start_concurrently`, `test_package_limit_and_order_are_preserved`
(contract) and `tests/test_scanner.py::test_package_limit_is_never_exceeded_and_is_actually_used`.

Observed timing/start-order evidence:

```text
http=200 time=2.043289s
status complete, order ['slow-a', 'slow-b', 'slow-c']
{"pypi":3,"osv":3,"deps":3,"deps_graph":3}
```

Every `slow-*` fixture call sleeps 2 seconds. The scan made 12 upstream calls
(24 seconds of upstream waiting) and returned in 2.04 seconds.

Why this proves overlap rather than only fast execution:

The fixture delay is fixed at 2 seconds per call, so no call can finish early.
A total of 2.04 s is only possible if all three packages, all three sources per
package, and both deps.dev requests were waiting at the same time. Running the
sources in sequence would take at least 6 s, running the packages in sequence at
least 6 s, and running the two deps.dev requests in sequence at least 4 s.

The start-order tests show the same thing without timing. Each source is held
behind a gate that opens only after all expected calls have started, so the
test cannot pass unless the calls overlap.

## Cache evidence

Run the same API request twice, then inspect `GET http://127.0.0.1:8090/_admin/calls`.
Request: `fastapi==0.115.0` and `jinja2==2.4.1`, after `POST /_admin/reset`.

First response cache state:

```text
http=200 status=complete  fastapi: miss  jinja2: miss
summary: total 2, vulnerable 1, outdated 2, failures 0
```

Second response cache state:

```text
http=200 status=complete  fastapi: hit  jinja2: hit
```

Upstream counters before/after the second request:

```text
before: {"pypi":2,"osv":2,"deps":2,"deps_graph":2}
after:  {"pypi":2,"osv":2,"deps":2,"deps_graph":2}
```

The counters did not move, so the second scan made no upstream call.

## Partial-failure evidence

Scan `unavailable-osv-demo==1.0.0` against the fixtures. Response: HTTP 200,
`"status": "partial"`.

Successful fields retained:

```text
latest_version "2.0.0", requires_python ">=3.10", update_status "outdated",
licenses ["MIT"], direct_dependency_count 1, published_at "2024-09-17T19:18:10Z"
```

Attributed failure:

```json
{
  "dependency": "unavailable-osv-demo==1.0.0",
  "service": "osv",
  "kind": "unavailable",
  "retryable": true,
  "detail": "service returned HTTP 503",
  "status_code": 503
}
```

The same response had `"vulnerabilities": null`, `"complete": false` and
`"cache_status": "miss"`. The partial result was not cached. A second identical
scan again reported `miss`, and the counters went from
`{"pypi":1,"osv":2,"deps":1,"deps_graph":1}` to
`{"pypi":2,"osv":4,"deps":2,"deps_graph":2}`. OSV counts twice per scan because
the supplied HTTP policy retries a 503 once.

For comparison, a total failure: `missing-demo==1.0.0` returned HTTP 503 and
`"status": "failed"`, with three failures attributed to pypi, osv and deps.dev
(each `not_found`, status 404).

Why `vulnerabilities: null` is different from `vulnerabilities: []`:

`[]` means OSV answered and reported no advisories for this exact version.
`null` means OSV did not answer, so nothing is known about the package's
advisories. Reporting `[]` here would present an outage as a clean result. With
`null` and the attributed failure, the reader knows to retry before trusting the
package. For the same reason `vulnerable_dependencies` is 0 in this report, and
that number is not a safety claim.

## Agent-tool boundary evidence

Attempt `../requirements.lock` through the tool adapter.

```bash
uv run dependency-agent-tool --workspace sample-project --manifest ../requirements.lock
```

Observed result:

```json
{
  "status": "invalid_manifest_path",
  "message": "hidden and parent path components are not allowed"
}
```

The process exit code was 2. The valid path (`--manifest requirements.lock`)
returned `complete` with the same report shape as the API.

Boundary being enforced:

The tool only reads a file named `requirements.lock` that resolves to a regular
file inside the workspace root. It rejects the parent component before any file
is opened and before the scanner is called.
`tests/test_acceptance.py::test_ac09_tool_rejects_paths_outside_the_allowed_boundary`
covers the other routes out: an absolute path, a nested `..`, a hidden
directory, another filename, and a symlink that leaves the workspace.

## Integration log

Every ticket was built on its own branch and merged into `main` with a merge
commit, one at a time, in the order fixed in `TICKETS.md`. Before each merge the
diff was compared with the ticket's owned files. After it, the ticket's focused
check was run on `main`.

| Step | Merge commit | Files changed by the merge | Focused check on `main` | Result |
| --- | --- | --- | --- | --- |
| T4 cache | `fb8210c` | `cache.py`, `tests/test_cache.py` | `uv run pytest -m cache` | exit 0, 7 passed |
| T1 PyPI | `5c2babd` | `sources/pypi.py`, `tests/test_source_pypi.py` | `uv run pytest tests/test_source_pypi.py` | exit 0, 10 passed |
| T2 OSV | `4a58ae4` | `sources/osv.py`, `tests/test_source_osv.py` | `uv run pytest tests/test_source_osv.py` | exit 0, 12 passed |
| T3 deps.dev | `cd34544` | `sources/deps_dev.py`, `tests/test_source_deps_dev.py` | `uv run pytest -m sources` | exit 0, 41 passed |
| T5 scanner | `b7537b4` | `service.py`, `tests/test_scanner.py` | `uv run pytest -m orchestration` | exit 0, 18 passed |
| T6 acceptance | `c90e2a8` | `tests/test_acceptance.py` | `uv run pytest -m transport` | exit 0, 17 passed |

No merge touched a file outside its ticket's ownership, and none needed conflict
resolution. T1 to T4 branched from the plan commit `3c4186b`. T5 branched from
`main` after the T4 merge because its tests use the real cache, and T6 branched
after the T5 merge. `-m sources` could only turn fully green at the T3 merge,
because one contract test exercises all three adapters together.

## Specification trace

| Acceptance criterion | Implementing commit(s) | Test or runtime evidence |
| --- | --- | --- |
| AC-01 | `8970f5d` (supplied), `6885af8` | `test_coordinate_and_manifest_validation`; `test_ac01_invalid_input_is_rejected_before_upstream_work` (422, zero upstream calls); `test_ac09_tool_reports_unsupported_manifest_syntax` |
| AC-02 | `49ba327`, `427cbbc`, `f927532` | `test_source_adapters_translate_valid_responses`; `tests/test_source_pypi.py`, `test_source_osv.py`, `test_source_deps_dev.py` (`invalid_response` cases per source) |
| AC-03 | `9164d65`, `f927532` | `test_three_sources_start_concurrently`; `test_deps_dev_requests_start_concurrently`; 2.04 s slow-package run above |
| AC-04 | `9164d65` | `test_package_limit_and_order_are_preserved`; `test_package_limit_is_never_exceeded_and_is_actually_used`; `test_package_limit_holds_across_simultaneous_scans`; `test_order_follows_the_request_not_completion` |
| AC-05 | `489d836`, `9164d65`, `6885af8` | `test_cache_expires_and_evicts_lru`; `test_complete_result_is_cached_and_identical_misses_coalesce`; `test_expired_entry_reloads`; `test_evicted_entry_reloads`; `test_ac05_second_identical_scan_is_served_from_cache`; cache run above |
| AC-06 | `9164d65`, `6885af8` | `test_partial_result_is_attributed_and_not_cached`; `test_ac06_osv_outage_gives_an_uncached_partial_report`; partial-failure run above |
| AC-07 | `9164d65`, `6885af8` | `test_api_maps_complete_and_failed_reports`; `test_ac07_total_outage_returns_503_with_every_failure_attributed`; `missing-demo` run above |
| AC-08 | `9164d65`, `6885af8` | `test_cancelling_final_waiter_cancels_sources`; `test_cancelling_a_scan_cancels_every_running_source_call`; `test_ac08_deadline_returns_504_and_cancels_the_sources` |
| AC-09 | `8970f5d` (supplied), `6885af8` | `test_agent_tool_rejects_parent_escape`; `test_ac09_tool_report_has_the_same_shape_as_the_api`; `test_ac09_tool_rejects_paths_outside_the_allowed_boundary`; tool run above |
| AC-10 | all ticket commits and merges | quality gate table above; one production file per ticket (adapters, cache, scanner), no supplied module changed |

## Human acceptance decision

- Decision: accept with stated limitation.
- Evidence supporting the decision: All ten acceptance criteria trace to a commit and to a deterministic test or a fixture run. The quality gate exits 0 on all four commands. The four runtime scenarios (overlap, cache reuse, partial failure, boundary rejection) behaved as specified. `SPEC.md`, `tests/test_contract.py` and `checks/readiness.py` are unchanged from the starter.
- Unresolved production risk: When the last waiter of a shared load is cancelled, the supplied single-flight cancels the load without awaiting it, so an HTTP 504 can be sent a few event-loop steps before the source calls finish closing (Decision 2). There are two smaller risks. The default limits allow 8 packages × 4 requests = 32 simultaneous requests against a pool of 24 connections, so waiting for a free connection can surface as an upstream `timeout`. The package limit is also shared by all requests, so one large scan can push another towards its deadline (Decision 1).
- Why passing tests alone are or are not sufficient here: They are not sufficient. The public contract tests leave required behavior unchecked: invalid responses per source, API-level cache reuse, the 504 path, and every boundary case except `../`. A suite could pass with those wrong. Acceptance here rests on the trace from each criterion to specific evidence, on the fixture runs that exercise the real HTTP path, and on the recorded decisions for the six points the specification left open. The evidence does not show behavior against the live services, which were deliberately not called.
