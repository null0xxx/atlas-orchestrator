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
5. Dispatch call shape (measured): `invoke_subagent` with arguments `TypeName` (the role, e.g. `context-scout`), `Role` (a display name), `Prompt` (the task packet) and `Model` (the role's frontmatter model, e.g. `flash`). The call returns at once with `Created the following subagent:` and a `conversationId`: that id is the dispatch id. The role's answer arrives later as a message from that `conversationId`; wait for it, never re-dispatch to poll, and never treat a missing answer as a pass.
6. Record every dispatch as soon as the host returns its id, from the target repository, with the environment line first:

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

## 🧭 CLAUDE CODE PLATFORM FACTS — read first

Runs on **Claude Code**, validated against real `claude 2.1.235` — see
`references/claude-agent-dispatch.md` (Phase A live probe evidence). The same four platform facts
as `atlas` govern everything, plus the outer-loop specifics:

1. **Real tool wire-names only** — `Read, Write, Edit, Bash, Grep, Glob, Agent, AskUserQuestion,
   TodoWrite`. Script calls run through **`Bash`**
   (`python3 -c "import scripts.<mod> …"`); the user
   is asked through **`AskUserQuestion`**; subagents through **`Agent`**.
2. **Role-file dispatch is BY NAME.** Each `agents/<role>.md` file at the plugin root is itself
   the dispatchable subagent definition — Claude Code auto-discovers it, its frontmatter `name:`
   field is the `subagent_type` you dispatch against, and its markdown body is auto-loaded by the
   runtime as that subagent's system prompt. For every subagent you call
   `Agent(subagent_type="atlas-orchestrator:<role>", prompt=<task packet ONLY>)` — no role reference, no
   role body.
   **Historical note (kept intact — instructive, not stale).** Weave once held the *opposite*
   contract until a blind adversarial review found that `agents/planner.md` and
   `agents/integration-critic.md` — which only weave dispatches — had been rewritten to tell their
   reader they arrived by reference, while weave still pasted them into the prompt: the role file
   stated a falsehood and the root copied it verbatim. That by-reference fix is itself now
   **superseded by this by-name rewrite**: under dispatch-by-name there is no prompt-carried role
   claim left to drift out of sync with the root's actual behavior, because the runtime — not a
   sentence in the prompt — is what loads the role. Mapping is **identity**:
   `planner → atlas-orchestrator:planner`, `integration-critic → atlas-orchestrator:integration-critic`, and each
   node runs the **inner atlas** via `context-scout → atlas-orchestrator:context-scout`,
   `elite-coder → atlas-orchestrator:elite-coder`, the 3 critics `→ atlas-orchestrator:<lens>-critic`.
3. **A node IS an inner atlas sub-run.** You dispatch each ready node as a normal atlas run whose
   `run_id` is the **hierarchical** `$ATLAS_SESSION_ID/tasks/<node_id>` — the inner INIT calls
   `ctxstore.start_run(".atlas", "$ATLAS_SESSION_ID/tasks/<node_id>", packet)`, which creates the child
   under the active root run and **never** moves the session pointer (A1) (free per-node isolation via
   `ctxstore._run_dir`). The node runs its own `INIT→OUTPUT` 6-lens machine in an **isolated
   worktree** over its `scope_paths`, and **reports its completion** — the orchestrator (which holds the
   stamped lease) forms the fenced receipt from that outcome (SCHEDULE step 5). The node writes its own
   `.atlas/<root run_id>/tasks/<id>/` ledger (addressed as `${SESSION}/tasks/<id>`); you never inherit its context.
4. **Star topology, ≤3 concurrent, builds-in-pool.** Subagents cannot spawn subagents. You launch at
   most **3 node runs at once** (memory-bound; a build counts against the pool and is never overlapped
   with a coder wave — the `free -m` guard below). Total nodes across the run are unbounded; only the
   per-wave width is capped.

## The invariants you MUST preserve (never relitigate)

> - **No LLM computes pass/fail.** Every verdict is a pure fold: `verdict.merge` / `verdict.aggregate`
>   / `verdict.gate` / `integrate.integration_verdict` / `differential.regressions`. You marshal
>   evidence; the pure functions decide.
> - **Provable halting.** `runcaps.seed_caps` provisions `gas` that bounds total dispatches;
>   `scheduler.dispatch_wave` is the SOLE gas-charging site; `MAX_ATTEMPTS=2` caps requeues. Never
>   dispatch off-plan or refund gas.
> - **Degrade byte-identically to atlas.** A 1-node DAG (or any planner failure →
>   `planstage.coerce_dag`) runs exactly one inner atlas run — same verdict, no extra spend.
> - **Discard post-resume in-flight receipts.** The lease token `f"{job_id}#{attempts}"` does NOT
>   rotate across a resume, so after `atlas-resume` reconstructs the frontier you MUST ignore any
>   receipt from a killed turn (see [`atlas-resume`](../atlas-resume/SKILL.md)).

**Task packet** (immutable intent — frozen once, at DECOMPOSED): `{intent, success_criteria[],
scope_paths[], verify_cmd, test_glob}` (`references/schemas.json`). The frozen `success_criteria`
are the coverage contract for the whole run.

---

## State machine

Canonical outer stages: `DECOMPOSED → BUDGETED → SCHEDULE* → INTEGRATE → AGGREGATE → OUTPUT`
(`SCHEDULE` repeats per wave until the pool drains). Persist every transition and the `plan.dag.json`
via `ctxstore` under the root run the session handle resolves to (`.atlas/<run_id>/`); write the DAG with the **atomic**
`ctxstore.write_artifact_atomic` so a crash mid-write never leaves a torn DAG.

### DECOMPOSED — plan the DAG (1 fenced LLM decision)

- **Initialize the run + freeze the packet.** `ctxstore.start_run(".atlas","${SESSION}", packet)` —
  this starts a NEW weave root run (A1, #29: never the session's earlier runs, interrupted or not),
  points the session handle at it, and writes `state.json` with the frozen `intent` +
  `success_criteria` (exactly as the inner atlas's INIT does; `write_artifact_atomic`/`advance` below
  assume the run dir + `state.json` already exist).
- Dispatch the **planner** via `Agent(subagent_type="atlas-orchestrator:planner", …)` (`agents/planner.md`,
  read-only) with the packet — the runtime already auto-loaded its role, so the prompt carries
  only the packet; it RETURNS one
  JSON object — a file-disjoint plan-DAG (or a single node) plus per-node risk features. It writes
  nothing; **you** persist it.
- **Coerce, never trust.** `caps = runcaps.seed_caps(packet)` (sizes the run: `gas`/`depth_max`/
  `node_max` bound halting; the soft `token_budget` only sizes spend and never gates — per-node risk
  is applied later at BUDGETED). `dag = planstage.coerce_dag(planner_output, packet, caps)`. `coerce_dag` returns the planner's DAG **only if**
  `planstage.validate_planner_dag` passes (acyclic, file-disjoint scopes, every frozen criterion
  covered); otherwise it **degrades to the 1-node atlas DAG**. A degraded (1-node) DAG means: run the
  inner `atlas` once and you are done — skip straight to OUTPUT with that node's verdict.
- `dag = scheduler.seed_jobs(dag)`; `ctxstore.write_artifact_atomic(".atlas", "${SESSION}",
  "plan.dag.json", dag)`; `ctxstore.advance(".atlas","${SESSION}","DECOMPOSED", nodes=<count>)`.

### BUDGETED — size the spend (never gate)

- Record `caps` (`depth_max`, `node_max`, `gas`, soft `token_budget`) into the DAG meta. Spend only
  **sizes** work (`budget.risk_score` → how many drafts a node may fund via `bestofn.fanout_n`); it
  **never** gates correctness. `verdict.final_status` treats an exhausted budget as UNVERIFIED, never
  a masked pass.
- `ctxstore.advance(".atlas","${SESSION}","BUDGETED")`. → Proceed to SCHEDULE.

### SCHEDULE* — drain the pool (flat W=3, repeats per wave)

Loop until `scheduler.is_terminated(dag)` is true:

1. **Sample memory.** `avail=$(free -m | awk '/^Mem:/{print $7}')` (MB). This is the live admission
   input — re-sample before **every** wave.
2. **Plan the wave.** `wave = scheduler.plan_wave(dag, free_mb=avail)` — the ready, memory-admissible
   frontier (≤3, gas-capped, with a progress floor). An **empty wave while jobs are still RUNNING is
   the normal in-flight/memory-blocked wait** — do NOT exit; keep iterating (the loop guard is
   `scheduler.is_terminated`, and steps 3–7 are harmless no-ops on an empty wave). A genuinely blocked
   frontier (every remaining node's deps FAILED) drains to the fixpoint and folds to UNVERIFIED. (A
   cycle cannot occur here — `coerce_dag` rejected it at DECOMPOSED via `plandag.is_dag`.)
3. **Charge + dispatch.** `dag = scheduler.dispatch_wave(dag, wave)` (charges 1 gas + marks RUNNING +
   stamps the fence lease per job). For each RUNNING job, record a real deadline:
   `leaseclock.stamp(job_id, attempts, now, ttl_s=1800)`.
4. **Spawn the node runs (≤3, in parallel).** For each wave job, dispatch its node as an inner atlas
   run at `run_id = ${SESSION}/tasks/<node_id>` over the node's `scope_paths` in its own worktree.
   (On a high-risk funded node, `bestofn.fanout_n` may fund N draft coders; rerank with `bestofn.select`
   and collapse N→1 **before** that node's VERIFIED — the merge machinery is never touched intra-node.)
   A build wave never overlaps a coder wave (the `free -m` guard blocks it). Per-node skill selection
   needs no weave-level machinery: each inner atlas run already ranks the registry at its own GROUNDED
   stage (`.atlas/<run_id>/skills.json`); a node-level call may reuse `scripts/skillselect.py` with the node's intent.
5. **Collect thin receipts.** The node's inner atlas run ends by presenting its OUTPUT — it emits no
   `job_id`/`lease`/`status`. **YOU (the orchestrator) synthesize the receipt** for `apply_receipt`:
   attach the RUNNING job's stamped `lease` (the fence token you wrote in step 3, `f"{job_id}#{attempts}"`)
   and set `status` from the node's **completion outcome** — completed → `"ok"`, lease-expired/no-return
   → `"timeout"` — NOT the 6-lens verdict (that travels in the node's `merged_critic.json` and is folded
   later by `final_aggregate`). Fence: `apply_receipt` ignores any receipt whose lease ≠ the RUNNING
   job's current lease (stale/dup — e.g. a killed turn's receipt after a resume). `dag =
   scheduler.apply_receipt(dag, receipt)`; persist the node's `merged_critic.json` as that node's verdict.
6. **Reap the dead.** `expired = leaseclock.expired(leases, now)`; `dag =
   scheduler.reap_expired(dag, expired)` (a crashed/silent node is requeued, bounded by MAX_ATTEMPTS).
7. Re-write `plan.dag.json` atomically; `ctxstore.advance(".atlas","${SESSION}","SCHEDULE",
   wave=<n>)`. Repeat.

### INTEGRATE — the combined-tree sink (the headline gate)

- **Build the union.** `u = uniontree.apply_union(baseline_sha, changes, ".", "${SESSION}")` where
  `changes = [{id: node_id, diff: <node diff.patch>}]` — an isolated worktree with every node diff
  `git apply`-ed in order. A failed apply is a hidden overlap the declared scopes missed → a blocking
  conflict (the third disjointness net).
- **Re-validate disjointness against ACTUAL touched files:** `conflicts =
  integrate.actual_conflicts(changes)` (a clean `git apply` is NOT credited as proof —
  same-file-different-hunk concatenates silently).
- **Cross-suite differential.** First gather **`baseline_pass`** = the UNION, over all nodes, of the
  test-ids that were green in *that node's own* isolated suite (each node's inner run recorded them; or
  re-derive by running `suiterun.run_suite` on each node's own worktree). Then run the union suite on
  the merged tree: `combined = suiterun.run_suite(verify_cmd, u["worktree"])` (green == exactly
  `"pass"`); `regressions = differential.regressions(baseline_pass, combined)` — a zero-false-positive
  combined-tree regression oracle (a test green-alone but red-combined).
- **Fold apply-failures into the deterministic floor (the third disjointness net).**
  `apply_defects = integrate.apply_failures(u)` — a change the union `git apply` REJECTED (`u["failed"]`),
  or an unbuildable union tree (`u["worktree"] is None`), never landed on the merged tree, so it is a
  CRITICAL blocker decided HERE, not deferred to the seam critic. This is the promise L142 makes good:
  a clean `git apply` is never credited, and a dropped change can never fold to a false green.
- **Seam wave.** Dispatch via `Agent(subagent_type="atlas-orchestrator:integration-critic", …)`
  (`agents/integration-critic.md`, role already auto-loaded — prompt carries only the packet) over
  the `combined_diff` + touched
  exported symbols (sharded above a diff-size threshold, honestly labeled weaker there). It RETURNS a
  critic-schema report; persist as `critic_integration.json`.
- `integration = integrate.integration_verdict([conflicts,
  differential.integration_defects(regressions), apply_defects, <integration critic defects>])`.
- `ctxstore.advance(".atlas","${SESSION}","INTEGRATE")`.

### AGGREGATE — the one pure fold (no LLM)

- `agg = scheduler.final_aggregate(dag, node_verdicts_by_node, integration)` — folds every node's
  6-lens verdict + a synthetic UNVERIFIED per unresolved node + the DECOMPOSE criteria-conservation
  backstop. (The run-wide coverage assertion `verdict.coverage_partition(<union of per-node
  success_criteria_subset>, frozen success_criteria)` was already enforced at DECOMPOSED by
  `coerce_dag → validate_planner_dag`; re-assert it here defensively —
  `verdict.merge([agg], coverage_partition(...))` — for a DAG reconstructed by resume.) A single
  unresolved node, a dropped requirement, a combined regression, or a seam defect forces FAIL — a
  passing sibling can never mask it.
- `status = scheduler.run_status(dag, agg)` (UNVERIFIED if a genuinely-unresolved frontier ran the
  gas out; a fully-resolved run keeps its real verdict).
- `ctxstore.advance(".atlas","${SESSION}","AGGREGATE", verdict=agg["verdict"])`.

### OUTPUT — human gate (no auto-apply)

- Present the aggregate verdict, the per-node summaries, the combined diff, and the conflict/regression
  /seam findings. **Never auto-apply** the union to the real tree — the merge is human-gated exactly as
  a single atlas run's OUTPUT is. `ctxstore.advance(".atlas","${SESSION}","OUTPUT", verdict=status)` —
  `status` from `scheduler.run_status` above, so the root's persisted `final_status` matches what you print.

---

## Live dogfood (manual, in Claude Code)

The deterministic composition of this whole pipeline is proven mechanically by
`scripts/dogfood_weave.py` (a real temp git repo + scripted node diffs: it asserts a clean multi-file
change greens, a hidden same-file overlap and a combined-tree regression each BLOCK, and a 1-node DAG
degrades to atlas). That proof runs in CI and needs **no** live agents.

The **live quality/throughput delta** (real coders on a real multi-file task) is a manual measurement
— it needs the Claude Code agent runtime, not the CI env. To record it honestly:

1. Pick a real multi-file change with ≥2 file-disjoint parts and a runnable `verify_cmd`.
2. Run it once through `/atlas-orchestrator:atlas` (single-shot) and once through `/atlas-orchestrator:atlas-weave`; capture
   wall-clock, token spend, and the final verdict for each.
3. Report the Q (verdict + human-review findings) and T (time/tokens) delta. Do **not** fabricate a
   number — if a live run was not performed, say so; the shipped proof is the deterministic
   `dogfood_weave`, and the live delta is future measurement.
