# Verification evidence and acceptance decision

Environment: macOS arm64, Python 3.12.15, uv 0.13.9, with dependencies installed
by `uv sync --locked --extra dev`. Runtime evidence was collected against
`uv run dependency-fake-upstreams` (port 8090) and `uv run dependency-api`
(port 8000), started with the three base URLs pointing at the fixtures. All
outputs below were taken again after the review round, on merge commit
`18375de`.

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
`10 failed, 5 passed`. The README gives no numbers, but it does say the starter
is expected to have failing acceptance tests.

One harness was used for the whole lab: Claude Code, a commercial harness under
a personal subscription, which `HANDOUT.md` permits. While the lab was
implemented, Aider and Pi were not installed on this machine and no Lion API
key was available, so the FH Lion API from the course setup guides was not
configured. No harness was switched during the lab. The review round ran in the
same harness, with three read-only review passes working in parallel on the
adapters, the scanner with the cache, and the documents.

After the repository was finished, the Aider setup guide was followed as far as
this network allows. Aider is installed and a personal Lion key is saved outside
the repository, but the Lion server could not be reached:

```text
$ aider --version
aider 0.86.2

$ curl --fail-with-body --silent --show-error "$OPENAI_BASE_URL/models" -H "Authorization: Bearer $LION_API_KEY"
curl: (6) Could not resolve host: lion.aida.cs.technikum-wien.at
```

`www.technikum-wien.at` resolves from the same network, so the Lion host is
probably visible only inside the FH network, and no VPN is set up on this
machine. Following the README, this is recorded as an environment failure. The
chat check and the `greet.py` edit from the guide were not run, Aider wrote no
code in this repository, and Pi is not installed.

A separate run with Aider and a local Ollama model was made after acceptance,
to see what the course's own harness setup produces on this machine. It started
from the untouched starter `8970f5d` on the branch `ollama/aider-run` and is not
merged into `main`. Each of the five seams got one first attempt and up to two
more rounds in which the mypy, ruff and pytest output was given back to the
model. The prompts were written and the runs started from the Claude Code
session. The code on that branch is Aider's output, unedited.

```text
aider 0.86.2, ollama 0.40.18, model qwen2.5-coder:7b, edit format whole

T4 cache      still failing after 3 rounds (calls OrderedDict.peekitem, which does not exist)
T1 PyPI       still failing after 3 rounds (tests pass, lint error left)
T2 OSV        passed after 2 rounds
T3 deps.dev   still failing after 3 rounds (tests pass, lint error left)
T5 scanner    still failing after 3 rounds (changed the signature of assess())

uv run pytest   7 failed, 8 passed   (starter: 10 failed, 5 passed)
uv run mypy     Found 8 errors in 2 files
```

`qwen2.5-coder:14b` was tried first. On 16 GB of memory its first request timed
out after 600 seconds, so the 7b model was used. The result does not pass the
quality gate, so `main` keeps the implementation described in the rest of this
file.

## Quality gate

| Command | Exit | Concise result |
| --- | ---: | --- |
| `uv run ruff check .` | 0 | All checks passed! |
| `uv run ruff format --check .` | 0 | 39 files already formatted |
| `uv run mypy src tests checks` | 0 | Success: no issues found in 32 source files |
| `uv run pytest` | 0 | 111 passed in 0.72s |

Each marker group also passes on its own: `sources` 51, `cache` 17,
`orchestration` 22, `transport` 17. Ten full runs in a row gave 111 passed each
time. The four commands also pass on a fresh clone of the repository after
`uv sync --locked --extra dev`.

## Concurrency evidence

Command or test:

```bash
curl -s -X POST http://127.0.0.1:8090/_admin/reset
curl -s -o scan.json -w "http=%{http_code} time=%{time_total}s\n" \
  -X POST http://127.0.0.1:8000/v1/scans -H 'Content-Type: application/json' \
  -d '{"dependencies":[{"name":"slow-a","version":"1.0"},{"name":"slow-b","version":"1.0"},{"name":"slow-c","version":"1.0"}]}'
python3 -c "import json; r = json.load(open('scan.json')); print(r['status'], [(d['name'], d['cache_status']) for d in r['dependencies']])"
curl -s http://127.0.0.1:8090/_admin/calls
```

Tests: `test_three_sources_start_concurrently`,
`test_deps_dev_requests_start_concurrently` and
`test_package_limit_and_order_are_preserved` (contract), plus
`tests/test_scanner.py::test_package_limit_is_never_exceeded_and_is_actually_used`.

Observed timing/start-order evidence:

```text
http=200 time=2.039019s
complete [('slow-a', 'miss'), ('slow-b', 'miss'), ('slow-c', 'miss')]
{"pypi":3,"osv":3,"deps":3,"deps_graph":3}
```

Every `slow-*` fixture call sleeps 2 seconds. The scan made 12 upstream calls
(24 seconds of upstream waiting) and returned in 2.04 seconds, with the packages
in the requested order.

Why this proves overlap rather than only fast execution:

The fixture delay is fixed at 2 seconds per call, so no call can finish early.
A total of 2.04 s is only possible if all three packages, all three sources per
package, and both deps.dev requests were waiting at the same time. Running the
sources in sequence would take at least 6 s, running the packages in sequence at
least 6 s, and running the two deps.dev requests in sequence at least 4 s.

The three contract tests show the same thing without timing. They hold every
call behind a gate that opens only after all expected calls have started, so
they cannot pass unless the calls overlap. The scanner test has no gate. It
records the highest number of calls in flight at one moment and expects exactly
the configured limit of 3 for 12 packages.

A second run shows single-flight. Two identical requests for `slow-d==1.0` were
sent at the same moment (two `curl` processes started in the background):

```text
http=200 time=2.011219s
http=200 time=2.011199s
complete [('slow-d', 'miss')]
complete [('slow-d', 'coalesced')]
{"pypi":1,"osv":1,"deps":1,"deps_graph":1}
```

Both requests returned after one 2-second load, and each upstream endpoint was
called once.

## Cache evidence

Run the same API request twice, then inspect `GET http://127.0.0.1:8090/_admin/calls`.
Request: `fastapi==0.115.0` and `jinja2==2.4.1`, after `POST /_admin/reset`.

First response cache state:

```text
http=200 time=0.009739s
complete [('fastapi', 'miss'), ('jinja2', 'miss')]
summary {"total_dependencies": 2, "vulnerable_dependencies": 1, "outdated_dependencies": 2, "failure_count": 0}
```

Second response cache state:

```text
http=200 time=0.000735s
complete [('fastapi', 'hit'), ('jinja2', 'hit')]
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
exited 0 and returned `complete` for `fastapi` and `jinja2`, with the same
top-level keys and the same per-dependency keys as the API response.

Boundary being enforced:

The tool only reads a file named `requirements.lock` that resolves to a regular
file inside the workspace root. It rejects the parent component before any file
is opened and before the scanner is called.
`tests/test_acceptance.py::test_ac09_tool_rejects_paths_outside_the_allowed_boundary`
covers the other routes out: an absolute path, a nested `..`, a hidden
directory, another filename, and a symlink that leaves the workspace.

## Integration log

Each ticket's code was committed on its own branch and merged into `main` with
a merge commit, one at a time, in the order fixed in `TICKETS.md`. The table
gives the ticket's focused check and the full suite at each merge commit.

| Step | Merge commit | Files changed by the merge | Focused check | Result | Full suite at this merge |
| --- | --- | --- | --- | --- | --- |
| T4 cache | `fb8210c` | `cache.py`, `tests/test_cache.py` | `uv run pytest -m cache` | 7 passed | 9 failed, 12 passed |
| T1 PyPI | `5c2babd` | `sources/pypi.py`, `tests/test_source_pypi.py` | `uv run pytest tests/test_source_pypi.py` | 10 passed | 9 failed, 22 passed |
| T2 OSV | `4a58ae4` | `sources/osv.py`, `tests/test_source_osv.py` | `uv run pytest tests/test_source_osv.py` | 12 passed | 9 failed, 34 passed |
| T3 deps.dev | `cd34544` | `sources/deps_dev.py`, `tests/test_source_deps_dev.py` | `uv run pytest tests/test_source_deps_dev.py tests/test_contract.py::test_deps_dev_requests_start_concurrently` | 18 passed | 7 failed, 53 passed |
| T5 scanner | `b7537b4` | `service.py`, `tests/test_scanner.py` | `uv run pytest -m orchestration` | 18 passed | 73 passed |
| T6 acceptance | `c90e2a8` | `tests/test_acceptance.py` | `uv run pytest -m transport` | 17 passed | 87 passed |
| T7 scanner review | `e8a5d1f` | `service.py`, `tests/test_scanner.py` | `uv run pytest -m orchestration` | 22 passed | 91 passed |
| T8 adapter review | `a882bb5` | `sources/pypi.py`, `sources/deps_dev.py`, `tests/test_source_pypi.py`, `tests/test_source_osv.py`, `tests/test_source_deps_dev.py` | `uv run pytest -m sources` | 51 passed | 101 passed |
| T9 cache review | `18375de` | `cache.py`, `tests/test_cache.py` | `uv run pytest -m cache` | 17 passed | 111 passed |

How these numbers were obtained: T1 to T6 were committed and merged in one
sitting, so their commit times are seconds apart and do not show a check between
merges. During the review round every merge commit was exported with
`git archive` and its focused check and the full suite were run on that export.
The numbers above come from those runs. The same was done for T7 to T9.

No merge touched a file outside its ticket's ownership, and none needed conflict
resolution. T1 to T4 branched from the plan commit `3c4186b`. T5 branched from
`main` after the T4 merge because its tests use the real cache, and T6 branched
after the T5 merge. `uv run pytest -m sources` turned fully green (41 passed) at
the T3 merge, because one contract test exercises all three adapters together.
T7 branched from the review plan commit `2cc3852`, T8 from `main` after the T7
merge, and T9 after the T8 merge.

Three things were committed straight to `main` by the integrator and not through
a ticket branch: the wording pass on `TICKETS.md` and `DECISIONS.md` (`a54c853`),
the first version of this file (`f50c77e`), and the review plan with the revised
decisions (`2cc3852`).

## Review round

After the T6 merge the code and the documents were checked against `SPEC.md`
once more. No acceptance criterion was failing. The review still changed code,
tests and documents:

| Finding | Where | What was done |
| --- | --- | --- |
| A caller waiting on another caller's load held a package slot. At a limit of 2, two scans of one slow package blocked an unrelated package. At a limit of 1, two identical scans reported `miss` and `hit`. | `service.py` | T7: the slot is taken inside the shared load. Decision 1 revised. |
| A cancelled scan returned while the shared load's source calls were still cleaning up. §5 says "cancels and awaits". | `service.py` | T7: the waiter that caused the cancellation awaits the load. Decision 2 revised from "accept" to "fix in the scanner". |
| PyPI `requires_python` of `""` was reported as a requirement, a PyPI answer for another package was accepted, and any string was accepted as deps.dev's `publishedAt`. | `sources/pypi.py`, `sources/deps_dev.py` | T8, Decision 7. |
| The cache accepted `nan` and `inf` as bounds. | `cache.py` | T9, Decision 8. |
| Tests passed with the behavior broken: an OSV page limit of 5000, a follow-up OSV request without the package, a rewritten cache key not moved to most recently used, a wall clock as the cache default. | `tests/` | T8 and T9 added tests. Each of these four breakages was made again by hand after the tests were added, and each one now fails a test. So does treating an empty OSV page token as a real one. |
| Decision 6 called the reported deps.dev failure deterministic. It depends on which of the two requests fails first. | `DECISIONS.md` | Wording corrected, code unchanged. |
| The T3 row of the integration log quoted `-m sources`, which is not T3's focused check. The concurrency section quoted a response line that its `curl -o /dev/null` command could not print. The log said checks ran "after each merge", which the commit times cannot show. | this file | Corrected above. |

The three new scanner tests (slot not held by a waiter, coalescing at a limit of
1, return after unwinding) fail on the scanner as it was at `c90e2a8` and pass
on `e8a5d1f`.

## Specification trace

| Acceptance criterion | Implementing commit(s) | Test or runtime evidence |
| --- | --- | --- |
| AC-01 | `8970f5d` (supplied), `6885af8` | `test_coordinate_and_manifest_validation`; `test_ac01_invalid_input_is_rejected_before_upstream_work` (422, zero upstream calls); `test_ac09_tool_reports_unsupported_manifest_syntax` |
| AC-02 | `49ba327`, `427cbbc`, `f927532`, `3802a51` | `test_source_adapters_translate_valid_responses`; `tests/test_source_pypi.py`, `test_source_osv.py`, `test_source_deps_dev.py` (`invalid_response` cases per source) |
| AC-03 | `9164d65`, `f927532` | `test_three_sources_start_concurrently`; `test_deps_dev_requests_start_concurrently`; 2.04 s slow-package run above |
| AC-04 | `9164d65`, `68fa81c` | `test_package_limit_and_order_are_preserved`; `test_package_limit_is_never_exceeded_and_is_actually_used`; `test_package_limit_holds_across_simultaneous_scans`; `test_waiting_on_a_shared_load_does_not_hold_a_package_slot`; `test_order_follows_the_request_not_completion` |
| AC-05 | `489d836`, `9164d65`, `6885af8`, `68fa81c`, `4cf9f39` | `test_cache_expires_and_evicts_lru`; `test_complete_result_is_cached_and_identical_misses_coalesce`; `test_simultaneous_identical_scans_coalesce_at_a_limit_of_one`; `test_expired_entry_reloads`; `test_evicted_entry_reloads`; `test_ac05_second_identical_scan_is_served_from_cache`; cache run and `slow-d` run above |
| AC-06 | `9164d65`, `6885af8` | `test_partial_result_is_attributed_and_not_cached`; `test_ac06_osv_outage_gives_an_uncached_partial_report`; partial-failure run above |
| AC-07 | `9164d65`, `6885af8` | `test_api_maps_complete_and_failed_reports`; `test_ac07_total_outage_returns_503_with_every_failure_attributed`; `missing-demo` run above |
| AC-08 | `9164d65`, `6885af8`, `68fa81c` | `test_cancelling_final_waiter_cancels_sources`; `test_cancelling_a_scan_cancels_every_running_source_call`; `test_a_cancelled_scan_returns_only_after_its_source_calls_have_unwound`; `test_ac08_deadline_returns_504_and_cancels_the_sources` |
| AC-09 | `8970f5d` (supplied), `6885af8` | `test_agent_tool_rejects_parent_escape`; `test_ac09_tool_report_has_the_same_shape_as_the_api`; `test_ac09_tool_rejects_paths_outside_the_allowed_boundary`; tool run above |
| AC-10 | all ticket commits and merges | quality gate table above; only the five seam files differ from the starter under `src/`, and no supplied module changed |

## Human acceptance decision

- Decision: accept with stated limitation.
- Evidence supporting the decision: All ten acceptance criteria trace to a commit and to a deterministic test or a fixture run. The quality gate exits 0 on all four commands. The fixture scenarios (overlap, single-flight, cache reuse, partial failure, total failure, boundary rejection) behaved as specified when run again after the review round. `SPEC.md`, `tests/test_contract.py` and `checks/readiness.py` are unchanged from the starter.
- Unresolved production risk: The default limits allow 8 packages × 4 requests = 32 simultaneous requests against a pool of 24 connections, so waiting for a free connection can surface as an upstream `timeout`. This is the one that would be looked at first in production. There are three smaller ones. A source that is slow to clean up after cancellation now delays the HTTP 504 by that long (Decision 2). The package limit is shared by all requests, so one large scan can push another towards its deadline (Decision 1). When the two deps.dev requests fail in different ways, the kind of the reported failure depends on which failed first (Decision 6).
- Why passing tests alone are or are not sufficient here: They are not sufficient. The public contract tests leave required behavior unchecked: invalid responses per source, API-level cache reuse, the 504 path, and every boundary case except `../`. A suite could pass with those wrong. The review round showed the same weakness in the lab's own tests, which passed with an OSV page limit of 5000 and with a scanner that let a waiting caller hold a slot. Acceptance here rests on the trace from each criterion to specific evidence, on the fixture runs that exercise the real HTTP path, and on the recorded decisions for the points the specification left open. The evidence does not show behavior against the live services, which were deliberately not called.
