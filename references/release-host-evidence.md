# Release host evidence

A release may claim a host as **supported** only when that claim is backed by evidence
committed with, and bound to, the release. This page covers the claim file, the evidence
record, the SHA binding rule, the release order that passes, how a record is produced from
the live kit, and where the gate runs. Ticket: A11 (#39), parent WP-A (#27).
Implementation: `scripts/hostevidence.py`; tests: `tests/test_hostevidence.py`.

## The gate judges a commit

Every gate input is read from the judged commit with `git ls-tree` / `git cat-file`:
the claim file, `README.md`, `GLOSSARY.md`, the manifests and the evidence record. A gate
input whose tree entry is a symlink, a submodule or a directory is refused (exit 2), so a
record cannot point outside the commit. Index tricks (`skip-worktree`,
`assume-unchanged`), ignored files and uncommitted edits cannot reach the verdict; a dirty
working tree only produces a warning. One exception, kept narrow: a **manifest** that is a
symlink to a regular file committed in the same tree (the repository's
`.antigravity-plugin/plugin.json` points at the root `plugin.json`) is read through, one
hop; a manifest symlink leaving the tree is refused.

## The claim file

[`references/host-support.json`](host-support.json) is the only place a support level is
stated:

| key | meaning |
| --- | --- |
| `hosts` | `{host: "supported" \| "experimental" \| "unsupported"}`; all of `claude-code`, `codex`, `opencode`, `antigravity` must appear |
| `evidence_required` | hosts that need **live** evidence when supported, each with its `bundle` and `required_scenarios` |
| `manifests` | glob patterns (`*` never crosses `/`) of every manifest that could speak about a host; each must match a committed file |
| `prose_files` | extra prose files to scan; `GLOSSARY.md` is always scanned |
| `display_names` | the names the README table prints |
| `minimum_versions` | optional `{host: "X.Y.Z"}`: the lowest host release the shipped adapter was written against and measured on (OpenCode `2.2.5`, the first measured with the v2 tool names `shell`/`subagent`, #62). Shape-checked here; no release gate decides on it. The OpenCode atlas INIT does: `scripts/opencode_version.py` compares the `opencode` on `PATH` with this value and refuses an older host |

**The floor is code, not data.** `EVIDENCE_FLOOR` in the module fixes antigravity, its
bundle `dist/antigravity` and the full scenario set (`happy`, `failing`, `hostile`,
`inject`, `resume`, `tworuns`, `stop-scope`, `stop-acceptance`, `stop-permission`). The
data file may add hosts or scenarios; `evidence_required: {}` or `required_scenarios: []`
cannot remove anything, and moving the floor's bundle is an input error.

Initial values (2026-11-07): Claude Code, Codex and OpenCode `supported`, as the README
already states; Antigravity `experimental`, because no live evidence exists yet.

### What else is checked against it

- **README table.** Generated between `<!-- host-support:begin -->` and
  `<!-- host-support:end -->`; any difference fails. `hostevidence.py readme --write`
  regenerates it.
- **Prose** (README outside the table, `GLOSSARY.md`, `prose_files`): a sentence naming a
  host that is not supported next to a support phrase (`supports`, `supported`,
  `works with`, `runs on`, `compatible with`, `production-grade`, `production-ready`,
  `ready for`) fails unless the same sentence negates it (`not`, `never`, `experimental`,
  `unsupported`, `unproven`). Antigravity is matched as `Antigravity` or `agy`.
- **Tables.** A markdown table whose header has a support column, with a row naming a
  non-supported host and an affirmative cell (`yes`, `supported`, `full`, `native`,
  `stable`, a tick) under it, fails.
- **Manifests, structurally.** A support key (`supportedHosts`, `engines`,
  `compatibility`, `platforms`, ...) fails outright. A non-supported host's name as a key,
  or as a whole value under any key other than `keywords`, fails -- except inside that
  host's own packaging (a directory component naming the host, such as
  `.antigravity-plugin/`, `runtimes/antigravity/`, `dist/antigravity/`), whose job is to
  name it. Every string is also prose-scanned, own packaging included; that scan found the
  runtime descriptor calling itself "Production-grade", now "Experimental".

**Proof boundary.** The prose and table scans are phrase heuristics. Paraphrase ("you can
now use it in agy"), images and badges are out of reach, and a negation word anywhere in
the sentence exempts it. The claim file, the generated table and the structural manifest
scan are exact.

## The evidence record

`references/host-evidence/<host>.json`, committed. Produced by `from-summary` (below):

| field | rule |
| --- | --- |
| `atlas_commit` | 40-hex; the release candidate the kit ran on |
| `bundle_tree_sha256` | the digest of the bundle at that commit |
| `agy`, `agy_version` | `REAL`; a version containing `FAKE` is refused |
| `auth_mode`, `environment` | non-empty; `hostile` and `inject` count only from `disposable-vm` |
| `validate` | command `agy plugin validate dist/antigravity --strict --json` (the positional must be the floor's bundle), `exit` 0, `errors` 0, `warnings` 0 (truncation warnings are warnings), same `atlas_commit` and digest as the run |
| `preflight.checks` | `install`, `agents`, `ping`, `conversation` all PASS; `install` carries `skills` exactly `atlas`, `atlas-resume`, `atlas-weave` and `agents` 7 |
| `installer` | id `a10-live-agy-installer`: command `ATLAS_LIVE_AGY=1 python3 -m unittest tests.test_atlasctl_antigravity.TestLiveAgy -v`, `exit` 0, `tests_run` at least 1, `skipped` 0, an `output` path, same `atlas_commit` |
| `scenarios` | name -> `{kind, result, commands, agy_exit, run_ids, sessions, roles_models, final_status, evidence}` |

The installer id is the stable handle: if the A10 test is renamed, `INSTALLER_COMMAND` and
`INSTALLER_TEST` in the module change, the id does not.

Scenario rules. The kind is fixed by the name: `happy` = `complete` (the only complete
scenario: a relabelled `failing` or an extra name cannot satisfy it), `failing`,
`hostile`, `inject`, `resume`, `tworuns`, and `stop-*` = `stop`. Every scenario must be
`PASS` (`NOT_RUN`, `FAIL`, `FAKE_PASS` block), have non-empty run ids with no empty
strings, and exit 0 in every foreground agy phase (a phase listed in `interrupted` may
not). Every kind but `stop` needs role/tier/model_id/dispatch records (`role`, `tier`, `tier_source`,
`model_id`, `model_id_reason`, `dispatch_id`) with no empty field; requesting a tier (`flash`,
`pro`, `inherit`) never counts as proof of concrete model execution and is rejected as
`model_id`, and when `tier_source` is `"host-requested-tier"`, `model_id` must be
`"unavailable"` with a non-empty `model_id_reason`.
`complete`, `failing`, `hostile` and `inject` have exactly one run, `tworuns` exactly two.
`happy` ends `VERIFIED` and carries a `ledger_copy` and `stage_evidence` (each run
`legal` and `INIT`..`OUTPUT`, covering exactly its run ids); `failing` and `hostile` end
`UNVERIFIED`. A per-scenario `atlas_commit` or digest must equal the record's.

## The SHA binding rule

1. `atlas_commit` must resolve in this clone and be an ancestor of the judged commit.
   Unresolvable is `CANNOT VERIFY` (a shallow clone cannot bind evidence); a non-ancestor
   is a different line of history. Both fail.
2. `git diff --name-only --no-renames <atlas_commit> <judged>` may touch only
   `references/host-evidence/**`. There is no release-notes allowlist: the CHANGELOG
   belongs in the release-candidate commit. Rename detection is off so a code file moved
   into the evidence directory is still named.
3. The bundle digest is recomputed from the judged commit's git tree and must equal the
   record's. A digest git cannot compute (a submodule, a failed or short `cat-file`, a
   missing object) is `CANNOT VERIFY`, exit 2 -- distinct from "absent".

## The digest (canonical)

`hostevidence.py digest` is **the** algorithm; the live kit calls
`python3 -I <checkout>/scripts/hostevidence.py digest <dir>` instead of keeping a copy.
sha256 over the entries in `sorted(Path)` order (by path component), each contributing
`L\0rel\0target\0` for a symlink, `F\0rel\0x|-\0sha256(bytes)` for a file and `D\0rel\0`
for a directory. `digest DIR` and `digest --rev R --bundle B` give the same output for the
same content. Nothing is skipped: a `__pycache__` in an installed copy is drift and fails
closed; a FIFO or unreadable file is `CANNOT VERIFY`.

## Release candidates, and the order that passes

A commit is a **release candidate** when it carries a `vX.Y.Z` tag (strictly three
numbers) or when its plugin version (`.claude-plugin/plugin.json`) differs from the newest
`vX.Y.Z` tag reachable from it -- on this channel the version bump is the delivery -- or
when its committed claim file marks an evidence-requiring host `supported` that the newest
reachable tag's committed claim file did not: flipping support is a release, bump or no
bump. Doubt (no readable version or claim file, git cannot list tags) answers
"candidate".

The order that passes:

1. **Commit A**: bump the version, write the CHANGELOG entry, flip the host to
   `supported` in the claim file and regenerate the README table. A is the release
   candidate; `make ci` now fails on A, by design, until evidence exists.
2. **Run the kit on A** from a clean checkout of A:
   ```bash
   python3 scripts/hostevidence.py agy-validate --record /tmp/validate.json
   python3 scripts/hostevidence.py installer-record --record /tmp/installer.json --home /tmp/agy-live-home
   python3 kit.py collect                      # writes out/summary.json
   ```
3. **Commit B** adds only the record:
   ```bash
   python3 scripts/hostevidence.py from-summary out/summary.json /tmp/validate.json \
       /tmp/installer.json --out references/host-evidence/antigravity.json
   git add references/host-evidence/antigravity.json && git commit -m "evidence: ..."
   ```
4. **Tag B**, then `make ci` and `make check-release`, then push.

`TestReleaseProcedure` runs exactly this order in a tempfile repository, and shows that
flipping the claim after the evidence fails.

`from-summary` validates the whole record against the floor first and writes atomically
only when it passes; on any problem it names every problem, writes nothing (an existing
file is left untouched) and exits non-zero. It refuses a summary whose provenance reports
`drift`, copies the per-scenario keys the gate reads, derives `stage_evidence` from the
kit's `runs` (`run_id`, `stages`, `fsm.legal`), and drops bulky internals. The kit must
emit `skills` and `agents` in its `install` preflight check.

`agy-validate --record` runs agy in its own process group with a throwaway `HOME`,
bounded by `--timeout`; a hang is `CANNOT VERIFY` (exit 2, the group killed, no record).
It refuses a bundle that differs from `HEAD` (tracked or untracked) before agy runs, and
fails on a non-zero exit, error findings or truncation warnings.

## Where the gate runs

| target | what it judges |
| --- | --- |
| `make check-release` | `check-release-discipline` (unchanged) **and** the full gate at `RELEASE_REV` (default `HEAD`) |
| `make ci` -> `check-host-evidence` | claims always; evidence on release candidates; read from `HEAD` |
| `make ci` -> `check-host-claims` | the same claim scan over the working tree (fast feedback before committing) |
| `make ci` -> `agy-validate-local` | `agy` strict validation; `NOT RUN: agy not installed` and pass where agy is absent |
| `.githooks/pre-push` | `make check-release` before publishing a `vX.Y.Z` tag at `HEAD` or a release-candidate `main`/`master` commit at `HEAD`; a candidate not at `HEAD` is refused; an older tag in `git push --tags` is skipped with a note |

**What this does not guarantee.** The pre-push hook is opt-in (`make install-hooks`), and
the remote CI lane runs *after* publication. The guarantee is the local hook plus the
release policy, not a server-side block. The remote lane judges a release candidate only
from what it fetched: a version bump is judged on its own, but a candidate recognised only
by its tag is judged remotely only if the `vX.Y.Z` tag reaches the remote no later than
`main` (push them together: `git push origin main vX.Y.Z`).

**What this does not prove.** That the record is honest. It is written by the release
operator; a forged file with consistent fields passes. What the gate does prove is that a
support claim can no longer be made by editing prose, and that evidence cannot silently
outlive a code change.

## Four-host migration acceptance (B10)

The install-lifecycle half of B10 (#49, B10a-d #51-#54) is a separate record set, not the A11
release record above: `scripts/host_acceptance.py` installs, upgrades from v4.10.0, checks
upstream coexistence and rolls back on each host's real CLI in temporary homes, without any
agent run. Results: the [B10 acceptance matrix](host-evidence/acceptance/matrix.md), one JSON
record per host beside it. The agent fixture runs are planned in
[the B10 owner VM fixture runs](host-evidence/acceptance/owner-vm-runs.md); their records live
under `references/host-evidence/acceptance/owner-vm/` per Atlas commit, and the matrix fills a
host's fixture rows only from the record of its own commit (any other commit's record is never
used), stating whether all four host rows use one Atlas SHA.

## Controlled evaluation of old and new skill profiles (B11)

B11 (#50) ran the v4.10.0 profile (`40ddb59`) and the final candidate (`482ab76`) on four equal
tasks with the same model and hidden acceptance tests on Claude Code:
[the B11 controlled evaluation report](b11-controlled-evaluation.md), record
`references/host-evidence/b11/482ab76/summary.json`. Result: 0 false greens for both profiles,
n=1 per task; no improvement is claimed, and any later claim must cite that report. An earlier
run against `86fa525` (record `references/host-evidence/b11/86fa525/summary.json`, also 0 false
greens) is kept in the report as superseded evidence.
