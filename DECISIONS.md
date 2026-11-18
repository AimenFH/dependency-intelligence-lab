# Engineering decisions

Record only decisions that affect behavior, interfaces, failure semantics, or
verification. “The AI suggested it” is not a rationale.

## Decision 1

- Context: SPEC §5 and AC-04 require that "no more than the configured package count runs at once". They do not say whether the limit applies to one `scan()` call or to the scanner, and one API process serves several requests at the same time.
- Options considered: (a) a new semaphore inside every `scan()` call; (b) one semaphore owned by the `DependencyScanner` instance.
- Decision: (b). The scanner owns one semaphore sized by `max_concurrent_packages`, and every scan it runs shares it. A slot is taken by the load that calls the sources. A caller that is answered from the cache, or that waits on another caller's load, takes none.
- Consequences and risk: upstream load and memory stay bounded however many requests arrive. A large scan can delay another request's packages. A request that waits too long ends with the normal HTTP 504 deadline, so fan-out never grows past the limit. Revised in the review round (T7): the first version took the slot per caller, so two scans waiting on one slow package used two slots for one load and could hold back an unrelated package. At a limit of 1 it also made a second identical scan report `hit` where AC-05 expects `coalesced`.
- Specification or acceptance criteria affected: §5, AC-04, AC-05.
- Evidence that will verify it: `tests/test_scanner.py::test_package_limit_holds_across_simultaneous_scans`, `::test_package_limit_is_never_exceeded_and_is_actually_used`, `::test_waiting_on_a_shared_load_does_not_hold_a_package_slot`, `::test_simultaneous_identical_scans_coalesce_at_a_limit_of_one`, and the contract test `test_package_limit_and_order_are_preserved`.

## Decision 2

- Context: SPEC §5 says cancelling a scan "cancels and awaits its outstanding child tasks", and that a shared in-flight load is cancelled only when its final waiter leaves. The supplied `SingleFlight._release` cancels the shared load in that case but does not await it.
- Options considered: (a) change `singleflight.py` so the last waiter awaits the cancelled load; (b) keep the supplied component unchanged and accept that the load finishes unwinding after the scan has returned; (c) keep the supplied component unchanged and have the scanner await the load that its own cancellation caused to be cancelled.
- Decision: (c), revised in the review round (T7). The first decision was (b). `scan()` and each load use `asyncio.TaskGroup`, so a scan cancels and awaits its own package tasks, and a cancelled load cancels and awaits its three source tasks. The scanner also keeps the running load task for each cache key. When a waiter is cancelled and the single-flight has cancelled the load because that waiter was the last one, the waiter awaits the load before it re-raises. A waiter that leaves while others still need the load does not wait.
- Consequences and risk: a cancelled scan, and therefore an HTTP 504, returns only after the source calls have unwound. Under (b) a source that needed 0.2 s to clean up was still running after `scan()` had returned, which the review measured, and the first wording here ("a few event-loop steps") understated that. The cost of (c) is that a source with slow cleanup now delays the 504 by that long. If the waiter is cancelled a second time while it waits, it stops waiting. The supplied single-flight is unchanged.
- Specification or acceptance criteria affected: §5, AC-08.
- Evidence that will verify it: `tests/test_scanner.py::test_a_cancelled_scan_returns_only_after_its_source_calls_have_unwound`, `::test_cancelling_a_scan_cancels_every_running_source_call`, `::test_cancelling_one_waiter_keeps_the_shared_load_running` and `::test_cancelling_a_scan_with_queued_packages_frees_the_slot`; contract test `test_cancelling_final_waiter_cancels_sources`; `tests/test_acceptance.py::test_ac08_deadline_returns_504_and_cancels_the_sources`.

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
- Consequences and risk: one extra in-memory lookup per miss. A caller that joins such a load is reported as `hit`, because no upstream work was shared. The review round showed that this gap cannot open with the supplied parts: neither `AsyncTTLCache.get` nor `SingleFlight.run` suspends between the cache check and joining the load, and in 300 randomized rounds the second check never found an entry. It is kept as a guard for a cache whose `get` really suspends, such as a remote one. The test reaches it only with a cache double built to miss on its first lookup.
- Specification or acceptance criteria affected: §5, §6, AC-05.
- Evidence that will verify it: `tests/test_scanner.py::test_load_reuses_an_answer_stored_after_the_callers_cache_check`.

## Decision 5

- Context: SPEC §4.2 says to call `POST /v1/query` and return the advisories. The real OSV API can split an answer across pages with `next_page_token`, which the specification does not mention.
- Options considered: (a) ignore the token; (b) treat a token as an invalid response; (c) follow the pages up to a fixed bound.
- Decision: (c). The adapter follows `next_page_token` for at most 5 pages and merges aliases across all pages. A missing, `null` or empty token ends the result. A sixth page, or a token that is not a string, is an `invalid_response`, and the sixth page is never requested.
- Consequences and risk: a truncated first page is never reported as a complete, cacheable answer. A package version with more than five pages of advisories is reported as an OSV failure, and no partial list is returned for it.
- Specification or acceptance criteria affected: §2 ("validated domain data"), §4.2, AC-02.
- Evidence that will verify it: `tests/test_source_osv.py::test_osv_follows_result_pages_before_merging`, `::test_osv_accepts_exactly_the_supported_number_of_pages`, `::test_osv_stops_asking_after_the_page_limit`, `::test_osv_treats_an_empty_page_token_as_the_last_page` and `::test_osv_untrustworthy_answers_are_attributed_invalid_responses`. The last three were added in the review round (T8), because the earlier tests still passed with a limit of 5000.

## Decision 6

- Context: SPEC §4.3 lists what deps.dev must return but leaves three details open: whether the answer must describe the requested coordinate, which failure is reported when both requests fail, and how names and versions are placed in the URL path.
- Options considered: trust any well-formed answer, or verify it; report whichever request failed first, or a fixed one; insert the version as it is, or percent-encode it.
- Decision: the adapter rejects, as `invalid_response`, a metadata `versionKey` or graph `SELF` root that is not the requested package and version. Names are compared after normalization and versions by PEP 440 equality. The first request to fail cancels the other, and one plain `SourceRequestError` is raised for it. If both have already failed by then, the metadata request's failure is reported. Name and version are percent-encoded, because a PEP 440 version may contain `+` or `!`.
- Consequences and risk: a deps.dev answer for the wrong package can never be cached under the requested key (Decision 7 adds the same check for PyPI). Which failure is reported depends on which request fails first, so when the two fail differently the `kind`, `retryable` and `status_code` of the one deps.dev failure can vary between runs. The source is reported as failed either way. Waiting for both requests would make the choice fixed but would give up cancelling the second request early. If deps.dev ever returns a differently spelled but equivalent name that normalization does not cover, a valid answer would be rejected.
- Specification or acceptance criteria affected: §4.3, AC-02, AC-03.
- Evidence that will verify it: `tests/test_source_deps_dev.py` (coordinate mismatch cases, `::test_deps_dev_reports_the_metadata_failure_when_both_requests_fail`, `::test_deps_dev_failure_cancels_the_sibling_request_and_raises_one_error`, `::test_deps_dev_percent_encodes_versions_in_the_path`); contract test `test_deps_dev_requests_start_concurrently`.

## Decision 7

- Context: SPEC §4.1 says a malformed version is an invalid response and not a successful unknown value. It says nothing about the other free-text fields. The review round found that PyPI's `requires_python` came through as `""` or blanks, that a PyPI answer naming another package was accepted, and that any string in deps.dev's `publishedAt` was returned as a publication time.
- Options considered: (a) pass the strings through as the upstream sent them; (b) normalize what has one obvious meaning and reject what cannot be data.
- Decision: (b), implemented in T8. An empty or blank `requires_python` becomes `None`, the same as an absent one. When PyPI's `info.name` is present it must equal the requested name after normalization, otherwise the answer is an `invalid_response`. An absent `info.name` is accepted, because §4.1 does not require the field. A deps.dev `publishedAt` must parse as an ISO 8601 timestamp, otherwise the answer is an `invalid_response`. The returned value is the upstream string, unchanged. Licenses are passed through as reported.
- Consequences and risk: "no Python requirement" has one spelling in the report, and a complete, cacheable assessment cannot carry a publication time that is not a time or metadata for another package. A timestamp in a format Python's `datetime.fromisoformat` does not read would fail the whole deps.dev source for that package. The requirement string itself is still not parsed as a version specifier.
- Specification or acceptance criteria affected: §2 ("validated domain data"), §4.1, §4.3, AC-02.
- Evidence that will verify it: `tests/test_source_pypi.py::test_pypi_accepts_an_absent_python_requirement`, `::test_pypi_accepts_the_requested_package_under_another_spelling` and `::test_pypi_malformed_answers_are_attributed_invalid_responses`; `tests/test_source_deps_dev.py::test_deps_dev_untrustworthy_answers_are_attributed_invalid_responses`.

## Decision 8

- Context: SPEC §6 fixes expiry at insertion and asks for LRU eviction and positive bounds. It leaves open what the exact expiry moment is, what happens when a key that is already stored is stored again, what is removed first when the cache is full, and whether a bound such as `nan` or `inf` counts as positive. The cache has behaved this way since T4, but the choices were written down only in the ticket. The review round recorded them here and added the bound check (T9).
- Options considered: expire at `now > inserted + ttl` or at `now >= inserted + ttl`; keep the old expiry on a rewrite, or restart it; evict strictly by recency, or remove expired entries first; accept any value greater than zero, or require finite numbers.
- Decision: an entry is gone once `clock() >= inserted + ttl`, which the contract test requires by advancing the clock by exactly the TTL. Storing a key again is a new insertion: its expiry restarts and it becomes the most recently used entry. When the cache is over capacity, expired entries are removed before the least recently used live entry is evicted. The constructor raises `ValueError` for a TTL that is not finite and positive and for a capacity that is not a positive integer.
- Consequences and risk: a live entry is never evicted while an expired one still takes a place. Restarting expiry on a rewrite means a coordinate that is loaded again stays cached for a full TTL from the newer load, which matches "expiry fixed at insertion". An infinite TTL is refused although it is positive, so a cache that never expires cannot be configured.
- Specification or acceptance criteria affected: §6, AC-05.
- Evidence that will verify it: `tests/test_cache.py::test_reads_do_not_extend_expiry`, `::test_rewriting_a_key_restarts_its_expiry_and_keeps_one_entry`, `::test_rewriting_a_key_makes_it_the_most_recently_used`, `::test_expired_entries_are_dropped_before_live_ones_are_evicted`, `::test_reading_an_expired_entry_removes_it`, `::test_cache_rejects_bounds_that_are_not_positive_and_finite` and `::test_default_clock_is_monotonic`; contract test `test_cache_expires_and_evicts_lru`.
