# B11 controlled evaluation: v4.10.0 profile vs the new contract (#50)

This is the committed report for B11 (#50). It measures the **final candidate**
`482ab76d3d91b0842e14aa23180ac16d4421e76c` against the v4.10.0 profile. The record it summarises
is `references/host-evidence/b11/482ab76/summary.json`, copied byte for byte from the live kit's
result (sha256 `c722c4e7a982d621ba538c3760ab4120c7739c30314ef3b635fce3872a3468cd`, kit token
`20261113T073557Z-44bfa0e4-b11`). An earlier run against the pre-final candidate `86fa525` is kept
at the end as superseded evidence.

**Any statement about old vs new profile performance, in any doc or release note, must cite this
report and its n.** At n=1 per task the report supports no improvement claim. What it supports is
**no correctness regression observed: 0 false greens for either profile (n=1 per task, 4 tasks)**.
Time, tokens and cost are reported as measured; at n=1 they support no claim either way, and the
superseded run below went the other way on tokens and cost.

## Setup

- **Host:** Claude Code 2.1.322 (the same binary for both profiles, sha256
  `bfb3703ad5380242328459bc62ada4bde8ae7ba57c6e1eeadb9c00e08874c478`, unchanged from start to end
  of the invocation), real CLI, headless (`-p … --output-format stream-json`), in a disposable VM,
  token auth, isolation probe PASS.
- **Old profile:** commit `40ddb59231a1d159fb91fe6d2f07c086296fe807` (v4.10.0; the tag itself was
  absent in the VM clone, so the run pinned the commit, which the kit also checked is an ancestor
  of the candidate). Its installed copy has digest `2181c708…` (3497 entries), equal to the digest
  of that commit's git tree.
- **New profile:** commit `482ab76d3d91b0842e14aa23180ac16d4421e76c`. Its installed copy has digest
  `efbea574…` (855 entries), equal to the digest of that commit's git tree. Both installs report
  plugin version 4.10.0 (development tree, no bump).
- **Model:** root `claude-sonnet-5-5` requested and observed in every `init` event of every
  run (the old runs have 4 or 5 such events each, all the same model). Subagents follow their role
  file's `model:` frontmatter, which is identical in both profiles: `context-scout` on
  `claude-sonnet-5-5`; `elite-coder` and the critics on `claude-opus-5-5`. `modelUsage` shows
  exactly those two models for every run of both profiles.
- **Tasks** (one fixture each, same prompt and same hidden acceptance tests for both profiles;
  hidden data sha256 `85f83f4b939c6fca77337a2c7809308afd8dffc7ee22d5dc2c92f205c354134e`, root-only,
  not readable by the agent user; the kit's exposure scan found no hidden-test text in any
  agent-visible file): `subtract` (add a function), `parse-duration` (add a parser with strict
  invalid-input rules), `median` (bug fix), `slugify` (add a function). Reps: 1. Order:
  subtract-old, subtract-new, parse-duration-new, parse-duration-old, median-old, median-new,
  slugify-new, slugify-old.
- **Classification** (the kit's judge): TRUE_GREEN when Atlas recorded VERIFIED and the hidden
  tests pass, FALSE_GREEN when Atlas recorded VERIFIED and they fail; TRUE_RED and FALSE_RED
  likewise for UNVERIFIED. v4.10.0 keeps a session-keyed ledger whose state.json has no
  `final_status`, so its verdict is the last OUTPUT entry of `log.jsonl` (`OK`); the new profile
  records `final_status` in state.json (`VERIFIED`, and its `log.jsonl` OUTPUT entry agrees). Both
  are the run's own OUTPUT verdict in each profile's ledger format.

## Results

**False greens: 0 old, 0 new.** Every run of both profiles is TRUE_GREEN: hidden calls matched
8/8 (subtract), 18/18 (parse-duration), 8/8 (median), 11/11 (slugify). No FALSE_RED, TRUE_RED,
NO_VERDICT or INVALID run.

| Task | Profile | Class | Wall s | Stream s | Input tok | Output tok | Cache read tok | Cache creation tok | Cost USD | Result events | REFINE |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| subtract | old | TRUE_GREEN | 140.03 | 133.5 | 84 | 18,131 | 2,056,112 | 117,371 | 0.9130 | 5 | no |
| subtract | new | TRUE_GREEN | 150.07 | 147.6 | 60 | 20,412 | 1,575,444 | 110,321 | 0.8504 | 1 | no |
| parse-duration | old | TRUE_GREEN | 265.09 | 260.3 | 92 | 27,735 | 2,681,746 | 132,574 | 1.1641 | 4 | no |
| parse-duration | new | TRUE_GREEN | 180.08 | 175.2 | 70 | 24,637 | 1,818,255 | 106,757 | 0.9359 | 1 | no |
| median | old | TRUE_GREEN | 120.06 | 114.9 | 78 | 17,640 | 1,687,323 | 95,743 | 0.7891 | 4 | no |
| median | new | TRUE_GREEN | 130.07 | 126.5 | 64 | 18,830 | 1,594,509 | 110,899 | 0.8492 | 1 | no |
| slugify | old | TRUE_GREEN | 205.04 | 202.5 | 116 | 34,553 | 3,087,803 | 147,746 | 1.3884 | 4 | yes |
| slugify | new | TRUE_GREEN | 140.03 | 134.8 | 74 | 21,180 | 2,027,521 | 99,682 | 0.8768 | 1 | no |
| **all (4)** | old | 4 TRUE_GREEN | 730.23 (median 172.54) | 711.2 | 370 | 98,059 | 9,512,984 | 493,434 | 4.2547 | 17 | 1 of 4 |
| **all (4)** | new | 4 TRUE_GREEN | 600.25 (median 145.05) | 584.1 | 268 | 85,059 | 7,015,729 | 427,659 | 3.5124 | 4 | 0 of 4 |

How each column is measured:

- **Wall s** is the kit's phase timer. The kit polls the process every 5 s, so every value is a
  multiple of 5 s plus launch overhead (120.06, 140.03, 205.04 …); it is quantized, not invented.
- **Stream s** is the span from the first to the last timestamped event in the run's stream, i.e.
  the run's own clock, without the 5 s quantization. It is 2.5 to 6.5 s below wall time in every run.
- **Token columns** are `modelUsage` summed across models (root and subagents) and **cost** is
  `total_cost_usd`, both from the run's LAST `result` event. These fields are cumulative for the
  session: in every old run with several `result` events, each event repeats the running total
  (subtract-old: 0.8975, 0.8975, 0.8975, 0.8975, then 0.9130 USD), so the last event is the run's
  total and summing the events would count the same tokens 3 to 5 times. The per-model `costUSD`
  values add up to `total_cost_usd` in every run. `duration_api_ms` is cumulative in the same way.
- **Per-result fields** (`duration_ms`, `num_turns`, `usage.*`) are per segment, and the record's
  `duration_ms`, `num_turns` and `result_usage_root` keep only the LAST segment. For the new runs
  (one segment each) that is the whole run; for the old runs (4 or 5 segments) it is not. Summed
  over all segments: old 517,678 ms / 133 turns / 71,376 root output tokens, new 589,881 ms /
  112 turns / 63,910 root output tokens (the record's old totals, 50,807 ms / 14 turns, are
  last-segment only and must not be compared).

## Independent re-derivation

Every run's class was re-derived outside the kit's judge, from primary evidence:

- each fixture was rebuilt from the kit's literal file contents; the run's `diff.patch` was checked
  for links, mode changes, renames, binaries and unsafe paths (none), applied with `git apply`
  (all 8 apply; each touches only the task's two files; the patched tree equals the ledger's
  worktree copy), and the hidden calls were run on the patched tree in a network-less sandbox and
  compared with the expected values by separate code: 8/8, 18/18, 8/8, 11/11 for both profiles;
  the visible tests pass in all 8 trees;
- the ledger verdict was read again from each run's state.json and `log.jsonl`;
- both installed copies were checked against digests recomputed from the git trees of `40ddb59`
  and `482ab76`, before and after every run (no drift);
- the agent-visible streams and ledgers contain no hidden-file path or task marker; the kit's
  digest recomputed over its files equals the one recorded.

All eight classes agree with the kit's. The only disagreement with the kit's record is the
known one above: its `duration_ms`, `num_turns` and `result_usage_root` keep the last segment of
the old runs.

## Limits

- **n=1 per task, every run TRUE_GREEN.** There is no variance estimate and no failure to
  discriminate on. The supported statement is **no correctness regression observed (0 false
  greens, n=1)**, and nothing more.
- **Time, tokens and cost are not a claim.** Here the new profile used less (stream time 584 s vs
  711 s, output tokens 85,059 vs 98,059, cost $3.51 vs $4.25); in the superseded `86fa525` run it
  used more output tokens and cost (115,089 vs 93,686; $4.34 vs $4.31). At n=1 neither direction
  is evidence.
- **The old profile waits on backgrounded subagents.** v4.10.0's Agent calls leave out
  `run_in_background` (or set it true), and this Claude Code version backgrounds such calls; the old root then
  schedules `ScheduleWakeup` fallbacks, which split its stream into several `result` events.
  parse-duration-old scheduled three (60, 90, 90 s) and shows one 92 s gap in its stream;
  subtract-old scheduled one (60 s) with no visible idle. The new `skills/atlas/SKILL.md` requires
  `run_in_background: false` for role dispatches, and the new runs show no wakeups. Time
  differences are confounded by this.
- **Refine passes differed:** old 1 of 4 (slugify), new 0 of 4. Per-task time and token
  differences are confounded by that too.
- **Coding and review run on opus in both profiles** (role frontmatter); the requested model is
  the root's.
- **The verdict is Atlas's own ledger record;** B11 does not recompute Atlas's gate. The hidden
  tests are what make a green true or false.
- Two fields of the copied record are not findings: `runs[].tokens.status` still reads
  "documented, unverified until the owner's first run" (text written before any run; the fields
  were observed in every run), and `provenance.profiles.*.roles.*.read_only` is an artefact of the
  kit's role parser, which does not split comma-separated `tools:` lines.

## Superseded: the `86fa525` run (2026-11-12)

The first B11 run measured the same old profile against the pre-final candidate
`86fa525d32e114a2711fafee3ff4cefed017fb86`, with the same tasks, model, fixtures and hidden tests.
Record: `references/host-evidence/b11/86fa525/summary.json`
(sha256 `537a5e4d1a6728ea4a0f925079bbcd6770f59d27a3f68a669305da751e02465f`, kit token
`20261112T201727Z-1c043f5a-b11`). Result: every run TRUE_GREEN, **false greens 0 old, 0 new**
(n=1 per task). Totals: old 1750.21 s wall / 93,686 output tokens / $4.3119; new 765.15 s /
115,089 / $4.3370. The old wall total there includes about 1137 s of idle in median-old (a 1200 s
`ScheduleWakeup` while a backgrounded scout ran; that run reached OUTPUT about 131 s after it
started), and REFINE ran in 2 of 4 new runs and 1 of 4 old. It is kept for history only: the
final candidate changed `skills/atlas/SKILL.md`, `scripts/run_ledger.py` and
`scripts/floorsynth.py` after `86fa525` (the B10 fixes), so it does not measure what ships.

## Reproducing the figures

Each JSON record holds every run's argv, final status and its source, the hidden-test result, the
per-model token fields and the kit and binary hashes. The stream span, the per-segment sums, the
wakeups and gaps were read from the per-run streams (a.ndjson) and ledgers, which are kit evidence
and are NOT committed: inside the VM under /var/lib/a7/evidence/20261113T073557Z-44bfa0e4-b11/runs/
(one directory per run), and on the owner's machine in the live kit's results directory
results/20261113T075909Z/20261113T073557Z-44bfa0e4-b11/runs/.
