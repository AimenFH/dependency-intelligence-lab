# Engineering decisions

Record only decisions that affect behavior, interfaces, failure semantics, or
verification. “The AI suggested it” is not a rationale.

## Decision 1

- Context: SPEC §5 and AC-04 require that "no more than the configured package count runs at once". They do not say whether the limit applies to one `scan()` call or to the scanner, and one API process serves several requests at the same time.
- Options considered: (a) a new semaphore inside every `scan()` call; (b) one semaphore owned by the `DependencyScanner` instance.
- Decision: (b). The scanner owns one semaphore sized by `max_concurrent_packages`, and every scan it runs shares it.
- Consequences and risk: upstream load and memory stay bounded however many requests arrive. A large scan can delay another request's packages. A request that waits too long ends with the normal HTTP 504 deadline, so fan-out never grows past the limit.
- Specification or acceptance criteria affected: §5, AC-04.
- Evidence that will verify it: `tests/test_scanner.py::test_package_limit_holds_across_simultaneous_scans`, `::test_package_limit_is_never_exceeded_and_is_actually_used`, and the contract test `test_package_limit_and_order_are_preserved`.

## Decision 2

- Context: SPEC §5 says cancelling a scan "cancels and awaits its outstanding child tasks", and that a shared in-flight load is cancelled only when its final waiter leaves. The supplied `SingleFlight._release` cancels the shared load in that case but does not await it.
- Options considered: (a) change `singleflight.py` so the last waiter awaits the cancelled load; (b) keep the supplied component unchanged and treat the shared load as owned by the single-flight, since several scans can depend on it.
- Decision: (b). `scan()` and each load use `asyncio.TaskGroup`. A scan therefore cancels and awaits its own package tasks, and a cancelled load cancels and awaits its three source tasks. The supplied single-flight cancels the shared load task itself, which finishes unwinding on the next event-loop steps.
- Consequences and risk: no task is leaked and no source call outlives its last waiter. An HTTP 504 can still be sent a few event-loop steps before the cancelled source calls have finished closing their connections. Changing supplied infrastructure was judged out of scope for the five implementation seams.
- Specification or acceptance criteria affected: §5, AC-08.
- Evidence that will verify it: contract test `test_cancelling_final_waiter_cancels_sources`; `tests/test_scanner.py::test_cancelling_a_scan_cancels_every_running_source_call` and `::test_cancelling_one_waiter_keeps_the_shared_load_running`; `tests/test_acceptance.py::test_ac08_deadline_returns_504_and_cancels_the_sources`.

## Decision 3

- Context: SPEC §2 defines a source answer as validated data or one attributed failure. §7 lists the failure kind `unexpected`, but the supplied HTTP policy never produces it. Separately, `ProjectScanReport.status` can only become `failed` when a package result has no assessment at all.
- Options considered: (a) let an exception from a source that is not a `SourceRequestError` abort the whole scan; (b) convert it in the scanner to an `unexpected` failure for that source only.
- Decision: (b). The scanner turns any other exception from a source into a non-retryable `unexpected` failure whose detail names only the exception type. When one or two sources fail, the result keeps an assessment with `None` in the failed fields. When all three fail, the assessment itself is `None`. Failures are always listed in the order pypi, osv, deps.dev.
- Consequences and risk: one faulty adapter cannot destroy the other sources' data, and exception messages (which may quote an upstream body) never reach the report. A programming error in an adapter is reported as a source failure and does not crash the scan, so it shows up only in the report and leaves no stack trace.
- Specification or acceptance criteria affected: §2, §7, AC-06, AC-07.
- Evidence that will verify it: `tests/test_scanner.py::test_unexpected_source_error_becomes_a_safe_attributed_failure` and `::test_all_sources_failing_leaves_no_assessment_and_ordered_failures`; `tests/test_acceptance.py::test_ac07_total_outage_returns_503_with_every_failure_attributed`.

## Decision 4

- Context: SPEC §6 requires that simultaneous identical misses share one load. A caller can miss the cache just before another caller's load stores its answer and leaves the single-flight. That caller would then start a second load for a coordinate that is already cached.
- Options considered: (a) accept the rare duplicate load; (b) check the cache again as the first step inside the shared load.
- Decision: (b). The load reads the cache again before calling any source and returns a `hit` when the answer is already there.
- Consequences and risk: one extra in-memory lookup per miss. A caller that joins such a load is reported as `hit`, not `coalesced`, because no upstream work was shared.
- Specification or acceptance criteria affected: §5, §6, AC-05.
- Evidence that will verify it: `tests/test_scanner.py::test_load_reuses_an_answer_stored_after_the_callers_cache_check`; contract test `test_complete_result_is_cached_and_identical_misses_coalesce`.

## Decision 5

- Context: SPEC §4.2 says to call `POST /v1/query` and return the advisories. The real OSV API can split an answer across pages with `next_page_token`, which the specification does not mention.
- Options considered: (a) ignore the token; (b) treat a token as an invalid response; (c) follow the pages up to a fixed bound.
- Decision: (c). The adapter follows `next_page_token` for at most 5 pages and merges aliases across all pages. A sixth page, or a token that is not a string, is an `invalid_response`.
- Consequences and risk: a truncated first page is never reported as a complete, cacheable answer. A package version with more than five pages of advisories is reported as an OSV failure, and no partial list is returned for it.
- Specification or acceptance criteria affected: §2 ("validated domain data"), §4.2, AC-02.
- Evidence that will verify it: `tests/test_source_osv.py::test_osv_follows_result_pages_before_merging` and `::test_osv_untrustworthy_answers_are_attributed_invalid_responses`.

## Decision 6

- Context: SPEC §4.3 lists what deps.dev must return but leaves three details open: whether the answer must describe the requested coordinate, which failure is reported when both requests fail, and how names and versions are placed in the URL path.
- Options considered: trust any well-formed answer, or verify it; report whichever request failed first, or a fixed one; insert the version as it is, or percent-encode it.
- Decision: the adapter rejects, as `invalid_response`, a metadata `versionKey` or graph `SELF` root that is not the requested package and version. Names are compared after normalization and versions by PEP 440 equality. When one request fails the other is cancelled and one plain `SourceRequestError` is raised. When both have failed, the metadata request's failure is reported. Name and version are percent-encoded, because a PEP 440 version may contain `+` or `!`.
- Consequences and risk: an answer for the wrong package can never be cached under the requested key, and the reported failure is deterministic. If deps.dev ever returns a differently spelled but equivalent name that normalization does not cover, a valid answer would be rejected.
- Specification or acceptance criteria affected: §4.3, AC-02, AC-03.
- Evidence that will verify it: `tests/test_source_deps_dev.py` (coordinate mismatch cases, `::test_deps_dev_reports_the_metadata_failure_when_both_requests_fail`, `::test_deps_dev_failure_cancels_the_sibling_request_and_raises_one_error`, `::test_deps_dev_percent_encodes_versions_in_the_path`); contract test `test_deps_dev_requests_start_concurrently`.
