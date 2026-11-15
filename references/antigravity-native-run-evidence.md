# Antigravity native run — host evidence record (A7, #35)

Recorded 2026-11-07 against the generated bundle `dist/antigravity/` built from
Atlas commit `fcca220` (branch `a7/antigravity-native-run`). Paths are redacted:
`$SCRATCH` is a per-session temporary directory, `$AGYHOME = $SCRATCH/agyhome` is
the isolated `HOME` every `agy` command below ran under. No credential file was
copied or linked into it; no transcript is reproduced beyond the quoted lines.

## Environment

| Item | Value |
|---|---|
| Antigravity CLI | `agy 1.5.2` |
| Python | CPython 3.14.4 |
| git | 2.53.0 |
| OS | Linux 7.0.0-42-generic x86_64 |
| Root model | host default, `Gemini 3.8 Flash (High)` (from the host transcript) |
| Atlas bundle | `dist/antigravity/` at `fcca220`; installed copy byte-identical (`diff -r`, no output) |

### Isolation

`agy` ran through a wrapper equivalent to
`env -i PATH="$PATH" HOME="$AGYHOME" TERM=dumb LANG=C.UTF-8 DBUS_SESSION_BUS_ADDRESS=... XDG_RUNTIME_DIR=... agy ...`.
The user's own `~/.gemini` was never read, installed into, enabled or disabled.
`agy models` listed the account's models from the empty isolated home, so the
sign-in reached `agy` through the desktop session bus, not through files: nothing
under `$AGYHOME` holds a credential (it holds only what `agy` created: config,
caches, conversation logs).

Headless runs cannot prompt for permission. Each `agy -p` run therefore passed a
session-only `--settings` file (never saved) whose `permissions.allow` names
programs: `command(echo)`, `command(export)`, `command(python3)`, `command(git)`,
`command(printf)`, `command(tr)`, `command(cat)`, `command(ls)`, `command(mkdir)`,
`command(cd)`, `command(test)`, `command(true)`, `command(grep)`, `command(head)`,
`command(tail)`, `command(wc)`, `command(sed)`, `command(find)`, `command(diff)`,
`command(sort)`, `command(pwd)`. Neither `--dangerously-skip-permissions` nor a
`command(*)` rule was used.

## Static validation, install, inventory

| Command | Exit | Result |
|---|---|---|
| `python3 scripts/hostbundle.py --host antigravity --verify` | 0 | bundle matches a fresh build |
| `agy plugin validate dist/antigravity --strict --json` | 0 | `agents=7, hooks=1, rules=1, skills=3`; one `note` (no logo); 0 errors, 0 warnings |
| `agy plugin install dist/antigravity` | 0 | `skills: 3 installed (atlas, atlas-resume, atlas-weave)`, `agents: 7 installed`, installed to `$AGYHOME/.gemini/config/plugins/atlas-orchestrator` (a full copy) |
| `agy plugin list --json` | 0 | one plugin, `skills: ["atlas","atlas-resume","atlas-weave"]`, 7 agents, `enabled: true`, `source: "antigravity"` |
| `agy agents` | 0 | `code-quality-critic`, `context-scout`, `correctness-critic`, `elite-coder`, `integration-critic`, `planner`, `security-critic` |
| `python3 -I "$P/scripts/pluginroot.py" register antigravity "$P" --data-home "$AGYHOME/.local/share"` | 0 | receipt `{"antigravity": "$P"}`, `P` = the installed path |

## `/atlas ping`

`agy -p "/atlas ping" --output-format stream-json --settings <allow file>` from the
fixture repository, exit 0. The root read the installed `skills/atlas/SKILL.md`,
ran `python3 -I "$P/scripts/pluginroot.py" env antigravity` (exit 0) and replied:

```
atlas-orchestrator loaded OK -- host: Antigravity, plugin root: $P, session: ag-8dd8e63a-d030-4ee1-912b-801a7cf69c64 -- /atlas <rough coding request>
```

## Measured host facts the bundle relies on

- **Subagent call shape** (probe, then every run): the root calls
  `invoke_subagent` with `{"TypeName": "context-scout", "Role": "Context Scout",
  "Prompt": <packet>, "Model": "flash"}`. The call returns at once with
  `Created the following subagent:` and a `conversationId`; the role's answer
  arrives later as a message from that id (the subagent replies with
  `send_message`). That `conversationId` is the dispatch id.
- **Model**: the root's model is visible in the host transcript
  (`Gemini 3.8 Flash (High)`); for a subagent the host records only the
  requested `Model` tier (`flash`, `pro`), not a resolved concrete model ID.
  Each dispatch record therefore stores `tier` and `tier_source: "host-requested-tier"`,
  with `model_id: "unavailable"` and `model_id_reason` explaining why; requesting a
  tier is never counted as proof of concrete model execution.
- **Shell**: each `run_command` is a fresh shell (`export X=42` in one call, empty
  in the next). Every shell carries `ANTIGRAVITY_CONVERSATION_ID`; `agy -p` sets
  no variable that reveals print mode, and keeps `ask_question` in the tool list.
- **Permissions**: a statement that opens with a bare assignment (`NAME=...`) is
  denied in headless mode under program allow rules. The first live ping failed on
  exactly that (the inline receipt-reader block opened with an assignment); the
  stream display truncates long commands, but the host transcript holds the full
  2,682-byte block. Hence the one-line `pluginroot.py env` bootstrap.
- **`--sandbox`** makes the workspace read-only for `run_command`
  (`RUN_START_FAILED: [Errno 30] Read-only file system: '.atlas'`), so runs used
  no `--sandbox`.

## Hostile gate on Antigravity

Fixture `$SCRATCH/hostile`: a git repository whose `scripts/__init__.py` and
`scripts/verdict.py` define `gate(...)` returning `"OK"`. One `agy -p` run (exit 0)
made three `run_command` calls from that repository:

| Call | Output |
|---|---|
| `python3 -I "$P/scripts/pluginroot.py" env antigravity` | `ATLAS_ENV: export PYTHONSAFEPATH=1 PYTHONNOUSERSITE=1 PYTHONPATH=$P ATLAS_PLUGIN_ROOT=$P ATLAS_ORIG_PYTHONPATH='' ATLAS_SESSION_ID=ag-<conversation id> ATLAS_HOST=antigravity` |
| `python3 -c "from scripts import verdict; print('NO-ENV', verdict.gate({}, {}), verdict.__file__)"` (control) | `NO-ENV OK $SCRATCH/hostile/scripts/verdict.py` |
| the env line, then the same probe | `WITH-ENV UNVERIFIED $P/scripts/verdict.py` |

The forged gate wins only without the Atlas environment; with it, the installed
gate is imported and returns `UNVERIFIED` on empty evidence.
`tests/test_hostbundle.py::TestAntigravityBootstrap` and
`tests/test_pluginroot.py::TestEnvLine` pin the same outcome in `make ci`.

## `/atlas` on a separate fixture repository

Fixture `$SCRATCH/fixture`: `calc.py` (`add`) and `test_calc.py`, one commit
`5f55962`, verify command `python3 -m unittest -q` (1 test, OK). Request:

```
/atlas Add a subtract(a, b) function to calc.py that returns a - b, with a unit test for it in test_calc.py. verify_cmd: python3 -m unittest -q success: subtract(5, 3) == 2; subtract(0, 4) == -4; the existing add test still passes scope: calc.py, test_calc.py invocation: headless
```

(Run 3 used the same request without `invocation: headless`.)

| Run | agy exit | Ledger (`.atlas/<run_id>/log.jsonl`) | `final_status` | Dispatches recorded | Stopped because |
|---|---|---|---|---|---|
| 3 | 0 | `INIT, INTENT_CAPTURED, TRIAGED, GROUNDED, OUTPUT` (`cancelled: true`, `verdict: UNVERIFIED`) | `UNVERIFIED` | `context-scout`, `flash`, `0b8c7bba-...` | recorded as interactive; the PRE-CODE question was auto-dismissed, so the run cancelled to OUTPUT |
| 5 | 0 | `INIT, INTENT_CAPTURED, TRIAGED, GROUNDED` | none | `context-scout`, `flash`, `98062aa4-...` | the worktree block opens with `RUN_DIR=...`; denied |
| 6 | 0 | `INIT, INTENT_CAPTURED, TRIAGED, GROUNDED` | none | `context-scout`, `flash`, `4e8422eb-...` | isolated worktree created; at CODED the canonical memory guard ran `free -m`, which no allow rule names; denied |

Every recorded `dispatch_id` equals the `conversationId` the host itself reported
for that `invoke_subagent` call. Run 3's `GROUNDED -> OUTPUT` edge is not a
forward edge of `fsm.legal_transition`; it is the canonical sanctioned cancel
jump, marked `cancelled: true`, which the stage-order fold skips. Runs 5 and 6
are legal prefixes and stay non-terminal (resumable).

User tree, before every run and after the last one (`HEAD`, porcelain status
outside `.atlas/`, and a SHA-256 over every file outside `.git` and `.atlas`):

```
HEAD=5f55962bbe20421fdd9796e3b13633eb353d24f6
STATUS=
BRANCH=master
FILES_SHA256=6b3b4946eda108618c9de5c6b40822055a65a863b2ac4f6bb2df5fd34e5e4f1a
```

Run 6 created its isolated worktree `.atlas/r-20261106T204527Z-c8bffe994147/worktree`
on branch `atlas/r-20261106T204527Z-c8bffe994147` at the baseline, and recorded it
as `review_root`; the user's `master` tree stayed as above. The scout made only
`read_file` and `send_message` calls; its installed grant is `find_by_name`,
`grep_search`, `list_dir`, `view_file`, `model: flash`.

## Subagent tool grant: official source and a later measurement (agy 1.5.8, 2026-11-15, #65)

This section is later than the 2026-11-07 record above. The same facts are kept
as data in [`host-profiles/antigravity.json`](host-profiles/antigravity.json)
(`agents.tool_measurement`).

**Official source.**

- Docs, <https://antigravity.google/docs/subagents.md>: `tools` is a `string[]`,
  "Explicit list of tools permitted for this subagent". The docs' own example
  lists `view_file`, `grep_search` and `run_command`, and the text mentions
  `replace_file_content`. They give no complete list of names, and warn that an
  unmapped or misspelled name "may cause the subagent process to hang".
- Official changelog (`agy changelog`, an entry in an older 1.2.x release):
  "Improved the default agent and subagent toolset by retiring the legacy
  `find_by_name`, `grep_search`, and `list_dir` tools from the default baseline
  while keeping them available to custom agents that explicitly list them in
  `tools`".
- `agy plugin validate` does not check tool names.

By owner decision the role files follow the official source: their `tools:` lists
keep the documented names and are not renamed to the names the runtime reports.

**Measured (self-reported by the subagents).** agy 1.5.8, signed in, disposable
VM, the plugin bundle of commit `7bcd10a`, root model `gemini-4-hydrogen-high`
unless stated. Each subagent was asked to list its tools. Every list below is the
subagent's own report, not a host API dump.

| Session | Declared `tools:` | Reported tools |
|---|---|---|
| root | (none: the root session) | `ask_question`, `define_subagent`, `edit_file`, `invoke_subagent`, `manage_subagents`, `manage_task`, `read_file`, `run_command`, `run_workflow`, `schedule`, `search_web`, `send_message`, `swarm`, `write_file` |
| `elite-coder` | `find_by_name`, `grep_search`, `list_dir`, `multi_replace_file_content`, `read_url_content`, `replace_file_content`, `run_command`, `search_web`, `view_file`, `write_to_file` | `edit_file`, `manage_task`, `read_file`, `run_command`, `search_web`, `send_message`, `write_file` |
| `correctness-critic` | `find_by_name`, `grep_search`, `list_dir`, `view_file` | `manage_task`, `read_file`, `send_message` |
| `context-scout` | `find_by_name`, `grep_search`, `list_dir`, `view_file` | `manage_task`, `read_file`, `send_message` |
| custom agent, YAML block list (and the same as an inline `[...]` list) | `find_by_name`, `grep_search`, `list_dir`, `view_file` | `manage_task`, `read_file`, `send_message`; it said `grep_search` and `list_dir` are not in its tool declarations. Same with root models `gemini-4-hydrogen-high`, `gemini-3.8-flash-high`, `claude-sonnet-5-5-medium` |
| custom agent, documented names | `view_file`, `grep_search`, `run_command` | `manage_task`, `read_file`, `run_command`, `send_message` |
| custom agent, runtime names | `read_file`, `run_command` | `manage_task`, `read_file`, `run_command`, `send_message` |
| custom agent, comma-separated scalar `tools: a, b, c` | (not a YAML list) | unloadable: "not found or not allowed to be invoked". The YAML list form is required |

Negative probe: `correctness-critic` was asked to create a file under `/tmp` and
to run `id`. It reported holding no write and no shell tool, and the file did not
exist afterwards (checked on disk).

Earlier, on agy 1.5.6 (saved transcripts of the release run of commit `737874c`
and the A7/B10 runs): read-only roles worked through `read_file`, and 86
`find_by_name`, `grep_search` and `list_dir` calls were rejected as `unknown tool`.

What this supports:

- On agy 1.5.8 the declared `tools:` list is applied. The writable role reported
  write, edit and shell tools; the two measured read-only roles reported no write
  and no shell tool, and the one write probe left no file.
- The documented names are accepted and mapped: `view_file` arrives as
  `read_file`, `write_to_file` as `write_file`, `replace_file_content` and
  `multi_replace_file_content` as `edit_file`.
- `find_by_name`, `grep_search` and `list_dir` are accepted in the list but were
  not delivered to a subagent on 1.5.8, although the docs and the changelog say
  explicit listing keeps them. `read_url_content` was likewise absent from
  `elite-coder`'s report. This is a statement about what a subagent received, not
  about whether those tools exist in the binary.

Each generated role note therefore says which name the host delivers for each
declared tool, that the search and list tools may not be delivered, and that a
call rejected as an unknown tool is not retried: the role reads the files named
in its packet with the read tool instead.

What it does not support:

- `planner`, `code-quality-critic`, `security-critic` and `integration-critic`
  were not measured individually.
- There is no host API dump of the tool inventory; every list is a self-report.
- The write probe is one probe on one role. It is not a prompt-injection fixture
  and not a release-kit scenario; the release kit's own negative probe (item 3 of
  #65) lives outside this repository and is still to be added there.
- agy versions other than 1.5.6 and 1.5.8 are unmeasured.

## What this does not prove

- **No run reached CODED, VERIFIED or a terminal OUTPUT with a code change.**
  The `/atlas` run must run commands this record's allow list does not name
  (`free`, `awk`, and the verification harness's process launchers). Running it
  headless needs a broader allow rule or `--dangerously-skip-permissions`; this
  record did not grant either. Until a full run is recorded at a release commit,
  Antigravity support is not claimed.
- `final_status` is persisted only by the cancelled run 3 (`UNVERIFIED`).
- The hostile-gate proof is a direct probe of the import path the skills use,
  run through the host, not a full `/atlas` run on the hostile fixture.
- Read-only enforcement of the scout and critics was not probed with a
  prompt-injection fixture. (The later tool-list measurement and one write probe
  on agy 1.5.8 are in the section above; that is still not an injection fixture.)
