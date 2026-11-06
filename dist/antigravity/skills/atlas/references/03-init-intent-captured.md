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
  # cost is NOT merely a less stable run id: every /tmp/atlas-$ATLAS_SESSION_ID-<what>
  # path below collapses onto the fixed, world-writable /tmp/atlas--<what>, which
  # this run then writes and reads back to drive the frozen packet. Passed in argv
  # rather than interpolated: the heredoc is quoted, and an id is untrusted payload.
  if len(sys.argv) < 2 or not sys.argv[1]:
      print("ATLAS-PRECONDITION-FAILED: $ATLAS_SESSION_ID is empty -- the "
            "SessionStart hook did not export a run id, so every scratch path "
            "this run names after it would collapse onto one fixed, "
            "world-writable /tmp name that is written and read back to drive "
            "the frozen packet.")
      raise SystemExit(2)
  import glob, json, os
  TERMINAL = {"OUTPUT", "DONE"}
  cands = []
  for sp in glob.glob(".atlas/*/state.json"):
      try:
          st = json.load(open(sp))
      except Exception:
          continue
      if st.get("current_state") not in TERMINAL:
          cands.append((os.path.getmtime(sp), st.get("run_id"), st.get("current_state")))
  cands.sort(reverse=True)
  print(json.dumps(cands[0]) if cands else "NONE")
  PY
  ```
  Prefer the run whose `run_id == $ATLAS_SESSION_ID` if it is non-terminal; else the newest
  non-terminal run above. **If a resumable run exists, do NOT restart** — load its `ctxstore` state
  and jump to the stage after its last recorded ledger entry, reusing every persisted artifact
  (`context.json`, `plan.md`, the diff, and the critic artifacts that actually exist — `critic_<lens>.json`, `merged_critic.json`, `det_evidence.json`, `review_root`). *(A8: this list used to name `critic.json`, which has no writer anywhere — a resume instructed to reuse it would find nothing. `plan.md` stays: this line is its only reader.)* If the result is `NONE`, start fresh below.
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
  import isolation is missing, or `$ATLAS_SESSION_ID` is empty and every scratch path this run drives
  itself from would collapse onto a fixed world-writable `/tmp` name. Do not proceed to
  `INTENT_CAPTURED`, and do not substitute an id of your own.
- **Parse `$ARGUMENTS`** into the task packet: `intent` = the full request text; extract any
  `verify_cmd:` / `success:` / `scope:` clauses the user supplied; default `debug_tokens` to
  `["TODO","FIXME","XXX"]` (plus any language-appropriate debug print like `console.log`/`print(`)
  and `test_glob` to the target's test convention (e.g. `test_*.py`, `*.test.js`).
- **Determine `invocation_form` ONCE, here, and record it on the packet (G37 mitigation).**
  Value is exactly `"interactive"` or `"headless"` — a positive `"headless"` signal is the same
  one already named at CLARIFY/PRE-CODE below (`-p`/print-mode invocation, no human able to answer
  an `AskUserQuestion`); default to `"interactive"` when no such signal is present. This is the
  **structural** replacement for the old anti-pattern of re-inferring headless-vs-interactive
  contextually at every later stage: CLARIFY/PRE-CODE/OUTPUT below should read this **already-frozen**
  field rather than re-deciding it independently each time. `validate.py`'s `"task-packet"` schema
  now requires this field and rejects any value other than the two above — an empty or invalid
  `invocation_form` fails the same `validate.validate(packet, "task-packet")` check every other
  packet field already fails under (see CLARIFY? below).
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
  (invariant 5). **`Write`** the packet as JSON to `/tmp/atlas-$ATLAS_SESSION_ID-packet.json`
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
  Then freeze the run **from that path** — the path is an argument, nothing is interpolated:
  ```
  python3 - "/tmp/atlas-$ATLAS_SESSION_ID-packet.json" <<'PY'
  import json, pathlib, sys
  from scripts import ctxstore
  try:
      packet = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
  except (OSError, ValueError, TypeError) as exc:
      print("PACKET_INVALID: %s" % exc)
      raise SystemExit(2)
  try:
      ctxstore.init_run(".atlas", "$ATLAS_SESSION_ID", packet)
  except ctxstore.StaleRunCollisionError as exc:
      print("SESSION_ALREADY_USED: %s" % exc)
      raise SystemExit(3)
  print("PACKET_FROZEN")
  PY
  ```
  On `PACKET_INVALID` the fault is **your** JSON encoding, never the user's text: re-`Write` the
  file and run the block again. **Never** fall back to inlining the request into the block.

  A **second request in the same session is now supported** (H5). `init_run` archives the finished
  run to `.atlas/$ATLAS_SESSION_ID.<n>/` — intact, with its state, ledger, artifacts and draft —
  and takes the id back, so this request gets a genuinely fresh run under the id every other block
  here already writes. Mention the archive location once, so the user knows where their previous
  review went.

  **`SESSION_ALREADY_USED` (exit 3) is now the FAIL-CLOSED path only**, reached when the finished
  run could not be archived (a read-only `.atlas/`, a permission fault). Stop there: do not retry,
  do not pick a different run id, do not continue. Continuing would review THIS request against the
  FIRST one's frozen packet — its intent, `scope_paths`, `verify_cmd` and `baseline_sha`. Print the
  reason and the remedy (start a new session) and end.
  `init_run` writes `intent.txt` once (never overwritten) and a `state.json` that already carries
  every field the `context` schema requires.
- `ctxstore.advance(".atlas","$ATLAS_SESSION_ID","INIT")` then
  `ctxstore.advance(".atlas","$ATLAS_SESSION_ID","INTENT_CAPTURED")`.
- → **Do not end your turn here.** Proceed immediately to **CLARIFY?**.

