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

**Role dispatch.** Any role this skill re-dispatches (the coder at step 5s, the critics) is an
`Agent` call with `run_in_background: false` set explicitly — never an omitted flag, which
Claude Code backgrounds (measured on Claude Code 2.1.322, headless; B10 on 1521e71), so the
role's result is that call's own tool result. This body may be the only instruction left after
compaction, so the rule is restated here rather than left to `/atlas-orchestrator:atlas`.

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

