# Release host evidence

A release may claim a host as **supported** only when that claim is backed by evidence
bound to the release commit. This page covers the claim file, the evidence record, the
SHA binding rule, how a record is produced from the live kit, and where the gate runs.
Ticket: A11 (#39), parent WP-A (#27). Implementation: `scripts/hostevidence.py`, tests:
`tests/test_hostevidence.py`.

## The claim file

[`host-support.json`](host-support.json) is the only place a support level is stated:

| key | meaning |
| --- | --- |
| `hosts` | `{host: "supported" \| "experimental" \| "unsupported"}` for `claude-code`, `codex`, `opencode`, `antigravity` |
| `evidence_required` | hosts that need **live** evidence when supported, each with its `bundle` directory and its `required_scenarios` |
| `manifests` | glob patterns of every manifest that could speak about a host; each must match at least one file |
| `display_names` | the names the README table prints |

Initial values (2026-11-07): Claude Code, Codex and OpenCode `supported`, as the README
already states; Antigravity `experimental`, because no live evidence exists yet. Which
hosts need live evidence is data: today only `antigravity` is listed.

### What else is checked against it

- **README table.** `README.md` carries a table generated between
  `<!-- host-support:begin -->` and `<!-- host-support:end -->`. Any difference from
  `python3 scripts/hostevidence.py readme` fails; `readme --write` regenerates it.
- **README prose.** Outside the table, a sentence that names a host the claim file does
  NOT mark supported, next to a support phrase (`supports`, `supported`, `works with`,
  `runs on`, `compatible with`, `production-grade`, `production-ready`, `ready for`),
  fails unless the same sentence negates it (`not`, `never`, `experimental`,
  `unsupported`, `unproven`). Antigravity is matched as `Antigravity` or `agy`.
- **Manifests.** Every string in every file matched by `manifests` is scanned the same
  way, and a structural support key (`supportedHosts`, `engines`, `compatibility`,
  `platforms`, ...) is refused outright. A host's own manifest (for example
  `.antigravity-plugin/plugin.json`) and a host name in `keywords` are packaging, not a
  support claim: they let the host load the plugin and say nothing about how well it
  runs. The scan found one real overclaim when it was introduced: the Antigravity
  runtime descriptor called itself "Production-grade"; it now says "Experimental".

Proof boundary: the prose scan is a phrase heuristic. It catches the direct claims above;
it does not understand paraphrase, and a negation word anywhere in the sentence exempts
it. The table and the claim file are exact; the prose scan is a tripwire.

## The evidence record

For each host that is `supported` and listed in `evidence_required`,
`references/host-evidence/<host>.json` must exist:

```json
{
  "atlas_commit": "<40-hex release-candidate commit>",
  "bundle_tree_sha256": "<kit digest of the bundle at that commit>",
  "agy_version": "…", "auth_mode": "…", "environment": "disposable-vm",
  "validate": {"command": "agy plugin validate dist/antigravity --strict --json", "exit": 0,
               "atlas_commit": "<same commit>", "bundle_tree_sha256": "<same digest>"},
  "scenarios": {
    "happy": {"kind": "complete", "result": "PASS", "commands": {}, "agy_exit": {},
              "run_ids": ["r-…"], "sessions": ["…"],
              "roles_models": [{"role": "elite-coder", "model": "…", "dispatch_id": "…"}],
              "final_status": ["VERIFIED"], "evidence": ["out/happy.…"]}
  }
}
```

The gate refuses the record when any of these hold:

- a top-level key is missing, `atlas_commit` is not 40-hex, the digest is not 64-hex, or
  `agy_version`, `auth_mode` or `environment` is empty;
- `validate.exit` is not exactly `0`, or `validate.command` is not
  `agy plugin validate [<bundle>] --strict --json` (no other flag);
- `validate.atlas_commit` or `validate.bundle_tree_sha256` differs from the record's:
  **strict validation and the full native run must be proved on the same release
  candidate**;
- any scenario is `NOT_RUN` or `FAIL` (or anything but `PASS`), lacks one of `kind`,
  `result`, `commands`, `agy_exit`, `run_ids`, `sessions`, `roles_models`,
  `final_status`, `evidence`, has a dispatch without `role`, `model` or `dispatch_id`, or
  names its own `atlas_commit`/`bundle_tree_sha256` different from the record's;
- no scenario of kind `complete` passed with non-empty `run_ids`, `final_status`
  VERIFIED and a complete dispatch record;
- a scenario in `required_scenarios` is absent. For Antigravity these are the A8 set:
  `failing`, `hostile`, `inject`, `resume`, `tworuns`, `stop-scope`, `stop-acceptance`,
  `stop-permission`.

## The SHA binding rule

1. `atlas_commit` must resolve in this clone and be an ancestor of `HEAD` (or `HEAD`).
   An unresolvable commit is reported as `CANNOT VERIFY` (a shallow clone cannot bind
   evidence); a non-ancestor is reported as a different line of history. Both fail.
2. `git diff --name-only --no-renames <atlas_commit> HEAD` may touch only
   `references/host-evidence/**` and the release notes (`CHANGELOG.md`). Any other path
   means the evidence describes a different artifact; the gate names every such path.
   Committing the record on top of the evidenced commit is therefore the normal flow.
3. The bundle digest is recomputed from **HEAD's git tree** (never the working tree) with
   the live kit's algorithm and must equal `bundle_tree_sha256`: sha256 over the entries
   in `sorted(Path)` order (by path component), each contributing
   `L\0rel\0target\0` for a symlink, `F\0rel\0x|-\0sha256(bytes)` for a file and
   `D\0rel\0` for a directory, `rel` relative to the bundle root.
   `python3 scripts/hostevidence.py digest` prints it.
4. While any evidence is required, the working tree must be clean: the gate reads the
   claim file, README and record from disk, and a release is a commit, not a checkout.

What this does not prove: that the record is honest. It is written by the release
operator; a forged file with consistent fields passes. What it does prove is that a
support claim can no longer be made by editing prose, and that evidence cannot silently
outlive a code change.

## Producing a record from the live kit

On the release-candidate commit, with a clean checkout:

```bash
python3 scripts/hostevidence.py agy-validate --record /tmp/validate.json
python3 kit.py collect                       # the live kit writes out/summary.json
python3 scripts/hostevidence.py from-summary out/summary.json /tmp/validate.json \
    --out references/host-evidence/antigravity.json
git add references/host-evidence/antigravity.json && git commit -m "evidence: …"
```

`agy-validate --record` runs `agy plugin validate <bundle> --strict --json` with a
throwaway `HOME` (the operator's host configuration is never read or written), refuses a
bundle that differs from `HEAD`, and records the command, exit code, error and warning
counts, `atlas_commit` and the bundle digest. `from-summary` copies the kit's provenance
(`atlas_commit`, `bundle_tree_sha256`, `agy_version`, `auth_mode`, `environment`) and the
per-scenario keys the gate reads (dropping bulky internals such as `runs` and `stream`),
refuses a summary whose provenance reports `drift`, and warns on stderr about every
problem the gate would raise. Then flip the host to `supported` in the claim file,
regenerate the README table, and run `make check-release`.

## Where the gate runs

| target | what it judges |
| --- | --- |
| `make check-release` | `check-release-discipline` (unchanged) **and** the full gate against `HEAD` |
| `make ci` → `check-host-evidence` | claims and README drift always; the evidence half only when `HEAD` carries a `v*` tag |
| `make ci` → `agy-validate-local` | `agy` strict validation of the bundle; prints `NOT RUN: agy not installed` and passes where `agy` is absent |
| `.githooks/pre-push` | `make check-release` for every `v*` tag pushed (the tag must point at the checked-out `HEAD`) |

Why `make ci` judges evidence only on tagged commits: once a host needing evidence is
supported, every commit after the evidenced one fails the evidence half by design. Run
unconditionally, `ci` would be red for the whole time between releases, and a gate whose
normal answer is "no" stops being read. The release policy runs `make ci` after tagging,
so every release commit is still judged in full, locally and on the remote lane.
