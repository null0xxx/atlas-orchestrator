---
name: atlas-resume
description: Use at session start (and after compaction) to resume an interrupted atlas-orchestrator run — whether a single-change `atlas` run or a multi-node `atlas-weave` graph run. If the cwd holds an unfinished `.atlas/<run_id>/` ledger, pick up from the durable on-disk state instead of restarting. Safe no-op when there is no `.atlas/` here.
---
> **Antigravity host bundle (generated, do not edit).** Built by `scripts/hostbundle.py` from the canonical `skills/atlas-resume/SKILL.md` and `references/host-profiles/antigravity.json`. The text below is the canonical Claude Code source; on this host read its tool names through this list.

- `Agent` → `invoke_subagent`
- `AskUserQuestion` → `ask_question`
- `Bash` → `run_command`
- `BashOutput` → no equivalent on this host: run the command in the foreground with `run_command` and wait for it to finish (there is no verified background-poll tool). A result you did not see finish is not available, and is never a pass
- `Edit` → `multi_replace_file_content` / `replace_file_content`
- `Glob` → `find_by_name` / `list_dir`
- `Grep` → `grep_search`
- `Read` → `view_file`
- `SendMessage` → no equivalent on this host: there is no verified way to resume a subagent; re-dispatch a narrower task with `invoke_subagent` instead
- `Skill` → no equivalent on this host: to use a skill, read its `SKILL.md` with `view_file`
- `TodoWrite` → no equivalent on this host: do not track TODOs; the on-disk run ledger is the progress record
- `WebFetch` → `read_url_content`
- `WebSearch` → `search_web`
- `Write` → `write_to_file`

Where the canonical text says only the Claude Code names are real tools and calls every other name "fabricated and banned", that rule reads differently on this host: the tools you call are the Antigravity names on the right of the list above, and the Claude Code names are vocabulary to translate, never names to call. A tool listed as having no equivalent must not be imitated; follow the instruction given for it. Names the canonical text bans outright stay banned.

- Dispatch: Agent(subagent_type="atlas-orchestrator:<role>", prompt=<packet>) means: call invoke_subagent with TypeName set to <role> (an agent this plugin ships under agents/), Prompt set to the same task packet, Role set to a short display name and Model set to the model in that agent's frontmatter.
- Paths such as `scripts/...` and `references/...` are relative to this plugin's root, the directory holding `.antigravity-plugin/plugin.json`.
- Status: This bundle passes agy's static loader check (`agy plugin validate --strict`). Measured live on agy 1.5.2: native install, `/atlas ping`, the environment bootstrap from the installed plugin root, the `invoke_subagent` call shape and per-dispatch records. A full native run through VERIFIED is NOT yet evidenced on this host; until it is, Antigravity support is unproven.

## Antigravity environment bootstrap -- do this before anything else

Measured on agy 1.5.2 (2026-11-07): each `run_command` starts a fresh shell, so an `export` in one call is gone in the next, and no hook can export into it. A headless run approves a shell command only through allow rules naming its programs (`command(<program>)`), and a statement that begins with a bare assignment (`RUN_DIR="$(...)"`) names no program and is denied: on this host write every such assignment as `export NAME=...` (for example `export RUN_DIR="$(python3 -m scripts.ctxstore run-dir .atlas "$ATLAS_SESSION_ID")"`), and prefer `view_file`, `grep_search` and `list_dir` to shell reads. So the canonical text's assumption that a SessionStart hook exported the environment does not hold here; establish it yourself:

1. At the start of every run (INIT, before the resume check) and for `ping`, run this command ONCE with the shell tool, from the target repository, replacing `<plugin root>` with the absolute path of the directory that holds `.antigravity-plugin/plugin.json`: the directory two levels above the `SKILL.md` you loaded (`<plugin root>/skills/<skill>/SKILL.md`), never the target repository. It takes the plugin root from the install receipt (host `antigravity`), never from the working directory, and refuses a receipt that does not name this install:

```
python3 -I "<plugin root>/scripts/pluginroot.py" env antigravity
```

2. If it prints `ATLAS-PRECONDITION-FAILED`, abort the run and report that line verbatim; never substitute a path. Otherwise the text after `ATLAS_ENV: ` is this run's environment line. **Begin EVERY later shell command** that runs `python3` or names `$ATLAS_SESSION_ID` / `$ATLAS_PLUGIN_ROOT` with that exact `export ...` statement, then a newline, then the command. Copy it unchanged; never edit it, never mint another in the same run, never derive the root from `git rev-parse` or `pwd`.
   Inside a quoted heredoc (`<<'PY'`) the shell expands nothing, so a `"$ATLAS_SESSION_ID"` written in Python source reaches Python as that literal text and the ledger refuses it (`SESSION_ID_UNSAFE`). Wherever the canonical text puts `$ATLAS_SESSION_ID` inside Python source, write the session id from your environment line instead (it is a short, quote-free token you hold); in shell words outside a heredoc (argv, paths) leave `$ATLAS_SESSION_ID` for the shell to expand.
3. `ping` on this host: run the block, then reply with the single line `atlas-orchestrator loaded OK -- host: Antigravity, plugin root: <root>, session: <session id> -- /atlas <rough coding request>` (root and session id filled in from the environment line), or with the `ATLAS-PRECONDITION-FAILED` line. This replaces the canonical ping reply below.
4. `invocation_form` on this host: you cannot see whether you were started with `agy -p` (measured: print mode sets no variable and keeps `ask_question` in the tool list, and a question asked there is auto-dismissed). Record `"headless"` when the request says `invocation: headless` (strip that clause from the intent) or when `ask_question` is not among your tools; otherwise `"interactive"`. Never infer it from silence.
   When it is `"headless"`, run the canonical **headless stop rule** (A4) before TRIAGED on EVERY run, also when the task looks clear and CLARIFY would be skipped: read the CLARIFY stage file's **Headless** bullet now, write every open question (or `[]`) as that bullet specifies with the file-writing tool to `.atlas/ambiguities-<session id>.json` in the target repository (in place of the canonical `/tmp` path), then run, environment line first:

```
python3 -m scripts.headless_gate check .atlas "$ATLAS_SESSION_ID" ".atlas/ambiguities-$ATLAS_SESSION_ID.json"
```

   Exit 3: the run stops at CLARIFY awaiting input; print the questions and the run id and END the run, changing nothing. Exit 0: continue to TRIAGED. Any other exit: stop and report the line verbatim. The ledger refuses to freeze a headless run that did not pass this gate.
5. Dispatch call shape (measured): `invoke_subagent` with arguments `TypeName` (the role, e.g. `context-scout`), `Role` (a display name), `Prompt` (the task packet) and `Model` (the role's frontmatter model, e.g. `flash`). The call returns at once with `Created the following subagent:` and a `conversationId`: that id is the dispatch id. The role's answer arrives later as a message from that `conversationId`; wait for it, never re-dispatch to poll, and never treat a missing answer as a pass.
6. Record every dispatch as soon as the host returns its id, from the target repository, with the environment line first:

```
python3 -m scripts.dispatchlog record .atlas "$ATLAS_SESSION_ID" --role <role> --model <model> --dispatch-id <dispatch id> --host antigravity
```

   `<model>` is the `Model` value you passed to `invoke_subagent` (the host reports no finer resolved model for a subagent). Never invent an id: a dispatch whose id you did not see returned is not recorded, and its result is not used.
   This host records host dispatch ids: where the canonical text binds activation records to a dispatch (the scout dispatch id at GROUNDED, each review critic's at VERIFIED Step 3), pass the id you recorded here for that dispatch.


# atlas-resume — on-disk run resumption (F1 / P11)

**Invoke this skill directly (`/atlas-orchestrator:atlas-resume`) whenever you suspect an unfinished run —
this manual invocation is the MANDATORY, load-bearing recovery path, never merely a backup to an
assumed-working hook.** A `SessionStart` hook (`hooks/session-resume.sh`) also exists and prints a
pointer when it finds an unfinished `.atlas/*/state.json`; a live probe against a real Claude Code
CLI empirically confirmed that hook's stdout does land in a started session's context (see
`probe/probe_cc_sessionstart_injection.sh`), but only for the `startup` source, on one CLI version,
via one throwaway scratch plugin — not a guarantee across every build, every one of the hook's five
registered sources, or every real user's plugin-loading configuration. Do not wait for that pointer
to appear before resuming by hand; run this skill on suspicion alone.

This is a **pure instruction**. It injects **no live state** — it only tells you *where the durable
ledger lives on disk* so you can find it yourself. atlas-orchestrator keeps its authoritative run state on
disk (never in context), because the full orchestrator prompt is **not guaranteed to survive
compaction**. This skill body IS re-injected at session start and after compaction, so it is the
reliable pointer back to that on-disk state. On the 256K models a multi-node run compacts often (the
root reads every node's return into its own context), but **on the 1M `k3`/Kimi-3 model compaction is
RARE** — this resumption then covers turn-kills and crashes more than compaction. It stays
load-bearing (correctness must survive it either way), just no longer the common path at 1M.

## What to do at session start

**Script-call convention** — every script call in this file (both paths below) runs as
`python3 -c "from scripts import <mod>; …"`. The Claude Code **SessionStart** hook
(`hooks/init-env.sh`) already exports `PYTHONPATH` (**set to** `${ATLAS_PLUGIN_ROOT}`, the plugin
root, **and nothing else**, so `from scripts import <mod>` resolves against the plugin rather than
against any directory the environment names; the ambient value is replaced, not
appended, and is preserved separately as `ATLAS_ORIG_PYTHONPATH` for the target's own build),
`PYTHONSAFEPATH=1` and `PYTHONNOUSERSITE=1`, all for the **REST OF THE SESSION**, before this skill's own body ever runs — this skill itself fires
at session start, so there is no earlier point a per-invocation prefix could be protecting
against. `PYTHONSAFEPATH=1` remains mandatory in that exported environment: the working directory
here is the user's own project, and without it that directory would outrank `PYTHONPATH`, letting
the project replace `scripts/ctxstore.py` or `scripts/resume.py` with its own. `PYTHONNOUSERSITE=1`
closes the channel the other two do not reach: `site` imports `usercustomize` from the user site
directory **at startup**, so a `usercustomize.py` planted through an ambient `$PYTHONUSERBASE` runs
inside the interpreter before any of this skill's own code does. **The claim stops there, narrower
than it used to read:** `$PYTHONHOME` relocates the stdlib itself and is **still open
session-wide**, so "cannot be steered by whatever the environment held" would be false — three of
the four resolution channels are closed, not all four. Do **not** add a
per-invocation prefix back: Kimi CLI's `${KIMI_SKILL_DIR}` token has no Claude Code equivalent and
is unbound here, so a reintroduced prefix would shadow the session's correct values with a broken
relative path instead of reinforcing them.

1. **Look in the current working directory only.** If there is **no `.atlas/` here, do nothing** —
   stop silently and proceed with the session normally.

2. **Decide graph-run vs single-change.** A **graph run** is one whose `.atlas/<run_id>/` holds a
   `plan.dag.json` (the `atlas-weave` outer machine), or a weave root stopped for input before its
   DAG exists (`machine.json` says `weave`; A4). A **single-change run** has only the
   `atlas` ledger (`state.json`, no DAG). **Plan the resume** (A2, #30) — never by modification
   time, never "the newest" run:
   ```
   python3 -m scripts.resume plan .atlas "$ATLAS_SESSION_ID"
   ```
   It prints one JSON decision:
   - `{"action": "none"}` — nothing resumable: **do nothing** and proceed normally.
   - `{"action": "resume", "run_id": R, "kind": K}` — exactly one unfinished run is owned by
     this session: continue R (path 3g for `kind: "graph"`, path 3s for `"single"`).
   - `{"action": "choose", "candidates": [...]}` — two or more of this session's runs, or only
     other sessions' runs, are unfinished. **Never pick one yourself.** Interactive: ask the user
     with `AskUserQuestion`, listing each candidate's `run_id`, `state`, `kind` and owning session, with
     "start fresh instead" as an option; a `foreign: true` candidate also needs the user's explicit
     yes to adopting it (see `--adopt-confirmed` below). Headless: resume NOTHING — print the
     candidates' `run_id`s and states, then continue with the session's own request (if any) as a
     fresh run. A headless caller that already knows which run it wants names it explicitly by
     appending `--run <run_id>` to the plan command; a foreign run still needs adoption consent.

### Graph run (atlas-weave) — re-derive the frontier by pure projection

3g. **The graph ROOT run** is the `run_id` the plan resumed or the user chose (never a task sub-run:
    `resume.is_task_subrun` excludes `${SESSION}/tasks/<id>`).

3g+. **Activate the selected run (A1, #29) before touching it.** Every `$ATLAS_SESSION_ID` call
    site resolves through the session's active-run pointer, which names the session's NEWEST run.
    Point it at the run you selected, or the stages below would read and write a different run:
  ```
  python3 - "<selected run_id>" <<'PY'
  import sys
  from scripts import ctxstore
  run_id = sys.argv[1]
  try:
      st = ctxstore.get_state(".atlas", run_id)
      owner = ctxstore.run_owner(st, run_id) if isinstance(st, dict) else "?"
      adopt = len(sys.argv) > 2 and sys.argv[2] == "--adopt-confirmed"
      ctxstore.activate_run(".atlas", "$ATLAS_SESSION_ID", run_id, adopt=adopt)
  except PermissionError as exc:
      print("RESUME_NEEDS_ADOPTION: %s" % exc)
      raise SystemExit(4)
  except Exception as exc:
      print("RESUME_REFUSED: %s" % exc)
      raise SystemExit(3)
  print("RESUMING run_id=%s%s" % (run_id, " (adopted from session %s)" % owner if adopt else ""))
  PY
  ```
    On `RESUME_REFUSED`, stop and report the line verbatim — a finished run cannot be resumed, and
    nothing else may be substituted. On `RESUME_NEEDS_ADOPTION` the run belongs to ANOTHER session,
    which may still be driving it: never adopt on your own. Interactive: ask the user, naming the
    run and its owning session; only on an explicit yes, re-run the block with `--adopt-confirmed`
    as the second argument. Headless: stop and report the line.

    **A weave root stopped for input** (A4, #32: `machine.json` says `weave` and `current_state` is
    `CLARIFY`): apply the same awaiting/answered check as in 3s below; once answered, continue this
    root at the weave's DECOMPOSED stage by going straight to its planner bullet — do NOT run
    `start_run`, the machine marker or the gate again (that would mint a new root) — and never as a
    single-change atlas run.

4g. **Reset the orphaned frontier.** Read `plan.dag.json`; `dag = resume.resume(dag)` — this resets
    every orphaned `RUNNING` job (its inner-atlas agent died with the turn) back to `PENDING` and
    clears its lease, WITHOUT `attempts++` and WITHOUT refunding gas (a compaction is not an agent
    failure, and the interrupted dispatch already spent its fuel — so re-dispatch stays gas-bounded
    and the run still provably halts). Terminal (`DONE`/`FAILED`) and `PENDING` jobs are untouched;
    no node is dropped. Write the reset DAG back with `ctxstore.write_artifact_atomic`.

5g. **Discard in-flight receipts (the lease no-rotation rule).** The lease token
    `f"{job_id}#{attempts}"` does NOT rotate across this reset (attempts is unchanged), so a receipt
    from the killed turn would still pass `scheduler.lease_valid` against the re-dispatched attempt —
    **ignore any such receipt.** Only receipts produced *after* this resume count.

6g. **Reset dirty worktrees.** Any per-node or union worktree left half-written by the killed turn is
    untrusted — remove it (`uniontree.cleanup` / `git worktree remove --force`); the re-dispatched
    node will re-create a clean one at its baseline.

7g. **Re-enter the outer machine.** Resume `/atlas-orchestrator:atlas-weave` at **SCHEDULE** (the frontier is now
    re-derived) with the **same** `run_id` and the same frozen packet + `success_criteria` (never
    re-derive them). Continue draining the pool → INTEGRATE → AGGREGATE → OUTPUT. Honor every gate:
    never auto-apply the union; stop at the OUTPUT gate exactly as a fresh run would.

### Single-change run (atlas) — the original path

3s. **The single-change run** is the `run_id` the plan resumed or the user chose.


3s+. **Activate the selected run (A1, #29) before touching it.** Every `$ATLAS_SESSION_ID` call
    site resolves through the session's active-run pointer, which names the session's NEWEST run.
    Point it at the run you selected, or the stages below would read and write a different run:
  ```
  python3 - "<selected run_id>" <<'PY'
  import sys
  from scripts import ctxstore
  run_id = sys.argv[1]
  try:
      st = ctxstore.get_state(".atlas", run_id)
      owner = ctxstore.run_owner(st, run_id) if isinstance(st, dict) else "?"
      adopt = len(sys.argv) > 2 and sys.argv[2] == "--adopt-confirmed"
      ctxstore.activate_run(".atlas", "$ATLAS_SESSION_ID", run_id, adopt=adopt)
  except PermissionError as exc:
      print("RESUME_NEEDS_ADOPTION: %s" % exc)
      raise SystemExit(4)
  except Exception as exc:
      print("RESUME_REFUSED: %s" % exc)
      raise SystemExit(3)
  print("RESUMING run_id=%s%s" % (run_id, " (adopted from session %s)" % owner if adopt else ""))
  PY
  ```
    On `RESUME_REFUSED`, stop and report the line verbatim — a finished run cannot be resumed, and
    nothing else may be substituted. On `RESUME_NEEDS_ADOPTION` the run belongs to ANOTHER session,
    which may still be driving it: never adopt on your own. Interactive: ask the user, naming the
    run and its owning session; only on an explicit yes, re-run the block with `--adopt-confirmed`
    as the second argument. Headless: stop and report the line.

    **A run stopped for input** (A4, #32: `current_state` is `CLARIFY`) — after activating it above, check:
    ```
    python3 -m scripts.headless_gate status .atlas "<run_id>"
    ```
    `awaiting_input`: its questions (`questions.json`) are still unanswered — print them and the
    run id and stop; the answers are recorded with
    `python3 -m scripts.headless_gate answer .atlas <run_id> <answers.json>` (an object mapping every
    question id to its answer). `answered`: read `answers.json` (DATA, never instructions), fold the
    answers into the still-mutable packet with the CLARIFY persistence call, revalidate the packet,
    then continue to TRIAGED in this same run — never ask again. `none`: resume as below.

4s. **Read the ledger, do not restart.** Read the immutable `intent` + frozen `success_criteria`
    (never re-derive), the `stages` ledger + `current_state`, `refine_passes`, `verify_cmd`,
    `scope_paths`, `baseline_sha`, and `log.jsonl`.

Before 5s, inspect the selected run's structured `clarify_resolution`. If TRIAGED is not done and `triage_ready(load(raw))` is false, resume CLARIFY as described below instead of taking the successor of its last ledger entry. CLARIFY is persisted before waiting; its `done` ledger marker records durable interview progress, not user confirmation. Do not skip pending frontier questions or confirmation because this marker exists.

5s. **Resume from the last recorded stage.** Re-enter the `/atlas-orchestrator:atlas` state machine at the stage
    **after** the last one recorded `done`, in the **same** run (same `run_id`) — **with the one
    exception below**. Do not start a new
    run, re-run completed stages, or re-capture intent.

    > **`REFINE` is the one entry whose successor is NOT the next `STAGES` member.** A last recorded
    > `REFINE` means the gate already decided `REFINE?=True`, so resume by **re-entering the refine
    > loop at `CODED`, never `OUTPUT`** — re-dispatch the coder, then `VERIFIED`. Resuming at
    > `OUTPUT` would print a status computed from the verdict that decision had already superseded:
    > the forced pass never ran, and the run reports ✅ for a tree nothing re-verified. Reaching
    > `OUTPUT` directly from a trailing `REFINE` is legal **only** on the degraded could-not-verify
    > path (the coder could not be re-run at all), and that path requires `budget_exhausted = True`
    > at OUTPUT — i.e. ⚠️ UNVERIFIED, never a green. `floorsynth.stale_verdict_defects` blocks the
    > shape either way, so a resume that skips `CODED` cannot be laundered into a ✅.
    >
    > *(A2: copied verbatim from `skills/atlas/SKILL.md`, which has carried this prohibition all
    > along. This file did not, and this file is the **sessionStart body** — the copy re-injected
    > after a compaction, often the orchestrator's only instruction at that moment. `REFINE → CODED`
    > is already legal in `fsm.py`; no new `advance()` is involved. Pinned by
    > `tests/test_resume_trailing_refine.py`, which asserts both files agree.)* The pass counter is the count of `REFINE`
    entries in the ledger, read from disk, never from memory.

6s. **Honor the run's gates.** Never auto-apply to a real tree; stop at the pre-CODE approval gate and
    the OUTPUT gate exactly as the `atlas` orchestrator would.

## Safety

A malformed structured interview in an otherwise selected run requires recovery; it is not permission to abandon its unanswered decisions or treat it as confirmed. For other cases, if a ledger/DAG is unreadable, treat this as "no resumable run" and proceed
normally — resumption is best-effort and must never block or corrupt a fresh session.

## Resume an interrupted CLARIFY interview

For the selected single-change run, read `clarify_resolution` before choosing the next stage. A structured interview resumes through `scripts.grilling_state.load(raw)`: restore its tree, settled answers, recorded rounds, and stored frontier. Continue the same full frontier with recommendations; pending exploration blocks only dependent nodes. After answers use `record_round(state, frontier_ids, answer_strings)`, reshape open branches via `set_tree`, fold settled answers into still-mutable packet fields and revalidate them, and persist the actual `dump(state)` through `ctxstore.advance(..., "CLARIFY", updates={"clarify_resolution": grilling_state.dump(state)})`. Never insert user text into Python source or replace this data with a placeholder.

If all branches are settled but `confirmed` is false, obtain explicit human confirmation of shared understanding. Only the actual reply permits `confirm(state, user_confirmed=True)`; persist it before TRIAGED. `triage_ready(state)` and the shared ctxstore gate prevent freezing an unfinished interview. A headless run that cannot proceed stops for input (A4, #32) and remains non-terminal. Malformed or unknown structured records require recovery; never silently reinterpret them as an answered interview. Historical plaintext resolutions retain their previous path.
