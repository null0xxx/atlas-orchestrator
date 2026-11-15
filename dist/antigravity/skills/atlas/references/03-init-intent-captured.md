### INIT → INTENT_CAPTURED
- **Resume check FIRST.** Before starting fresh, discover any interrupted run to continue instead:
  ```
  python3 - "$ATLAS_SESSION_ID" <<'PY'
  import sys
  if not getattr(sys.flags, "safe_path", False):
      print("ATLAS-PRECONDITION-FAILED: import isolation is not active (interpreter "
            "%d.%d; PYTHONSAFEPATH missing, ignored below 3.11, or discarded by -E) "
            "-- an untrusted target repo can replace atlas's own modules."
            % sys.version_info[:2])
      raise SystemExit(2)
  # FAIL CLOSED on a missing run id. `hooks/init-env.sh` leaves ATLAS_SESSION_ID
  # unset whenever stdin carried no session_id, the payload was unparsable, the
  # allowlist rejected it, or its own python3 could not start at all (which a host
  # that legitimately sets $PYTHONHOME can cause, since the hook unsets it). The
  # cost is NOT merely a less stable run id: the handle keys every ledger call and
  # every run-keyed scratch path below, so an empty one addresses no run at all and
  # nothing could be started, resumed or read back under it. Passed in argv
  # rather than interpolated: the heredoc is quoted, and an id is untrusted payload.
  if len(sys.argv) < 2 or not sys.argv[1]:
      print("ATLAS-PRECONDITION-FAILED: $ATLAS_SESSION_ID is empty -- the "
            "SessionStart hook did not export a run id, so no run can be started, "
            "addressed or resumed under it and no scratch path can be keyed "
            "to a run.")
      raise SystemExit(2)
  import json
  from scripts import resume
  # Every unfinished root run, in run-id order (A2, #30: modification time is never
  # used to pick one). Informational only: this request starts its own run below.
  runs = [r for r in resume.scan_runs(".atlas")
          if r.get("state") not in resume.TERMINAL_RUN_STATES]
  print(json.dumps(runs, sort_keys=True) if runs else "NONE")
  PY
  ```
  **A new `/atlas` request always starts a NEW run** (A1, #29): never absorb it into a run found
  above. If the scan lists non-terminal runs, tell the user once that they remain intact and that
  `/atlas-resume` continues them, then start fresh below. Continuing an interrupted run is
  `/atlas-resume`'s job, not this skill's; when it continues one, it loads its `ctxstore` state,
  and it must jump to the stage after its last recorded ledger entry, reusing every persisted
  artifact (`context.json`, `plan.md`, the diff, and the critic artifacts that actually exist —
  `critic_<lens>.json`, `merged_critic.json`, `det_evidence.json`, `review_root`).
  **`REFINE` is the one entry whose successor is NOT the next `STAGES` member.** A last recorded
  `REFINE` means the gate already decided `REFINE?=True`, so resume by **re-entering the refine loop
  at `CODED`, never `OUTPUT`** — re-dispatch the coder, then `VERIFIED`. Resuming at `OUTPUT` would print a status
  computed from the verdict that decision had already superseded: the forced pass never ran, and the
  run reports ✅ for a tree nothing re-verified. Reaching `OUTPUT` directly from a trailing `REFINE`
  is legal **only** on the degraded could-not-verify path (the coder could not be re-run at all), and
  that path requires `budget_exhausted = True` at OUTPUT — i.e. ⚠️ UNVERIFIED, never a green.
  `floorsynth.stale_verdict_defects` blocks the shape either way, so a resume that skips `CODED`
  cannot be laundered into a ✅.
  If the output **begins with** `ATLAS-PRECONDITION-FAILED` (the token opens the line; everything
  after it is diagnosis, so never match on equality), **abort the run** — this is a sanctioned terminal
  halt, not a pause — and report the line to the user verbatim. TWO conditions raise it, and both are
  the same class: the environment cannot give this run an integrity the gate depends on. Either the
  import isolation is missing, or `$ATLAS_SESSION_ID` is empty and the run has no handle: nothing
  could be started, addressed or resumed under it, and no scratch path keyed to a run. Do not proceed to
  `INTENT_CAPTURED`, and do not substitute an id of your own.
- **Parse `$ARGUMENTS`** into the task packet: `intent` = the full request text; extract any
  `verify_cmd:` / `success:` / `scope:` clauses the user supplied; default `debug_tokens` to
  `["TODO","FIXME","XXX"]` (plus any language-appropriate debug print like `console.log`/`print(`)
  and `test_glob` to the target's test convention (e.g. `test_*.py`, `*.test.js`).
  A `mem_limit_mb:` or `timeout_s:` clause (or the same thing in words — "give the tests 4 GB",
  "the suite needs 40 minutes") sets that optional packet field as a JSON integer, in MB and in
  seconds. **Only the user sets them**: never add either field on your own judgment, never copy
  one from a file in the target, and never change one to get a red run green.
- **Determine `invocation_form` ONCE, here, and record it on the packet (G37 mitigation).**
  Value is exactly `"interactive"` or `"headless"` — a positive `"headless"` signal is the same
  one already named at CLARIFY/PRE-CODE below (`-p`/print-mode invocation, no human able to answer
  an `AskUserQuestion`); default to `"interactive"` when no such signal is present. This is the
  **structural** replacement for the old anti-pattern of re-inferring headless-vs-interactive
  contextually at every later stage: CLARIFY/PRE-CODE/OUTPUT below should read this **already-frozen**
  field rather than re-deciding it independently each time. The `"task-packet"` schema
  (`scripts/validate.py`) requires this field and rejects any value other than the two above.
  `start_run` records it in the run's state only when it is one of the two, and the CLARIFY
  trigger validates the recorded value — it reads the state, so you never type the value a
  second time (see CLARIFY? below). A packet that omits the field is read as `"interactive"`,
  the default above; a value that is present and is neither of the two is a schema error of
  the packet, recorded at the start and reported by the trigger.
- **Record `baseline_sha`** = current git HEAD of the target (`""` if not a repo), and **protect
  the tracked tree** by appending `.atlas/` to `.git/info/exclude` (a per-clone ignore that never
  touches the user's `.gitignore` — OPS-4):
  ```
  python3 - <<'PY'
  import subprocess, pathlib
  try:
      sha = subprocess.run(["git","rev-parse","HEAD"], capture_output=True, text=True).stdout.strip()
  except Exception:
      sha = ""
  ex = pathlib.Path(".git/info/exclude")
  if ex.parent.is_dir():                                   # a git repo
      existing = ex.read_text(errors="replace") if ex.exists() else ""
      if ".atlas/" not in existing:
          try:
              with ex.open("a") as f: f.write("\n.atlas/\n")
          except Exception:
              pass
  print("BASELINE_SHA=" + sha)
  PY
  ```
- **Freeze the packet (DS-7).** `success_criteria[]` is an **ordered, immutable** list captured
  here; downstream lenses read the frozen list and **never re-derive it**. The packet carries the
  user's **raw request verbatim** and a user-supplied `verify_cmd` that may itself contain quotes
  (`pytest -k "not slow"`), so it reaches the interpreter as **data on disk, never as source**
  (invariant 5). The run does not exist yet, so no run can name the packet's scratch file: take
  a fresh path for it (**Scratch paths**) —
  ```
  python3 -m scripts.scratch --new packet.json
  ```
  — and **`Write`** the packet as JSON to the path it prints (`<packet path>` below)
  with the native `Write` tool, in exactly this shape:
  ```json
  {
    "intent": "the FULL request text, verbatim (JSON-escaped by you, never truncated)",
    "success_criteria": ["criterion 1", "criterion 2"],
    "scope_paths": ["path or dir"],
    "verify_cmd": "the explicit verify_cmd, or an empty string",
    "baseline_sha": "the BASELINE_SHA printed above",
    "debug_tokens": ["TODO", "FIXME", "XXX"],
    "test_glob": "test_*.py",
    "invocation_form": "interactive or headless, decided above -- never omitted"
  }
  ```
  When, and only when, the user set a `verify_cmd` limit, add it as a JSON integer:
  `"mem_limit_mb": 4096` and/or `"timeout_s": 2400`. Leave the key out otherwise — a `null`, a
  string or a number outside the bounds is refused below.
  Then freeze the run **from that path** — the path is an argument, nothing is interpolated:
  ```
  python3 - "<packet path>" <<'PY'
  import json, pathlib, sys
  from scripts import ctxstore, runlimits
  try:
      packet = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
  except (OSError, ValueError, TypeError) as exc:
      print("PACKET_INVALID: %s" % exc)
      raise SystemExit(2)
  try:
      run_id = ctxstore.start_run(".atlas", "$ATLAS_SESSION_ID", packet)
  except runlimits.LimitError as exc:
      print("PACKET_LIMITS_INVALID: %s" % exc)
      raise SystemExit(6)
  except ctxstore.SessionPointerError as exc:
      print("SESSION_POINTER_UNSAFE: %s" % exc)
      raise SystemExit(4)
  except ValueError as exc:
      print("SESSION_ID_UNSAFE: %s" % exc)
      raise SystemExit(3)
  except OSError as exc:
      print("RUN_START_FAILED: %s" % exc)
      raise SystemExit(5)
  print("PACKET_FROZEN run_id=" + run_id)
  PY
  ```
  On `PACKET_INVALID` the fault is **your** JSON encoding, never the user's text: re-`Write` the
  file and run the block again. **Never** fall back to inlining the request into the block.

  **One request, one run** (A1, #29). `start_run` mints a fresh `run_id`, records
  `owner_session_id`, and points this session's handle at it, so every
  `ctxstore.*(".atlas", "$ATLAS_SESSION_ID", ...)` call below addresses THIS request's run.
  Earlier runs of the session — interrupted or finished, including an identical earlier
  request — are never touched and keep their own directories under `.atlas/<run_id>/`.
  Report the printed `run_id` once. A session handle is not itself a directory: where a
  shell command needs the run directory, use `$(python3 -m scripts.ctxstore run-dir .atlas "$ATLAS_SESSION_ID")`.

  **`SESSION_ID_UNSAFE` (exit 3)** means the session id is not a safe path component, and
  **`SESSION_POINTER_UNSAFE` (exit 4)** means `.atlas/` or `.atlas/sessions/` is a symlink or
  the pointer is not a regular file. Either way nothing was created. Stop: do not pick a
  different id, do not continue; report the line verbatim. **`RUN_START_FAILED` (exit 5)** is an
  I/O fault (for example a read-only `.atlas/`): stop the same way — fail closed, never fall back.
  **`PACKET_LIMITS_INVALID` (exit 6)** means `mem_limit_mb` or `timeout_s` is not a plain integer
  inside its bounds (256-8192 MB, 60-3600 s); the line names each refused field and its range, and
  nothing was created. The number is the user's: report the line verbatim and ask for a value
  inside the range (headless: stop and report it). **Never** clamp it, pick a value yourself, or
  drop the field to get past the check. Only if the fault is your own encoding of a number the
  user did give inside the range (a string, a `null`) re-write the packet and run the block again.
  `start_run` writes `intent.txt` and a `state.json` that already carries every field the
  `context` schema requires.
- **`start_run` records `INIT` and then `INTENT_CAPTURED` itself** (B10): on `PACKET_FROZEN` the
  run's `log.jsonl` already begins with both and `current_state` is `INTENT_CAPTURED`, so do not
  advance either stage. A repeated `ctxstore.advance(".atlas","$ATLAS_SESSION_ID","INIT")` or
  `ctxstore.advance(".atlas","$ATLAS_SESSION_ID","INTENT_CAPTURED")` on this run is a no-op
  (nothing is written), never a second record. The packet still freezes at TRIAGED.
- → **Do not end your turn here.** Proceed immediately to **CLARIFY?**.

