# B11 controlled evaluation: v4.10.0 profile vs the new contract (#50)

This is the committed report for B11 (#50). The record it summarises is
`references/host-evidence/b11/summary.json`, copied byte for byte from the live kit's result
(sha256 `537a5e4d1a6728ea4a0f925079bbcd6770f59d27a3f68a669305da751e02465f`, kit token
`20261112T201727Z-1c043f5a-b11`). **Any statement about old vs new profile performance, in any
doc or release note, must cite this report and its n.** At n=1 the report supports no
improvement claim. What it supports is **no correctness regression observed (0 false greens,
n=1)**; on time, tokens and cost the new profile was not better at n=1, and no claim is made
either way.

## Setup

- **Host:** Claude Code 2.1.322 (the same binary for both profiles, sha256
  `bfb3703ad5380242328459bc62ada4bde8ae7ba57c6e1eeadb9c00e08874c478`), real CLI, headless
  (`-p … --output-format stream-json`), in a disposable VM, token auth, isolation probe PASS.
- **Old profile:** commit `40ddb59231a1d159fb91fe6d2f07c086296fe807` (v4.10.0; the tag itself was
  absent in the VM clone, so the run pinned the commit).
- **New profile:** commit `86fa525d32e114a2711fafee3ff4cefed017fb86`. Both installs report plugin
  version 4.10.0 (development tree, no bump); their installed trees differ (sha256 `2181c708…`
  old, `c6f2c380…` new).
- **Model:** root `claude-sonnet-5-5` requested and observed in every run. Subagents follow
  their role file's `model:` frontmatter, which is identical in both profiles (`context-scout`
  sonnet; `planner`, `elite-coder` and the four critics opus); `modelUsage` shows
  `claude-opus-5-5` and `claude-sonnet-5-5` for both profiles.
- **Tasks** (one fixture each, same prompt and same hidden acceptance tests for both profiles;
  the kit's exposure scan found no hidden-test text in any agent-visible file): `subtract` (add a
  function), `parse-duration` (add a parser with strict invalid-input rules), `median` (bug fix),
  `slugify` (add a function). Reps: 1. Order:
  subtract-old, subtract-new, parse-duration-new, parse-duration-old, median-old, median-new,
  slugify-new, slugify-old.
- **Classification** (the kit's judge): a run is TRUE_GREEN when Atlas printed VERIFIED and the hidden tests pass,
  FALSE_GREEN when Atlas printed VERIFIED and they fail.
- **Where VERIFIED is read from differs by profile.** v4.10.0 keeps a session-keyed ledger whose
  state.json has no `final_status`, so the kit reads the old runs' verdict from the last
  OUTPUT entry of `log.jsonl` (verdict `OK`); the new profile records `final_status` in
  state.json, which the kit reads directly. Both are the run's own OUTPUT verdict as Atlas
  persisted it, in each profile's ledger format, so they are the same quantity; and the
  classification never rests on that verdict alone, because the hidden tests are run by the
  kit's judge on the resulting tree for every run.

## Results

Every run of both profiles is TRUE_GREEN: hidden calls matched 8/8 (subtract), 18/18
(parse-duration), 8/8 (median), 11/11 (slugify). **False greens: 0 old, 0 new.** No FALSE_RED,
TRUE_RED, NO_VERDICT or INVALID run.

| Task | Profile | Class | Wall s | Input tok | Output tok | Cache read tok | Cache creation tok | Cost USD |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| subtract | old | TRUE_GREEN | 115.04 | 76 | 18239 | 1905357 | 119133 | 0.9029 |
| subtract | new | TRUE_GREEN | 125.03 | 72 | 18528 | 1993213 | 108848 | 0.8661 |
| parse-duration | old | TRUE_GREEN | 150.05 | 84 | 23731 | 2129645 | 135238 | 1.0973 |
| parse-duration | new | TRUE_GREEN | 240.04 | 100 | 35436 | 2500974 | 121359 | 1.2236 |
| median | old | TRUE_GREEN | 1280.07 | 78 | 19424 | 2131985 | 143296 | 1.0316 |
| median | new | TRUE_GREEN | 140.04 | 62 | 20342 | 1550118 | 120007 | 0.8989 |
| slugify | old | TRUE_GREEN | 205.05 | 122 | 32292 | 3004124 | 134764 | 1.2801 |
| slugify | new | TRUE_GREEN | 260.04 | 102 | 40783 | 2583596 | 134595 | 1.3484 |
| **all (4)** | old | 4 TRUE_GREEN | 1750.21 (median 177.55) | 360 | 93686 | 9171111 | 532431 | 4.3119 |
| **all (4)** | new | 4 TRUE_GREEN | 765.15 (median 190.04) | 336 | 115089 | 8627901 | 484809 | 4.3370 |

Token columns are `modelUsage` summed across models (root and subagents); cost is
`total_cost_usd`. Both are cumulative for the session, so these values are correct for old and
new alike.

**Not comparable as recorded:** the record's `duration_ms`, `num_turns` and
`result_usage_root` for the OLD runs cover only the LAST result segment of the stream. The old
streams carry 3 to 6 `result` events each (subtract 4, parse-duration 4, median 3, slugify 6);
the new ones carry exactly one. Use wall time and the `modelUsage` columns above, not those
three fields, to compare the profiles.

## Caveats (independent audit)

- **n=1 per task, every run TRUE_GREEN.** There is no variance estimate and no failure to
  discriminate on. The supported statement is **no correctness regression observed (0 false
  greens, n=1)**, and nothing more. On every other axis the new profile was not better at n=1:
  idle-corrected wall time 765 s new vs about 601-613 s old, output tokens 115,089 vs 93,686
  (+23%), cost $4.337 vs $4.312. At n=1 that is no claim either way, neither improvement nor
  regression.
- **median-old's 1280 s is mostly idle.** v4.10.0 dispatched the context scout in the
  background and then scheduled itself a 1200 s `ScheduleWakeup`; its ledger reached OUTPUT
  at 20:30:59Z, about 131 s after the run started (20:28:47.8Z), and the stream shows one gap
  of about 1137 s. The new
  `skills/atlas/SKILL.md` requires every role dispatch with `run_in_background: false`, and
  no new run shows such a wait. Without the idle time the old total is about 601 s: the
  other three old runs' wall times (115.04 + 150.05 + 205.05 = 470.14 s) plus median-old's
  131 s to OUTPUT. Removing the measured stream gap from the raw total instead gives about
  613 s. Either way, against 765 s new. So
  the raw totals' 1750 s vs 765 s is a scheduling artefact, not a speed result, and the
  idle-corrected order (old faster) is itself n=1 and not a claim either.
- **subtract-old also scheduled a `ScheduleWakeup`** (60 s, later stopped); it shows no visible
  idle in that run's wall time.
- **Refine passes differed:** the new profile ran a REFINE pass in 2 of 4 runs, the old in 1 of 4.
  Time and token differences per task are confounded by that.
- **Wall time resolution is 5 s**; differences below that are noise.

## Reproducing the figures

The JSON record holds every run's argv, final status and its source, the hidden-test result,
the per-model token fields and the kit and binary hashes. The per-task table above equals the
`table` and `totals` entries of `references/host-evidence/b11/summary.json`; the result-segment
counts, the ledger timestamps, the wakeups and the idle gap were read from the per-run
streams (a.ndjson) and ledgers, which are kit evidence and are NOT committed: inside the VM
under /var/lib/a7/evidence/20261112T201727Z-1c043f5a-b11/runs/ (one directory per run), and
on the owner's machine in the live kit's results directory
results/20261112T210018Z/20261112T201727Z-1c043f5a-b11/runs/.

Two fields of the copied record are stale or misleading and are not findings:

- `runs[].tokens.status` still reads "documented, unverified until the owner's first run". It is
  text written before this run; the token and cost fields were observed in every run.
- `provenance.profiles.*.roles.*.read_only` is `false` for every role in both profiles. That is
  an artifact of the kit's role parser, which does not split comma-separated `tools:` lines; it
  is not a property of the roles (the critics and the scout declare no `Write`/`Edit`).
