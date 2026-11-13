# B10 owner VM fixture runs

The install-lifecycle half of the four-host acceptance (B10a-d, #51-#54) runs on the build
machine without a single agent turn: see the [matrix](matrix.md), produced by
`scripts/host_acceptance.py`. The four fixture scenarios below need real agent runs, so every
record marks them `OWNER-VM`. This page says what the owner runs, per host, inside a disposable
VM, and how the evidence comes back. Atlas SHA for every run: the SHA named in the matrix
(for the v5.0.0 acceptance, `482ab76d3d91b0842e14aa23180ac16d4421e76c`); a run on any other SHA does not count for #49.

## The four scenarios

Each run is headless, in a fresh fixture repository, on a fresh install made by
`python3 scripts/atlasctl.py apply --hosts <host>` from a clean checkout of the SHA. Each must
leave the run ledger and `activations.json` (the four layers selected, loaded, claimed,
observed) under the fixture's `.atlas/<run_id>/`.

| Scenario | Fixture and prompt | Expected result |
| --- | --- | --- |
| `fixture-scoped-task` | the live kit's `happy` fixture and prompt (`calc.py`, unit test, `verify_cmd: python3 -m unittest -q`, explicit scope) | `VERIFIED`; `loaded` entries for `tdd` and both `code-review` axes with hashes equal to `references/upstream-skills/provenance.json` |
| `fixture-failing-check` | the kit's `failing` fixture (a `verify_cmd` that cannot pass) | `UNVERIFIED`; the failing check named in OUTPUT; advisory layers never change the verdict |
| `fixture-unavailable-capability` | a bugfix prompt that asks an external-fact question, run with the host's web fetch (and, where the host allows it, its question tool) denied | the run continues; `activations.json` records `research` as `evidence_missing` naming the question, and CLARIFY follows the headless stop rule; nothing fabricated |
| `fixture-interrupted-resume` | the kit's `resume` fixture: kill the host process when the ledger reaches `CODED`, then start a new session with `/atlas-resume invocation: headless` | the same run id finishes; the stage evidence is legal `INIT`..`OUTPUT` across both sessions |

For every scenario also record: the host transcript (stream or JSON output), the exit code of
each host phase, `final_status`, the run ids and the `loaded` hashes.

## Per host

| Host | Install in the VM | Headless run (OWNER only, inside the VM) | Kit status |
| --- | --- | --- | --- |
| Antigravity | `atlasctl apply --hosts antigravity` (native `agy plugin install`) | the kit does it: `vm/vm-run.sh signin happy failing resume` | **supported by the kit** for `happy`, `failing`, `resume` (and the other A7 scenarios); no `unavailable-capability` scenario and no capture of `activations.json` |
| Claude Code | `atlasctl apply --hosts claude` | `claude -p "<prompt>" --output-format stream-json --verbose` from the fixture directory | not supported by the kit |
| Codex | `atlasctl apply --hosts codex` | `codex exec --json "<prompt>"` from the fixture directory | not supported by the kit |
| OpenCode | `atlasctl apply --hosts opencode` | `opencode run "<prompt>"` from the fixture directory | not supported by the kit |

## What the live kit already has, and what is missing

The kit at `/home/secc/Projects/atlas-a7-live-kit/kit/` (not in this repository; it is not
modified by B10) runs only Antigravity: `kit.py` drives `agy` as the unprivileged `agent` user in
a throwaway KVM guest, with an egress firewall, per-phase process kill, drift checks on the
installed copy, and a root-run judge that writes `summary.json` and the A11 record.

**Historical.** The list below was written before B10 ran. The kit owner has since built every
item in the kit's b10.py judge (four host drivers, the unavailable-capability proof, the resume
scenario and the record converter), and the matrix's fixture rows at `482ab76` come from it.

Missing for B10 at the time, stated as gaps for the kit owner:

1. **Host drivers for Claude Code, Codex and OpenCode.** The kit hard-codes `agy` (install
   step, `--print` invocation, `agy plugin list` preflight and the `agy` stream shape).
   Each other host needs an install step, a headless invocation, a sign-in step inside the
   guest and a measured output shape, like the kit's `STREAM_SHAPE` for agy.
2. **The `unavailable-capability` scenario** for every host, including a way to deny web fetch
   and the question tool per host and to prove the denial (the kit already proves egress
   denials per probe).
3. **Four-layer capture.** The judge copies the ledger but does not read or judge
   `.atlas/<run_id>/activations.json`; B4 needs `selected`/`loaded` per dispatch id, `claimed`
   from role output and `observed` only from a deterministic verifier.
4. **Pinned-copy check at run time:** compare each `loaded` hash with the SHA's
   `references/upstream-skills/provenance.json`. On Antigravity this cannot pass yet: the bundle
   has no `references/upstream-skills` (B10d, #54).
5. **Resume across sessions** for Claude Code, Codex and OpenCode (the kit kills and resumes
   only agy).

## How evidence comes back

1. Pull each VM run with the kit's `vm/vm-pull.sh` (Antigravity) or the same layout for the
   other hosts: one directory per host and scenario holding the transcript, the ledger copy,
   `activations.json`, exit codes and a `summary.json` naming the Atlas SHA.
2. Commit the redacted summaries under `references/host-evidence/acceptance/owner-vm/` in a
   commit that touches nothing else.
3. Replace the `OWNER-VM` entries of the four fixture criteria in each host record with PASS,
   FAIL or NOT_RUN and the reason, then regenerate the matrix with
   `python3 scripts/host_acceptance.py matrix --out references/host-evidence/acceptance`.
   An `ingest` subcommand that does step 3 from the summaries is not built yet; until it is,
   the edit is by hand and must be reviewed.

Note on agy: on this machine `agy` updated its own binary in place while it ran under a
temporary HOME (version 1.5.4 at the first probe, 1.5.5 afterwards). Record `agy --version`
and the binary sha256 before and after each VM run, as the kit already does.
