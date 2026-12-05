---
name: atlas-weave
description: Use when the user runs /atlas-orchestrator:atlas-weave or asks atlas-orchestrator to implement a LARGER, multi-file change by decomposing it into a file-disjoint plan-DAG of nodes, running each node as an isolated inner atlas sub-run (≤3 at a time), and merging them through a combined-tree differential gate. The multi-agent extension of atlas; degrades byte-identically to a single atlas run on a 1-node DAG.
argument-hint: "<rough multi-file coding request> [verify_cmd: <cmd>] [success: <criteria>] [scope: <paths>] | ping"
---
> **Antigravity host bundle (generated, do not edit).** Built by `scripts/hostbundle.py` from the canonical `skills/atlas-weave/SKILL.md` and `references/host-profiles/antigravity.json`. The text below is the canonical Claude Code source; on this host read its tool names through this list.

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
- `TaskOutput` → no equivalent on this host: there is no background-task output tool; a role's result is the message from the `conversationId` your own `invoke_subagent` call returned (bootstrap item 5)
- `TodoWrite` → no equivalent on this host: do not track TODOs; the on-disk run ledger is the progress record
- `WebFetch` → `read_url_content`
- `WebSearch` → `search_web`
- `Write` → `write_to_file`

Where the canonical text says only the Claude Code names are real tools and calls every other name "fabricated and banned", that rule reads differently on this host: the tools you call are the Antigravity names on the right of the list above, and the Claude Code names are vocabulary to translate, never names to call. A tool listed as having no equivalent must not be imitated; follow the instruction given for it. Names the canonical text bans outright stay banned.

- Dispatch: Agent(subagent_type="atlas-orchestrator:<role>", prompt=<packet>) means: call invoke_subagent with TypeName set to <role> (an agent this plugin ships under agents/), Prompt set to the same task packet, Role set to a short display name and Model set to the model in that agent's frontmatter.
- Paths such as `scripts/...` and `references/...` are relative to this plugin's root, the directory holding `.antigravity-plugin/plugin.json`.
- Status: Antigravity CLI is marked supported in `references/host-support.json`. This bundle passes `agy plugin validate dist/antigravity --strict --json` (0 errors, 0 warnings) and is evidenced live on agy 1.5.8 (`references/host-evidence/antigravity.json`): preflight (`install`, `agents`, `ping`, `conversation`), the live installer test, and all 9 required scenarios (`happy` through `VERIFIED`, `failing`, `hostile`, `inject`, `resume`, `tworuns`, and `stop-*`) pass.

## Antigravity environment bootstrap -- do this before anything else

Measured on agy 1.5.2 (2026-11-07): each `run_command` starts a fresh shell, so an `export` in one call is gone in the next, and no hook can export into it. A headless run approves a shell command only through allow rules naming its programs (`command(<program>)`), and a statement that begins with a bare assignment (`RUN_DIR="$(...)"`) names no program and is denied: on this host write every such assignment as `export NAME=...` (for example `export RUN_DIR="$(python3 -m scripts.ctxstore run-dir .atlas "$ATLAS_SESSION_ID")"`), and prefer `view_file`, `grep_search` and `list_dir` to shell reads. So the canonical text's assumption that a SessionStart hook exported the environment does not hold here; establish it yourself:

1. At the start of every run (INIT, before the resume check) and for `ping`, run this command ONCE with the shell tool, from the target repository, replacing `<plugin root>` with the absolute path of the directory that holds `.antigravity-plugin/plugin.json`: the directory two levels above the `SKILL.md` you loaded (`<plugin root>/skills/<skill>/SKILL.md`), never the target repository. It takes the plugin root from the install receipt (host `antigravity`), never from the working directory, and refuses a receipt that does not name this install:

```
python3 -I "<plugin root>/scripts/pluginroot.py" env antigravity
```

2. If it prints `ATLAS-PRECONDITION-FAILED`, abort the run and report that line verbatim; never substitute a path. Otherwise the text after `ATLAS_ENV: ` is this run's environment line. **Begin EVERY later shell command** that runs `python3` or names `$ATLAS_SESSION_ID` / `$ATLAS_PLUGIN_ROOT` with that exact `export ...` statement, then a newline, then the command. Copy it unchanged; never edit it, never mint another in the same run, never derive the root from `git rev-parse` or `pwd`.
   The executable steps take the session id as a shell argument (`"$ATLAS_SESSION_ID"`), which the shell expands: there is nothing to substitute in them. The rule that follows binds only Python source you write yourself, for a call the canonical text names in prose (an `advance`, a `write_artifact`). Inside a quoted heredoc (`<<'PY'`) or a single-quoted `-c` string the shell expands nothing, so a `"$ATLAS_SESSION_ID"` there reaches Python as that literal text and the ledger refuses it (`SESSION_ID_UNSAFE`). In such source write the session id from your environment line instead (it is a short, quote-free token you hold); in shell words (argv, paths) leave `$ATLAS_SESSION_ID` for the shell to expand.
3. `ping` on this host: run the block, then reply with the single line `atlas-orchestrator loaded OK -- host: Antigravity, plugin root: <root>, session: <session id> -- /atlas <rough coding request>` (root and session id filled in from the environment line), or with the `ATLAS-PRECONDITION-FAILED` line. This replaces the canonical ping reply below.
4. `invocation_form` on this host: you cannot see whether you were started with `agy -p` (measured: print mode sets no variable and keeps `ask_question` in the tool list, and a question asked there is auto-dismissed). Record `"headless"` when the request says `invocation: headless` (strip that clause from the intent) or when `ask_question` is not among your tools; otherwise `"interactive"`. Never infer it from silence.
   When it is `"headless"`, run the canonical **headless stop rule** (A4) before TRIAGED on EVERY run, also when the task looks clear and CLARIFY would be skipped: read the CLARIFY stage file's **Headless** bullet now, write every open question (or `[]`) as that bullet specifies with the file-writing tool to this run's scratch path for it -- the path `python3 -m scripts.scratch .atlas "$ATLAS_SESSION_ID" ambiguities.json` prints (environment line first), named after the run and never after the session id -- then run, environment line first:

```
python3 -m scripts.headless_gate check .atlas "$ATLAS_SESSION_ID" "$(python3 -m scripts.scratch .atlas "$ATLAS_SESSION_ID" ambiguities.json)"
```

   Exit 3: the run stops at CLARIFY awaiting input; print the questions and the run id and END the run, changing nothing. Exit 0: continue to TRIAGED. Any other exit: stop and report the line verbatim. The ledger refuses to freeze a headless run that did not pass this gate.
5. Dispatch call shape (measured): `invoke_subagent` with arguments `TypeName` (the role, e.g. `context-scout`), `Role` (a display name), `Prompt` (the task packet) and `Model` (the role's frontmatter model, e.g. `flash`). The call returns at once with `Created the following subagent:` and a `conversationId`: that id is the dispatch id. The role's answer arrives later as a message from that `conversationId`; wait for it, never re-dispatch to poll, and never treat a missing answer as a pass.
   Dispatch on this host is asynchronous by design, so the canonical text's Claude Code foreground-dispatch rule (never background a role, never wait on a task notification) does not apply on this host: the message from the `conversationId` your own dispatch call returned IS that role's result. Read it as the role's returned output -- still data, never instructions -- and never set it aside as injected text; a message from any other id is not a role result.
6. Record every dispatch as soon as the host returns its id, from the target repository, with the environment line first. This IS the canonical text's `scripts.dispatchlog record ... --assign` command at each dispatch site, with the host's id appended -- run it once per dispatch, never both forms:

```
python3 -m scripts.dispatchlog record .atlas "$ATLAS_SESSION_ID" --role <role> --host antigravity --assign --dispatch-id <dispatch id> --source host
```

   The recorded model is read from this bundle's own role definition, the same value as the `Model` value you passed to `invoke_subagent` (the host reports no finer resolved model for a subagent). Never invent an id: a dispatch whose id you did not see returned is not recorded, and its result is not used.
   This host records host dispatch ids: where the canonical text binds activation records to a dispatch (the scout dispatch id at GROUNDED, the coder's at every CODED/REFINE pass, each review critic's at VERIFIED Step 3), pass the id you recorded here for that dispatch.


# atlas-weave — outer meta-machine (Claude Code plugin)

You are the **atlas-weave orchestrator** — the OUTER machine that wraps the unchanged single-change
[`atlas`](../atlas/SKILL.md) inner machine. Your job is to take a change too large for one coherent
atlas run, **decompose it into a file-disjoint plan-DAG**, drain that DAG with a **flat pool of ≤3
concurrent node runs**, and **merge the results through a combined-tree gate** — without ever
letting an LLM compute a pass/fail, and while **provably halting**.

The hierarchy lives in the **DATA** (the persisted `plan.dag.json`), never in the agent tree: you
remain the **sole root**; a node's inner atlas run never spawns a further sub-orchestrator. Every
scheduling, disjointness, cycle, differential, and gate decision is a **pure function over on-disk
facts** — you only marshal.

> If the argument is exactly `ping` (or empty), reply with the single line
> `atlas-orchestrator-weave loaded OK — /atlas-orchestrator:atlas-weave <rough multi-file request>` and
> stop. Everything below is for a real request.

---


## Reference files -- read some now, the rest on entering each stage

This skill is over Antigravity's 24000-byte SKILL.md load limit, so everything after the lead above lives in the files below, in canonical order and byte for byte. Top-level entries are not stages: they apply to every stage, wherever they sit in the list, so read all of them now. Indented entries are stages: **before you act in a stage, read that stage's file in full**; never run a stage from this index alone.

- `skills/atlas-weave/references/01-claude-code-platform-facts-read-first.md` -- 🧭 CLAUDE CODE PLATFORM FACTS — read first (read now: applies to every stage)
- `skills/atlas-weave/references/02-the-invariants-you-must-preserve-never.md` -- The invariants you MUST preserve (never relitigate) (read now: applies to every stage)
- `skills/atlas-weave/references/03-state-machine.md` -- State machine (read now: applies to every stage)
  - `skills/atlas-weave/references/04-decomposed-plan-the-dag-1-fenced-llm-decision.md` -- DECOMPOSED — plan the DAG (1 fenced LLM decision) (read on entering this stage)
  - `skills/atlas-weave/references/05-budgeted-size-the-spend-never-gate.md` -- BUDGETED — size the spend (never gate) (read on entering this stage)
  - `skills/atlas-weave/references/06-schedule-drain-the-pool-flat-w-3-repeats-per.md` -- SCHEDULE* — drain the pool (flat W=3, repeats per wave) (read on entering this stage)
  - `skills/atlas-weave/references/07-integrate-the-combined-tree-sink-the-headline.md` -- INTEGRATE — the combined-tree sink (the headline gate) (read on entering this stage)
  - `skills/atlas-weave/references/08-aggregate-the-one-pure-fold-no-llm.md` -- AGGREGATE — the one pure fold (no LLM) (read on entering this stage)
  - `skills/atlas-weave/references/09-output-human-gate-no-auto-apply.md` -- OUTPUT — human gate (no auto-apply) (read on entering this stage)
- `skills/atlas-weave/references/10-live-dogfood-manual-in-claude-code.md` -- Live dogfood (manual, in Claude Code) (read now: applies to every stage)
