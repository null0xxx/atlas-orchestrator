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
- `TodoWrite` → no equivalent on this host: do not track TODOs; the on-disk run ledger is the progress record
- `WebFetch` → `read_url_content`
- `WebSearch` → `search_web`
- `Write` → `write_to_file`

Where the canonical text says only the Claude Code names are real tools and calls every other name "fabricated and banned", that rule reads differently on this host: the tools you call are the Antigravity names on the right of the list above, and the Claude Code names are vocabulary to translate, never names to call. A tool listed as having no equivalent must not be imitated; follow the instruction given for it. Names the canonical text bans outright stay banned.

- Dispatch: Agent(subagent_type="atlas-orchestrator:<role>", prompt=<packet>) means: call invoke_subagent with TypeName set to <role> (an agent this plugin ships under agents/), Prompt set to the same task packet, Role set to a short display name and Model set to the model in that agent's frontmatter.
- Paths such as `scripts/...` and `references/...` are relative to this plugin's root, the directory holding `.antigravity-plugin/plugin.json`.
- Status: This bundle passes agy's static loader check (`agy plugin validate --strict`). The native dispatch call shape, the environment bootstrap from the installed plugin root and a full native run are NOT yet evidenced on this host; until they are, treat any Antigravity-specific instruction here as unproven.

## Antigravity environment bootstrap -- do this before anything else

Measured on agy 1.5.2 (2026-11-07): each `run_command` starts a fresh shell, so an `export` in one call is gone in the next, and no hook can export into it. So the canonical text's assumption that a SessionStart hook exported the environment does not hold here; establish it yourself:

1. At the start of every run (INIT, before the resume check) and for `ping`, run this block ONCE with the shell tool, from the target repository. It reads the plugin root from the install receipt (host `antigravity`), never from the working directory:

```
ATLAS_TARGET_TOPLEVEL="$(git rev-parse --show-toplevel 2>/dev/null || true)"   # used ONLY to refuse an overlapping root
ATLAS_PLUGIN_ROOT="$(python3 -I - antigravity "$ATLAS_TARGET_TOPLEVEL" <<'ROOT_PY'
import json, os, sys
def fail(msg):
    sys.stderr.write("ATLAS-PRECONDITION-FAILED: %s\n" % msg); raise SystemExit(2)
host = sys.argv[1]
xdg, home = os.environ.get("XDG_DATA_HOME") or "", os.environ.get("HOME") or ""
if os.path.isabs(xdg): base = xdg
elif os.path.isabs(home): base = os.path.join(home, ".local", "share")
else: fail("neither XDG_DATA_HOME nor HOME is an absolute path")
path = os.path.join(base, "atlas-orchestrator", "plugin-roots.json")
try:
    if not os.path.isfile(path): raise OSError("not a regular file")
    data = json.load(open(path, encoding="utf-8"))
except Exception as exc:
    fail("no readable plugin-root receipt at %s (%s)" % (path, exc))
root = data.get(host) if isinstance(data, dict) else None
if not isinstance(root, str) or not os.path.isabs(root): fail("no absolute %s root in %s" % (host, path))
root = os.path.realpath(root)
for rel in ("scripts/__init__.py", "scripts/verdict.py"):
    if not os.path.isfile(os.path.join(root, rel)): fail("plugin root lacks %s: %s" % (rel, root))
name = None
for m in (".claude-plugin/plugin.json", ".antigravity-plugin/plugin.json", "plugin.json"):
    if os.path.isfile(os.path.join(root, m)):
        try: name = json.load(open(os.path.join(root, m), encoding="utf-8")).get("name")
        except Exception: name = None
        break
if name != "atlas-orchestrator": fail("plugin root has no atlas-orchestrator manifest: %s" % root)
def overlap(a, b):
    return os.path.commonpath([a, b]) in (a, b)
for label, other in (("working directory", os.getcwd()),
                     ("target repository", sys.argv[2] if len(sys.argv) > 2 else "")):
    if other and os.path.isabs(other) and overlap(root, os.path.realpath(other)):
        fail("plugin root %s overlaps the %s %s" % (root, label, os.path.realpath(other)))
sys.stdout.write(root)
ROOT_PY
)"
if [ -n "$ATLAS_PLUGIN_ROOT" ]; then
  python3 -I - "$ATLAS_PLUGIN_ROOT" ag- antigravity <<'ENV_PY'
import os, secrets, shlex, sys
root, prefix, host = sys.argv[1], sys.argv[2], sys.argv[3]
pairs = [("PYTHONSAFEPATH", "1"), ("PYTHONNOUSERSITE", "1"), ("PYTHONPATH", root),
         ("ATLAS_PLUGIN_ROOT", root), ("ATLAS_ORIG_PYTHONPATH", os.environ.get("PYTHONPATH", "")),
         ("ATLAS_SESSION_ID", prefix + secrets.token_hex(8)), ("ATLAS_HOST", host)]
sys.stdout.write("ATLAS_ENV: export " + " ".join("%s=%s" % (k, shlex.quote(v)) for k, v in pairs) + "\n")
ENV_PY
else
  echo "ATLAS-PRECONDITION-FAILED: no trusted antigravity plugin root in the install receipt -- abort this run"
fi
```

2. If it prints `ATLAS-PRECONDITION-FAILED`, abort the run and report that line verbatim; never substitute a path. Otherwise the text after `ATLAS_ENV: ` is this run's environment line. **Begin EVERY later shell command** that runs `python3` or names `$ATLAS_SESSION_ID` / `$ATLAS_PLUGIN_ROOT` with that exact `export ...` statement, then a newline, then the command. Copy it unchanged; never edit it, never mint another in the same run, never derive the root from `git rev-parse` or `pwd`.
3. `ping` on this host: run the block, then reply with the single line `atlas-orchestrator loaded OK -- host: Antigravity, plugin root: <root>, session: <session id> -- /atlas <rough coding request>` (root and session id filled in from the environment line), or with the `ATLAS-PRECONDITION-FAILED` line. This replaces the canonical ping reply below.
4. Dispatch call shape (measured): `invoke_subagent` with arguments `TypeName` (the role, e.g. `context-scout`), `Role` (a display name), `Prompt` (the task packet) and `Model` (the role's frontmatter model, e.g. `flash`). The call returns at once with `Created the following subagent:` and a `conversationId`: that id is the dispatch id. The role's answer arrives later as a message from that `conversationId`; wait for it, never re-dispatch to poll, and never treat a missing answer as a pass.
5. Record every dispatch as soon as the host returns its id, from the target repository, with the environment line first:

```
python3 -m scripts.dispatchlog record .atlas "$ATLAS_SESSION_ID" --role <role> --model <model> --dispatch-id <dispatch id> --host antigravity
```

   `<model>` is the `Model` value you passed to `invoke_subagent` (the host reports no finer resolved model for a subagent). Never invent an id: a dispatch whose id you did not see returned is not recorded, and its result is not used.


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
