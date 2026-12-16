---
name: page-performance
description: Audit or improve Nullius page loading by separating server work, browser rendering and transfer costs, then verify fixes against output and freshness. Use for slow pages, loading-time audits, or a performance follow-up. Appearance and clipped-text checks belong to ui-sweep.
---

# Page performance

Find what delays a usable page, with reproducible measurements and ranked fixes.
An audit reports findings; implement changes when requested. Do not prescribe
caching or expand a focused check into a full sweep.

## Measure

Read `docs/cli/pages.md` and the affected routes before choosing URLs. A GET can
switch workspaces or start work: use known display routes, not a crawl of every
link. Check query parameters and that the intended records appear; a 200 alone
does not establish coverage.

Use a scratch `NULLIUS_HOME`, check explicit directory overrides, and leave the
user's server alone. Synthetic results belong in that scratch workspace;
`app/ui_tests/test_routes.py` has small fixtures to build on. Do not run a
benchmark for audit data. Check free space and inodes before a large fixture
or parallel suite. Keep measurement code and reports in scratch storage,
outside installed resources and published docs.

For a broad audit, sample list and detail pages, builder fragments, Settings,
Recipes, and populated Runs, Job, Trial, Compare and Leaderboard pages. Check
the conversation fetch separately. Include a larger, explicitly sized synthetic
workload when assessing run-backed pages: an empty workspace cannot show scaling.
Open a new workspace for each workload (`adopt_roots(..., new=True)` in a
test harness); appending roots can leave duplicate job ids pointing at earlier
fixtures. Verify loaded job/trial counts before timing their routes.

- **Server:** Flask's test client measures response generation, not network or
  rendering. Record status, redirect destination, bytes, raw timings, first
  request and warm median. Use at least three warm samples. A route's first
  request is not a cold process or cold disk. Report error responses separately.
- **Browser:** use authorized browser tools and an isolated server. Record
  navigation TTFB, DOMContentLoaded, load, paint timings and resource sizes.
  Include asynchronous requests needed for useful content; they can finish
  after load. Name cache state, viewport and throttling. Load is not LCP or
  interaction latency. State any unavailable browser measurement.
- **Transfer:** inspect actual headers and shared HTML, CSS, scripts, fonts and
  images. Distinguish cached bodies from revalidation round trips. Local
  uncompressed responses say nothing about a deployment's proxy.

Measure serially with profiling and suites stopped. Compare on the same
interpreter, profile, fixtures and cache state. Keep raw samples; a handful of
requests does not support a production p95 or a universal performance claim.

## Diagnose

Profile slow server paths with `cProfile`, separately from timing them. Trace
repeated reads, validation, copying, matching, templates and blocking probes
through cumulative time and call counts. Profiler timings include overhead.
Do not blame JavaScript for time spent waiting for HTML.

A temporary experiment can isolate a cost. Compare output as well as time;
label experimental results separately from implemented improvements. On a
follow-up, check omitted paths and profile what remains after the largest cost
is removed.

## If implementing

Keep shared behavior in the backend, including the paired CLI. Inspect
`definitions.reading()` before adding another definition cache: its scope is
bounded read-only work, never writes, execution or a process-wide snapshot.

Test failure modes introduced by the change. For reuse, verify caller-owned
nested data, definition and proof edits between operations, invalid overrides,
root/profile/version separation, concurrent and nested scopes, and cleanup
after exceptions. Preserve fresh validation before execution. Prefer output
comparisons and bounded work counts to flaky wall-clock test assertions.

Run relevant suites, then repeat unprofiled measurements. Explain output
differences and any affected page or CLI deliberately left unchanged. Broaden
or repeat testing only when new changes or unresolved concerns warrant it.

## Deliver

Report the main finding first, measured times and ranked remaining work, with
source locations and a small chart when useful. Separate verified causes from
hypotheses. State workload, method, exclusions and whether changes were made;
link raw results. Do not declare all pages fast from a small sample.
End with concrete actions the user can choose: recommend the first action,
state the evidence and expected benefit, and explain its tradeoffs and the
checks it needs. Distinguish measured gains from estimates. Include remaining
work even when the implemented fix passes; propose follow-up implementation
without treating an audit alone as permission to make it.
Stop only servers and close only tabs opened for the audit. Remove its scratch
fixtures after retaining the requested results.
