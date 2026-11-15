"""atlasrun -- the atlas state machine's executable steps, as one tested driver.

WHAT IT IS. ``python3 -m scripts.atlasrun <step> <run key> [args...]`` runs one step of
the ``atlas`` / ``atlas-resume`` skills. Each step is the body of what used to be a
``python3 - <<'PY'`` heredoc in the SKILL text, moved here unchanged: the same calls in
the same order, the same printed tokens, the same exit codes, the same files written.

WHY (#60). The root orchestrator had to copy those heredocs into a shell call byte for
byte, and in measured runs it did not: it edited, shortened and reconstructed them from
memory after a compaction. A retyped gate block is a different program from the reviewed
one, so the deterministic floor held only as long as the model transcribed correctly.
A step is now one short command line, and the program it runs is this file -- reviewed
once, executed by the tests, identical on every host.

THE STEPS (``STEPS`` below is the single list; the SKILLs name no other).

    init-check <session id> [host]                 INIT resume check + the two guards
    baseline                                       INIT baseline sha, .atlas/ excluded
    freeze <key> <packet path>                     INIT start the run from the packet
    clarify-trigger <key>                          CLARIFY? mechanical trigger
    ground <key> <digest path> <dispatch id>       GROUNDED persist the scout digest
    plan <key> <plan path>                         PRE-CODE persist the plan preview
    presnap <key>                                  CODED pre-coder snapshot
    coder-dispatch <key> <host id | ->             CODED record the coder's contract rows
    coder-report <key> <report path>               CODED advisory coder telemetry
    capture-diff <key>                             VERIFIED Step 1
    det-lenses <key>                               VERIFIED Step 2a
    critic-dispatch <key> <role> <host id | -> [retry]   VERIFIED Step 3
    persist-critic <key> <raw path>                VERIFIED Step 3.4
    gate <key>                                     VERIFIED Step 4+5 (records VERIFIED)
    refine-decision <key>                          REFINE? decision
    refine-record <key>                            REFINE record (CODED checkpoint carrier)
    output <key>                                   OUTPUT final status
    activate <session handle> <run id> [--adopt-confirmed]   atlas-resume 3g+/3s+

``<key>`` is the run key every ``ctxstore`` call takes: the session handle
``$ATLAS_SESSION_ID``, or a weave node key ``$ATLAS_SESSION_ID/tasks/<node_id>``. It
arrives in ``argv`` and is never substituted into source, so a node run and its root
run differ by one shell word instead of by a hand-edited literal in every block. The
persistence base is ``.atlas`` in the working directory, exactly as in the heredocs
(``_BASE``, written once).

INVARIANTS.

* **Untrusted text arrives only as a PATH in argv (SAFE-2 / C1).** The packet, the scout
  digest, the plan preview, the coder report and each critic's raw output are files the
  root wrote with its native write tool; a step reads the path. Nothing a model, a user
  or the target supplied is ever part of this program's source.
* **No verdict is computed here.** ``gate`` and ``output`` marshal inputs into the pure
  ``verdict.merge`` / ``verdict.gate`` / ``verdict.final_status`` and the ``floorsynth``
  synthesisers, exactly as their heredocs did. This module adds no predicate, removes
  none, and never touches ``scripts/verdict.py``.
* **The INIT guards run before anything is resolved through ``sys.path``.** This module's
  top level imports ``sys`` and nothing else; every other import is made inside the step
  that needs it, AFTER ``init-check`` has judged the interpreter. On Claude Code and
  OpenCode the SKILL launches ``init-check`` BY PATH
  (``python3 "${ATLAS_PLUGIN_ROOT:?ATLAS-PRECONDITION-FAILED: ...}/scripts/atlasrun.py"
  init-check ...``), never with ``-m``: without import isolation ``-m scripts.atlasrun``
  would import whichever ``scripts`` package the working directory -- the untrusted
  target -- offers first, and the guard would be the target's own code. By path the
  interpreter opens this file and no other, the guard is the first thing it executes,
  and a missing isolation or an empty session id still ends the run with
  ``ATLAS-PRECONDITION-FAILED`` (exit 2) before one target byte is imported. The ``:?``
  is part of that guard: an unset or empty root is the session whose exports never ran,
  where a bare ``$ATLAS_PLUGIN_ROOT`` would name a fixed path under the filesystem root
  and run whatever file is there in this one's place; the shell refuses instead, before
  any interpreter starts. Codex launches every step through ``codex_roles.py core``,
  which pins the environment before the interpreter starts. Every later step runs with
  ``-m`` under the isolation ``init-check`` established, the same trust the heredocs'
  own ``from scripts import ...`` lines had.
* **Checkpoint carriers.** The ``ATLAS-CHECKPOINT-CARRIER`` comments -- ``VERIFIED`` in
  ``gate``, ``REFINE`` in ``refine-record`` -- mark the only two advances a checkpoint may
  ride; see the SKILL's *Checkpoints & rollback*.

WHAT THIS DOES NOT CLOSE (S6, plugin integrity). A target's build runs as the same user
and can overwrite files under the plugin root. That was already true of every module the
heredocs imported -- ``verdict``, ``floorsynth``, ``ctxstore`` -- so a build that can
rewrite this file could always rewrite the gate itself; the driver adds one more file to
that set and no new capability. The roadmap's answer (a pre-execution toolchain copy
plus a recorded digest) is not built, and this module does not claim it.

Exit codes are each step's own (see its tokens in the SKILL); a usage error is exit 2
with the reason on stderr and nothing on stdout. An exception a step does not handle
propagates as a traceback and a non-zero exit, as it did from a heredoc.

Stdlib only. The steps are thin I/O hands over the pure cores they import.
"""
from __future__ import annotations

import sys


def _emit(text) -> None:
    """Write one line to stdout: the heredocs' line output, spelled without the debug token."""
    sys.stdout.write(str(text) + "\n")


#: The persistence base: ``.atlas`` in the working directory, as in the heredocs.
_BASE = ".atlas"


def _host(explicit: str = "") -> str:
    """The host this step runs on: ``explicit``, else ``$ATLAS_HOST``, else ``claude``.

    The ONE place the driver names its host, and the one default. ``claude`` is the
    SKILL's own ``${ATLAS_HOST:-claude}``: Claude Code is the host whose session
    environment exports no ``ATLAS_HOST`` (Codex's ``core`` wrapper and the OpenCode and
    Antigravity environment lines all set it), so an unset -- or empty -- variable means
    Claude Code. ``os`` is imported here, never at module level: the interpreter's own
    startup has already loaded it, so this resolves nothing through ``sys.path``.
    """
    import os
    return explicit or os.environ.get("ATLAS_HOST") or "claude"


def _review_root(run: str) -> str:
    """The tree this run reviews and executes: the recorded ``review_root``, else ``.``.

    The ONE reader of that artifact. An unreadable artifact raises (``OSError`` /
    ``ValueError``), as it did in every heredoc that went on to capture, snapshot or
    execute the tree: none of them may guess which tree that is.
    """
    from scripts import ctxstore
    return (ctxstore.read_artifact(_BASE, run, "review_root") or ".").strip() or "."


def _pin_plugin_root() -> None:
    """Run-by-path shim: make ``from scripts import ...`` resolve to THIS install.

    A no-op under ``-m scripts.atlasrun`` and whenever ``PYTHONPATH`` already names the
    plugin root. Called only after ``init-check`` has judged the interpreter.
    """
    import pathlib
    root = str(pathlib.Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)


def step_init_check(run: str, argv: list[str]) -> int:
    """INIT -- the two fail-closed guards, then the list of unfinished root runs."""
    if not getattr(sys.flags, "safe_path", False):
        _emit("ATLAS-PRECONDITION-FAILED: import isolation is not active (interpreter "
              "%d.%d; PYTHONSAFEPATH missing, ignored below 3.11, or discarded by -E) "
              "-- an untrusted target repo can replace atlas's own modules."
              % sys.version_info[:2])
        raise SystemExit(2)
    # FAIL CLOSED on a missing run id. On Claude Code `hooks/init-env.sh` leaves
    # ATLAS_SESSION_ID unset whenever stdin carried no session_id, the payload was
    # unparsable, the allowlist rejected it, or its own python3 could not start at all
    # (which a host that legitimately sets $PYTHONHOME can cause, since the hook unsets
    # it); on the other hosts it is unset whenever the INIT-stage export did not run in
    # this shell. The cost is NOT merely a less stable run id: the handle keys every
    # ledger call and every run-keyed scratch path, so an empty one addresses no run at
    # all and nothing could be started, resumed or read back under it. It arrives in
    # argv, never interpolated into source: an id is untrusted payload.
    if not run:
        host = _host(argv[1] if len(argv) > 1 else "")   # imports nothing sys.path can redirect
        # Each host is told the mechanism that failed THERE: a shared wording would send
        # half of all users to look at a file their install does not have.
        mechanism = ("SessionStart hook did not export a run id" if host == "claude"
                     else "INIT-stage export did not provide a run id")
        _emit("ATLAS-PRECONDITION-FAILED: $ATLAS_SESSION_ID is empty -- the "
              "%s, so no run can be started, "
              "addressed or resumed under it and no scratch path can be keyed "
              "to a run." % mechanism)
        raise SystemExit(2)
    _pin_plugin_root()
    import json
    from scripts import resume
    # Every unfinished root run, in run-id order (A2, #30: modification time is never
    # used to pick one). Informational only: this request starts its own run below.
    runs = [r for r in resume.scan_runs(_BASE)
            if r.get("state") not in resume.TERMINAL_RUN_STATES]
    _emit(json.dumps(runs, sort_keys=True) if runs else "NONE")
    return 0


def step_baseline(run: str, argv: list[str]) -> int:
    """INIT -- print ``BASELINE_SHA=`` and HEAD, and keep ``.atlas/`` out of the tracked tree."""
    import pathlib
    import subprocess
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                             text=True).stdout.strip()
    except Exception:
        sha = ""
    ex = pathlib.Path(".git/info/exclude")
    if ex.parent.is_dir():                                   # a git repo
        existing = ex.read_text(errors="replace") if ex.exists() else ""
        if _BASE + "/" not in existing:
            try:
                with ex.open("a") as f:
                    f.write("\n%s/\n" % _BASE)
            except Exception:
                pass
    _emit("BASELINE_SHA=" + sha)
    return 0


def step_freeze(run: str, argv: list[str]) -> int:
    """INIT -- start THIS request's run from the packet at ``argv[1]`` (a path)."""
    import json, pathlib
    from scripts import ctxstore, runlimits
    try:
        packet = json.loads(pathlib.Path(argv[1]).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError) as exc:
        _emit("PACKET_INVALID: %s" % exc)
        raise SystemExit(2)
    try:
        run_id = ctxstore.start_run(_BASE, run, packet)
    except runlimits.LimitError as exc:
        _emit("PACKET_LIMITS_INVALID: %s" % exc)
        raise SystemExit(6)
    except ctxstore.SessionPointerError as exc:
        _emit("SESSION_POINTER_UNSAFE: %s" % exc)
        raise SystemExit(4)
    except ValueError as exc:
        _emit("SESSION_ID_UNSAFE: %s" % exc)
        raise SystemExit(3)
    except OSError as exc:
        _emit("RUN_START_FAILED: %s" % exc)
        raise SystemExit(5)
    _emit("PACKET_FROZEN run_id=" + run_id)
    return 0


def step_clarify_trigger(run: str, argv: list[str]) -> int:
    """CLARIFY? -- compute and record the mechanical half of the trigger."""
    import json
    from scripts import grounding
    # invocation_form is the value start_run recorded in state.json at INIT (the one
    # you decided there); it is read from the state -- never re-inferred or re-typed here.
    result = grounding.record_clarify_trigger(_BASE, run)
    _emit(json.dumps(result, sort_keys=True))
    return 0


def step_ground(run: str, argv: list[str]) -> int:
    """GROUNDED -- persist the scout digest at ``argv[1]`` (a path) for dispatch ``argv[2]``."""
    import json, pathlib
    from scripts import ctxstore, validate, grounding
    try:
        raw_digest = json.loads(pathlib.Path(argv[1]).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError) as exc:
        _emit("DIGEST_INVALID: %s" % exc)   # counts as "not valid JSON" -- retry the scout once
        raise SystemExit(2)
    st = ctxstore.get_state(_BASE, run)
    # The scout is granted no web fetch on any shipped host, so a flagged external-fact
    # question is recorded as evidence_missing naming it -- nothing is fabricated.
    try:
        digest = grounding.ground_scout_digest(_BASE, run, pathlib.Path.cwd(), st,
                                               raw_digest=raw_digest, host_has_web=False,
                                               dispatch_id=argv[2] if len(argv) > 2 else "")
    except ValueError as exc:
        _emit("DISPATCH_ID_INVALID: %s" % exc)
        raise SystemExit(2)
    ctxstore.write_artifact(_BASE, run, "context.json", digest)
    # state-integrity backstop: the run STATE must still satisfy the `context` schema
    st = ctxstore.get_state(_BASE, run)
    _emit("STATE_ERRORS=" + json.dumps(validate.validate(st, "context")))
    return 0


def step_plan(run: str, argv: list[str]) -> int:
    """PRE-CODE -- persist the plan preview at ``argv[1]`` (a path)."""
    import pathlib
    from scripts import ctxstore
    ctxstore.write_artifact(_BASE, run, "plan.md",
                            pathlib.Path(argv[1]).read_text(encoding="utf-8-sig"))
    _emit("PLAN_PERSISTED")
    return 0


def step_presnap(run: str, argv: list[str]) -> int:
    """CODED -- snapshot the pre-coder tree, once per run."""
    from scripts import ctxstore, presnap
    root = _review_root(run)
    # P3: a fresh run has written neither record yet; an absent one is "not taken", never a crash
    kept, kept_files = presnap.recorded_before(_BASE, run)
    if kept or isinstance(kept_files, dict):
        _emit("PRESNAP_BEFORE KEPT")
    else:
        sha = presnap.snapshot(root) or ""
        ctxstore.write_artifact(_BASE, run, "presnap_before", sha)
        if not sha:
            # R4: git could not answer. The digest walk can, and in THIS lane it is
            # the only thing that can -- a non-git review_root switches
            # out_of_scope_defects off entirely, so a file written outside scope is
            # executed by runcheck and seen by nothing.
            ctxstore.write_artifact(_BASE, run, "presnap_files_before.json",
                                    presnap.snapshot_files(root) or {})
        _emit("PRESNAP_BEFORE=%s NEW" % (sha or "digest-walk"))
    return 0


def step_coder_dispatch(run: str, argv: list[str]) -> int:
    """CODED -- record the coder's contract rows for this pass (``argv[1]``: host id or ``-``)."""
    import json
    from scripts import activation_contract, ctxstore
    st = ctxstore.get_state(_BASE, run)
    try:
        rec = activation_contract.record_coder_dispatch(
            _BASE, run, ctxstore.get_refine_passes(_BASE, run),
            host=_host(),
            archetype=activation_contract.run_archetype(st),
            host_dispatch_id=None if argv[1] == "-" else argv[1])
    except ValueError as exc:
        _emit("DISPATCH_ID_INVALID: %s" % exc)
        raise SystemExit(2)
    _emit("CODER_DISPATCH_RECORDED " + json.dumps(rec, sort_keys=True))
    return 0


def step_coder_report(run: str, argv: list[str]) -> int:
    """CODED -- advisory coder self-verification telemetry from ``argv[1]`` (a path)."""
    import os
    from scripts import activation_contract, coder_telemetry, ctxstore
    try:
        coder_telemetry.main(["record", "--base", _BASE,
                              "--run-id", run,
                              "--coder-output-file", argv[1]])
        try:
            content = open(argv[1], encoding="utf-8").read()
            # bound to the coder dispatch recorded for THIS pass; nothing if none was recorded
            activation_contract.record_coder_claims(
                _BASE, run, ctxstore.get_refine_passes(_BASE, run), content)
        except Exception:
            pass
    finally:
        # The scratch name is the same on every refine pass, so the report is consumed
        # whatever the outcome (as Step 3.4 consumes a critic's): left on disk, a pass
        # whose own report never reached the path would read this one and bind its
        # claims to the new pass's dispatch.
        try:
            os.unlink(argv[1])
        except OSError:
            pass
    return 0


def step_capture_diff(run: str, argv: list[str]) -> int:
    """VERIFIED Step 1 -- capture the one deterministic diff every lens reviews."""
    import os, re, fnmatch
    from scripts import ctxstore, difftool, langfloor, runcheck
    st = ctxstore.get_state(_BASE, run)
    review_root = _review_root(run)
    # E-1 -- BASELINE RESOLVABILITY, established BEFORE the evidence is taken.
    # difftool.capture never raises: if the baseline does not resolve, every _tracked_at probe
    # returns False and the whole tracked-modification channel is silently DROPPED. The diff then
    # holds none of the coder's edits to tracked files -- yet stays NON-empty if it also created one
    # new file, so empty_diff_defect cannot see it, while runcheck still executes the modified tree.
    # Six lenses would review a diff containing none of the work and the run could print a green.
    # This adds NO new blocking predicate and NO new terminal.
    # THE CONDITION HAS THREE CLAUSES AND ALL THREE ARE LOAD-BEARING. capture degrades ONLY on the
    # git branch: on a NON-git review_root it walks the scope and renders every file as a full
    # new-file diff, i.e. COMPLETE evidence. But git_tree_has_baseline returns False on
    # `not _is_git_repo(cwd)` ALONE, so a two-clause guard fires on the SKILL's own documented
    # ":441 Not a git repo / throwaway task" lane -- a git TARGET (non-empty baseline_sha, recorded
    # at :200 from the session cwd) with a NON-git sandbox review_root. Both round-2 judges caught
    # that: the two-clause version manufactured a RED on a run whose evidence was whole, which this
    # project ranks as WORSE than the bug it closes. `_is_git_repo` is a private pure predicate and
    # is used deliberately -- adding a public alias to a runtime module mid-fix is more change for
    # the same answer. No path is echoed: the marker is a FIXED literal, because state.json sits in
    # the coder's writable root in the interactive lane and this line is read by the root.
    _baseline = (st.get("baseline_sha") or "").strip()
    if (_baseline and difftool._is_git_repo(review_root)
            and not difftool.git_tree_has_baseline(review_root, _baseline)):
        _emit("BASELINE_UNRESOLVABLE")
        raise SystemExit(3)
    # scope_paths are relative to review_root; baseline_sha resolves inside a worktree
    # because it shares the parent repo's object DB.
    diff = difftool.capture(st["baseline_sha"], st["scope_paths"], review_root)
    ctxstore.write_artifact(_BASE, run, "diff.patch", diff)
    # The WHOLE-tree capture is persisted for the HUMAN at OUTPUT (R3): the scope-
    # restricted diff above is the lenses' evidence, but the coder's real blast
    # radius is review_root. Never put these bytes in a critic packet -- token cost
    # stays O(files), not O(bytes).
    full_diff = difftool.capture_full(st["baseline_sha"], review_root)
    ctxstore.write_artifact(_BASE, run, "diff.full.patch", full_diff)
    # Split the changed files into non-test vs test by the frozen test_glob, reading each
    # from review_root, so quality.lint_deliverable(changed_files, test_files, config) can run.
    # Language-aware default (C6). Explicit override wins; else derive from the runner
    # discovered from verify_cmd, rediscovered HERE (Step 2's `cmd` is a different process).
    _verify = runcheck.discover_verify_cmd(st.get("verify_cmd", ""), review_root)
    _tags = langfloor.resolve_runner_tag(_verify, review_root)
    test_glob = st.get("test_glob") or langfloor.test_glob_for_runner(_tags[0] if _tags else "")
    paths = [p.strip() for p in re.findall(r"^\+\+\+ (?:b/)?(.+)$", diff, re.M)]
    changed_files, test_files = {}, {}
    for rel in dict.fromkeys(p for p in paths if p and p != "/dev/null"):
        full = os.path.join(review_root, rel)
        if not os.path.isfile(full):
            continue
        try:
            text = open(full, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        (test_files if fnmatch.fnmatch(os.path.basename(rel), test_glob) else changed_files)[rel] = text
    ctxstore.write_artifact(_BASE, run, "changed_files.json", changed_files)
    ctxstore.write_artifact(_BASE, run, "test_files.json", test_files)
    _emit("DIFF_BYTES=%d CHANGED=%d TESTS=%d" % (len(diff), len(changed_files), len(test_files)))
    return 0


def step_det_lenses(run: str, argv: list[str]) -> int:
    """VERIFIED Step 2a -- run the deterministic lenses and write ``det_evidence.json``."""
    import json, pathlib
    from scripts import ctxstore, runcheck, astlens, syntaxlens, quality, reqcoverage, pathcheck, check_artifact_naming, sast, lintlens, presnap
    from scripts import difftool, doesitrun
    st = ctxstore.get_state(_BASE, run)
    review_root = _review_root(run)
    diff = ctxstore.read_artifact(_BASE, run, "diff.patch")
    changed_files = ctxstore.read_artifact(_BASE, run, "changed_files.json")
    test_files = ctxstore.read_artifact(_BASE, run, "test_files.json")
    try:
        ctx = ctxstore.read_artifact(_BASE, run, "context.json")   # scout grounding digest (may be absent -> degraded)
    except Exception:
        ctx = {}

    # R1 -- THE WHOLE-TREE CHANGE LIST IS TAKEN BEFORE THE BUILD, NOT AFTER.
    # runcheck below executes verify_cmd, which writes into review_root: a rewritten
    # package-lock.json, committed codegen, any artefact the project does not gitignore.
    # Step 4+5 used to re-derive this list AFTER that, so everything the BUILD wrote was
    # attributed to the CODER and fired a blocking HIGH out-of-scope defect the coder cannot
    # resolve -- it did not create those files, and the fix text (correctly) forbids touching
    # files it did not author. Taking the list here is not a workaround but the right moment:
    # the coder finished at CODED, so its blast radius is complete and nothing it does can
    # change this list, while the build has not run yet -- and note _RESIDUE_SEGMENTS was only
    # ever a 14-entry denylist standing in for this ordering.
    #
    # THE TRUST BOUNDARY IS REAL, and an earlier draft of this comment denied it. The capture
    # below shares a process with runcheck, but the CONSUMER is a different step (`gate`, Step 4+5),
    # reached only AFTER runcheck has executed the target's own build in review_root. So these
    # bytes -- a list of target-controlled filenames -- do cross from before-target-code to
    # after-target-code, and in interactive mode .atlas/ sits inside the coder's writable root.
    # Hence write_artifact_confined (O_NOFOLLOW, no symlinked component, no traversal) and a
    # baseline stamp the consumer must match. On ANY confinement failure we write nothing at
    # all: Step 4+5 then re-derives, which is exactly today's behaviour, so the degraded path is
    # never worse than before -- and this block never aborts a run over it.
    _baseline = (st.get("baseline_sha") or "").strip()
    # H2/R3: ask "what did the CODER change?", not "what differs from HEAD?". Those are
    # the same question only in a clean tree. In a tree the user was working in, every
    # file they had modified, staged or left untracked also differs from HEAD, and
    # out_of_scope_defects attributes all of it to the coder -- measured live, four
    # ordinary dirty paths produced 3 blocking HIGH on an honest run. presnap.changed
    # diffs the pre-coder snapshot against one taken NOW (post-coder, PRE-build, so the
    # build's own artifacts are never counted), and the user's dirt appears on both
    # sides and cancels. A DELETION by the coder still survives -- A6 proved losing that
    # is a false green. Any failure returns None and the original path below runs
    # unchanged, so this can only ever NARROW a finding set, never substitute for it.
    # P3: either record may be absent (a failed snapshot, a skipped CODED step); that is
    # "no evidence" and takes the original path below, never a FileNotFoundError.
    _snap_before, _fs_before = presnap.recorded_before(_BASE, run)
    _snap_after = presnap.snapshot(review_root) if _snap_before else None
    _snap_paths = (presnap.changed(_snap_before, _snap_after, review_root)
                   if _snap_after else None)
    if _snap_paths is None:
        # R4's lane. `full_paths` decides out_of_scope_defects, and a NON-git
        # review_root leaves it empty -- measured: scope=["src"], coder writes
        # ./danger.py, and full_paths=[], out_of_scope=[], danger.py absent from the
        # scope-restricted diff, while runcheck executes it. The digest walk restores
        # the whole-tree view git cannot give here. Note this does NOT decouple
        # scope-for-review from scope-for-writing, which R4 proposed and THE ONE
        # GUARANTEE disqualifies: it closes the hole that made the proposal look
        # attractive.
        _snap_paths = (presnap.changed_files_between(
                           _fs_before, presnap.snapshot_files(review_root))
                       if isinstance(_fs_before, dict) else None)
    full_paths_pre_build = (_snap_paths if _snap_paths is not None
                            else (difftool.change_paths(_baseline, review_root)
                                  if difftool.git_tree_has_baseline(review_root, _baseline) else []))
    try:
        ctxstore.write_artifact_confined(_BASE, run, "full_paths.json",
                                         {"baseline": _baseline, "paths": full_paths_pre_build})
    except Exception as _e:
        _emit("R1_CAPTURE_UNCONFINED: %s -- Step 4+5 will re-derive" % _e)

    # Lens 5 DOES-IT-RUN -- fully deterministic, root shell, mem-capped + hard timeout. cwd = review_root
    # so it exercises the coder's ACTUAL tree, not the untouched main checkout.
    # P4: ONE call writes runcheck.json and then ALWAYS attempts the B5 (#44) red-to-green
    # differential (advisory: its failure never blocks the gate or changes rc). Never split
    # it back into runcheck + redgreen: a condensed Step 2a that kept only runcheck is the
    # measured way redgreen.json and the tdd observed record went missing.
    # The memory cap and the wall-clock budget are NOT arguments here: run_lens5 resolves them
    # from `st` (the packet's `mem_limit_mb` / `timeout_s` inside their bounds, else the defaults
    # 2048 MB / 1500 s) and returns what it used under "limits". Never pass a number yourself.
    _lens5 = doesitrun.run_lens5(_BASE, run, st, review_root, repo_root=".")
    cmd, rc = _lens5["verify_cmd"], _lens5["runcheck"]

    # Lens 4 TEST-ADEQUACY / debug-token floor -- config-driven, language-agnostic, MEDIUM-capped (V6).
    config = {"debug_tokens": st.get("debug_tokens", []), "test_glob": st.get("test_glob", "")}
    lint_defects = quality.lint_deliverable(changed_files, test_files, config)

    # Lens 5b DOES-IT-RUN / CODE-QUALITY -- deterministic ast SYNTAX/PARSE floor (NOT a type-check):
    # ast.parse + compile() (py_compile) + a conservative unused-import/undefined-name pass over the
    # changed .py source. A syntax/parse or undefined-name hit is a HIGH DOES-IT-RUN defect (blocking).
    astlens_defects = astlens.lint(changed_files)

    # Lens 5c DOES-IT-RUN -- the universal SYNTAX floor for NON-Python source (astlens's non-.py peer):
    # syntaxlens.check dispatches each changed .rb/.php/.go/.sh/.bash file through a hermetic, argv-only,
    # parse-ONLY native checker (ruby -cw / php -l / gofmt -e / bash -n via nativefloor) and parses STRICT
    # config (package.json / composer.json / *.lock / pyproject.toml / Cargo.toml) in-process. A confirmed
    # syntax error is a HIGH DOES-IT-RUN defect (blocking). FAIL-OPEN: a tool that is absent/errors/times
    # out is a no-op (never a defect); non-strict .json/.toml (tsconfig.json / opaque *.lock / data) are
    # advisory-only (never blocked). JS (.js/.mjs/.cjs) and .jsx/.ts/.tsx are NOT dispatched -- node --check
    # cannot distinguish valid JSX/Flow from invalid JS, so it would false-block valid React/Flow .js; JS is
    # verified via the run-signal floor instead. cwd=review_root is currently UNUSED by syntaxlens.check
    # (node's nearest-package.json ESM/CJS resolution was removed with JS) but is kept for call-site stability.
    syntaxlens_defects = syntaxlens.check(changed_files, review_root)

    # Advisory linter (P3, spec Component 2) -- NON-BLOCKING. Stored under its OWN key;
    # NEVER added to script_defects/gate_results, so the pure gate cannot see or block on
    # it. safe-AUTO {ruff,shellcheck,gofmt} + GATED operator lint_cmd; never-raise.
    lintlens_advisory = lintlens.check(changed_files, review_root, st.get("lint_cmd"))

    # Lens 6 REQUIREMENTS-COVERAGE -- FROZEN success_criteria vs the diff + scope-creep; MEDIUM-capped (V6).
    reqcoverage_defects = reqcoverage.coverage(st.get("success_criteria", []), diff, st.get("scope_paths"))

    # Grounding backstop for lenses 1/6 -- a cited path that does not exist is a CRITICAL CORRECTNESS defect.
    pathcheck_defects = pathcheck.cross_check(diff, ctx, review_root)

    # Lens 3 SECURITY -- DETERMINISTIC FLOOR (semgrep SAST). FAIL-OPEN: if semgrep is
    # absent/errors/times out/the --config p/default rule-fetch fails, scan() returns [] and
    # the SECURITY lens silently degrades to judgment-only (exactly today's behavior).
    # A semgrep ERROR maps to a HIGH SECURITY defect (blocking); WARNING->MEDIUM, INFO->LOW.
    # Restricted to the change's scope_paths so only the diff is scanned. This AUGMENTS
    # the SECURITY critic (Step 3) -- it never replaces it; both run.
    sast_defects = sast.scan(st.get("scope_paths") or [], review_root)

    # PASS-bar item 5: naming/inventory clean for any DOCS touched (.md only -- check_file errors on non-.md).
    # R1: this naming convention is THIS repository's, so it may only BLOCK this
    # repository. Against a foreign target the same findings go to the advisory
    # channel, because `synth_docs`'s fix string reaches the coder as a TRUSTED
    # instruction and obeying it there renames the user's CONTRIBUTING.md /
    # SECURITY.md -- names GitHub recognises only exactly. 6-lens challenge:
    # docs/superpowers/plans/2026-09-12-defect-closure-and-gentle-ai-adoption.md S10.
    _owns_convention = check_artifact_naming.convention_is_owned_by(review_root)
    docs_clean = True
    docs_naming_advisory = []
    for rel in list(changed_files) + list(test_files):
        if rel.endswith(".md"):
            errs, _ = check_artifact_naming.check_file(pathlib.Path(review_root), rel)
            if errs:
                if _owns_convention:
                    docs_clean = False
                else:
                    docs_naming_advisory.extend(errs)
    evidence = {"verify_cmd": cmd, "runcheck": rc, "runcheck_green": runcheck.green(rc),
                "lint_defects": lint_defects, "reqcoverage_defects": reqcoverage_defects,
                "pathcheck_defects": pathcheck_defects, "sast_defects": sast_defects,
                "astlens_defects": astlens_defects, "syntaxlens_defects": syntaxlens_defects,
                "lintlens_advisory": lintlens_advisory,
                "docs_naming_advisory": docs_naming_advisory,
                "docs_clean": docs_clean}
    ctxstore.write_artifact_atomic(_BASE, run, "det_evidence.json", evidence)
    _emit(json.dumps({"runcheck_green": evidence["runcheck_green"], "docs_clean": docs_clean,
                      "lint": len(lint_defects), "reqcov": len(reqcoverage_defects),
                      "pathcheck": len(pathcheck_defects), "sast": len(sast_defects),
                      "astlens": len(astlens_defects), "syntaxlens": len(syntaxlens_defects),
                      "lintlens": len(lintlens_advisory), "redgreen": _lens5["redgreen"],
                      "limits": _lens5["limits"]}))
    return 0


def step_critic_dispatch(run: str, argv: list[str]) -> int:
    """VERIFIED Step 3 -- record the ``code-review`` activation for critic ``argv[1]``."""
    import json
    # The third word is `retry` or absent. Anything else -- `--retry`, the flag `dispatchlog`
    # takes -- used to be read as an ORIGINAL dispatch: refused for the wrong reason when
    # one was already recorded, recorded as one when it was not.
    if argv[3:] not in ([], ["retry"]):
        sys.stderr.write("atlasrun: critic-dispatch takes the word `retry` (the one sanctioned "
                         "re-dispatch) or nothing after the host dispatch id, not %r\n"
                         "usage: python3 -m scripts.atlasrun critic-dispatch %s\n"
                         % (argv[3], STEPS["critic-dispatch"].usage))
        raise SystemExit(2)
    from scripts import ctxstore, review_axis
    st = ctxstore.get_state(_BASE, run)
    host_id = None if argv[2] == "-" else argv[2]
    retry = argv[3:] == ["retry"]    # the one sanctioned re-dispatch (Step 3.4)
    try:
        rec = review_axis.record_critic_dispatch(
            _BASE, run, argv[1], ctxstore.get_refine_passes(_BASE, run),
            host=_host(),
            archetype=st.get("archetype", "feature"), host_dispatch_id=host_id, retry=retry)
    except ValueError as exc:
        _emit("DISPATCH_ID_INVALID: %s" % exc)
        raise SystemExit(2)
    _emit("CRITIC_DISPATCH_RECORDED " + json.dumps(rec, sort_keys=True))
    return 0


def step_persist_critic(run: str, argv: list[str]) -> int:
    """VERIFIED Step 3.4 -- validate and persist ONE critic from ``argv[1]`` (a path)."""
    import json, os, pathlib
    from scripts import ctxstore, floorsynth, quality, review_axis
    SRC = pathlib.Path(argv[1])       # the critic's text arrives as a PATH, never as source
    try:
        # P1: the artifact is the path's <lens>, never a second hand-edited literal
        NAME = review_axis.critic_artifact_from_raw(SRC)
    except ValueError as exc:
        _emit("CRITIC_PATH_INVALID: %s" % exc)
        raise SystemExit(2)

    def _no_dupes(pairs):
        seen, out = set(), {}
        for k, v in pairs:
            if k in seen:
                raise ValueError("duplicate key: %s" % k)
            seen.add(k)
            out[k] = v
        return out

    try:
        # utf-8-sig: a BOM-prefixed body is honest JSON and must never manufacture a RED.
        # The read is INSIDE the try, so a decode/IO failure lands on the documented
        # CRITIC_INVALID line and the sanctioned re-dispatch -- never a bare traceback.
        RAW = SRC.read_text(encoding="utf-8-sig")
        obj = json.loads(RAW, object_pairs_hook=_no_dupes)
    except (OSError, ValueError, TypeError) as exc:
        _emit("CRITIC_INVALID: %s" % exc)
        raise SystemExit(2)
    finally:
        try:
            SRC.unlink()       # a stale scratch file must never be re-read as a fresh lens
        except OSError:
            pass
    # H4: a RAW critic may not claim an id the orchestrator synthesizes -- those ids
    # are fenced OUT of the coder re-dispatch, so claiming one would delete the
    # critic's own CRITICAL from the refine loop. ONLY the orchestrator namespace is
    # reserved: `runcheck`/`docs-naming`/`empty-diff`/`out-of-scope:*` stay legal,
    # because a critic is handed `runcheck` evidence BY NAME and reserving it would
    # burn the one sanctioned re-dispatch on an honest lens.
    errors = quality.enforce_critic_schema(
        obj, reserved_ids=floorsynth.ORCHESTRATOR_DEFECT_IDS)
    if errors:
        _emit("CRITIC_SCHEMA_ERRORS: " + json.dumps(errors))
        raise SystemExit(2)
    # #69 (e): every defect must open with a file this run changed -- a path the captured
    # diff.patch names (the diff the critic was shown), plus the Step-2 pre-build list when
    # its baseline stamp matches (quality.changed_path_set). A set that cannot be
    # established SKIPS the check, said on its own line; a rejection names only the
    # rejected path, never the set.
    # The ONE step that tolerates an unreadable review_root, on purpose: the root is used
    # here only to resolve a defect's location, and a traceback would cost an honest
    # critic its artifact and burn the one sanctioned re-dispatch. The steps that
    # capture, snapshot or execute the tree take _review_root's own refusal.
    try:
        _root = _review_root(run)
    except (OSError, ValueError):
        _root = "."
    changed = quality.changed_path_set(_BASE, run)
    if changed is None:
        _emit("LOCATION_CHECK_SKIPPED: the run's changed-path set could not be established")
    errors = quality.critic_location_errors(obj, changed, os.path.abspath(_root))
    if errors:
        _emit("CRITIC_SCHEMA_ERRORS: " + json.dumps(errors))
        raise SystemExit(2)
    # S5: stamp with the current refine pass AFTER validation (orchestrator
    # metadata, never part of the validated object -- CF-0). Step 4+5 requires
    # the stamp to match the then-current pass, so a clean artifact from an
    # earlier pass can never read as a fresh lens.
    p = ctxstore.get_refine_passes(_BASE, run)
    obj["pass"] = p
    # #28: claimed = the axis this critic itself reported, on the dispatch recorded at
    # selection; observed = the axis verifier's check against the axis the root assigned,
    # on review_axis.current_axis_dispatch_id(...) -- the retry id once a sanctioned
    # re-dispatch is recorded, else critic-<axis>-pass-<p>. P1: the lens -> axis map is
    # review_axis.LENS_AXIS, in code; the security lens records nothing. The record is
    # advisory, so its own refusal never blocks; the lens check below does.
    lens_error = review_axis.lens_axis_error(NAME, obj)
    try:
        review_axis.record_critic_axis(_BASE, run, NAME, p, obj)
    except ValueError as exc:
        _emit("AXIS_NOT_RECORDED: %s" % exc)
    if lens_error:
        # an object whose own axis names another lens is never stored as this lens
        _emit("CRITIC_LENS_MISMATCH: %s" % lens_error)
        raise SystemExit(2)
    ctxstore.write_artifact(_BASE, run, NAME, obj)
    _emit("PERSISTED " + NAME)
    return 0


def step_gate(run: str, argv: list[str]) -> int:
    """VERIFIED Step 4+5 -- merge (pure), gate (pure), and record VERIFIED with that verdict."""
    import json
    from scripts import ctxstore, difftool, floorsynth, verdict
    st = ctxstore.get_state(_BASE, run)
    ev = ctxstore.read_artifact(_BASE, run, "det_evidence.json")
    try:
        diff = ctxstore.read_artifact(_BASE, run, "diff.patch")
    except Exception:
        diff = ""          # an unreadable diff == no diff == the blocking empty-diff CRITICAL

    # Load the three judgment critics. A missing artifact is NOT a clean lens:
    # floorsynth.critics_missing_defects synthesizes a BLOCKING defect for each one
    # that fails to load, so an undispatched critic can never read as "yes".
    critics, loaded_critics = [], []
    for name, _dim in floorsynth.CRITIC_ARTIFACTS:
        try:
            critics.append(ctxstore.read_artifact(_BASE, run, name))
            loaded_critics.append(name)
        except Exception:
            pass
    loaded_map = dict(zip(loaded_critics, critics))

    # script_defects = every deterministic gate() failure condition, synthesized as a
    # blocking merged defect so should_refine()/final_status() (which read ONLY the
    # merged critic) stay in AGREEMENT with gate(). floorsynth owns this marshalling;
    # it is unit-tested over all twelve conditions, and lintlens_advisory is
    # DELIBERATELY excluded there (the P3 firewall) so advisory lint can never block.
    script_defects = floorsynth.script_defects_from(ev)
    script_defects += floorsynth.synth_runcheck(ev.get("runcheck", {}), ev.get("verify_cmd", ""))
    script_defects += floorsynth.synth_docs(ev.get("docs_clean", True))
    script_defects += floorsynth.empty_diff_defect(diff)
    script_defects += floorsynth.critics_missing_defects(loaded_critics)
    # S5: artifact currency. A critic artifact stamped for an earlier refine pass
    # is NOT a fresh lens (existence was never freshness); one blocking CRITICAL
    # per stale artifact. Unstamped == stale, except at pass 0 (upgrade-resume).
    current_pass = ctxstore.get_refine_passes(_BASE, run)
    script_defects += floorsynth.critics_stale_defects(loaded_map, current_pass)
    # S4: a critic's judgment reaches the gate ONLY through defects[]. One blocking
    # HIGH per critic that reports dimensions[d]=="no" or verdict=="FAIL" WITHOUT a
    # corresponding blocking defect -- a dissent in prose can never merge as "yes".
    script_defects += floorsynth.dimension_dissent_defects(loaded_map)
    # R3: the reviewed tree must equal the executed tree. One blocking HIGH per file
    # changed OUTSIDE scope_paths (machine-derived path list, never patch bytes), so a
    # change beyond the lenses' scope-restricted diff can no longer hide. Gated on a
    # git tree with a resolvable baseline -- elsewhere (non-git tarball, no baseline)
    # the fold contributes [] rather than flagging every pre-existing file. NOTE the
    # adjudicated honest-false-positive: an untracked-at-baseline file outside scope
    # fires too (git cannot timestamp untracked files) -- that is intended (it is
    # unreviewed executed surface; the human gate resolves it), and the fix forbids
    # deleting a pre-existing file.
    review_root = _review_root(run)
    baseline = (st.get("baseline_sha") or "").strip()
    # R1: READ the list Step 2 took BEFORE the build; never re-derive it here. Re-deriving at
    # this point attributes every file the build wrote to the coder. If the artifact is absent
    # (an older run, or a crash between Step 2 and here) fall back to re-deriving -- that is
    # exactly today's behaviour, so the degraded path is never WORSE than before. It must never
    # fall back to [], which would silently disable the S3(a) control and open a false green.
    #
    # THE STAMP IS THE LOAD-BEARING PART. These bytes were written before the target's build ran
    # and are read after it. A stale artifact lists FEWER paths than reality, so consuming one
    # would make out_of_scope_defects MISS a real out-of-scope change -- a FALSE GREEN, the one
    # direction this project never accepts. So the artifact is honoured only when it is the
    # expected shape AND its baseline is the baseline this fold is judging; anything else
    # re-derives.
    # The acceptance rule is difftool.pre_build_paths -- the one rule the Step-3.4 location
    # check applies to the same artifact.
    try:
        _art = ctxstore.read_artifact(_BASE, run, "full_paths.json")
    except Exception:
        _art = None
    _pre_build_paths = difftool.pre_build_paths(_art, baseline)
    if _pre_build_paths is None and _art is not None:
        _emit("R1_STAMP_REJECTED: artifact does not match baseline %r -- re-deriving" % baseline)
    full_paths = _pre_build_paths if _pre_build_paths is not None \
        else (difftool.change_paths(baseline, review_root)
              if difftool.git_tree_has_baseline(review_root, baseline) else [])
    script_defects += floorsynth.out_of_scope_defects(full_paths, st["scope_paths"])

    merged, schema_errors = floorsynth.merge_and_validate(critics, script_defects)

    # gate() reads these EXACT keys (verdict.gate): runcheck, schema_errors, lint_defects,
    # reqcoverage_defects, pathcheck_defects, docs_clean. This is the full PASS bar.
    # lintlens_advisory is deliberately ABSENT -- the pure gate stays blind to it.
    gate_results = {"runcheck": ev.get("runcheck") or {}, "schema_errors": schema_errors,
                    "lint_defects": ev.get("lint_defects", []),
                    "reqcoverage_defects": ev.get("reqcoverage_defects", []),
                    "pathcheck_defects": ev.get("pathcheck_defects", []),
                    "docs_clean": ev.get("docs_clean", True)}
    status = verdict.gate(merged, gate_results)                 # PURE -- "OK" | "UNVERIFIED"
    ctxstore.write_artifact(_BASE, run, "merged_critic.json", merged)
    ctxstore.write_artifact(_BASE, run, "gate_results.json", gate_results)
    blocking = [d for d in merged["defects"] if d.get("severity") in ("CRITICAL", "HIGH")]

    # ATLAS-CHECKPOINT-CARRIER: VERIFIED
    # B10: VERIFIED is recorded HERE, in the process that just computed the gate, with exactly
    # that verdict -- never by a separate step a root can skip or reorder (measured on OpenCode:
    # CODED -> REFINE with no VERIFIED). Only a passing VERIFIED is a green checkpoint;
    # checkpoint.updates never raises and needs no git identity, and None is simply omitted.
    # Re-running this block for the same pass AND the same diff.patch (a sanctioned critic
    # re-dispatch) appends no second log line: state takes the new verdict's checkpoint (a
    # non-OK re-run drops the green ref it superseded) and hooks.jsonl a stage_repeat event;
    # the log line keeps the first run's verdict. A new diff appends (RunLedger.transition).
    from scripts import checkpoint
    upd = checkpoint.updates(_BASE, run, "VERIFIED") if status == "OK" else None
    ctxstore.advance(_BASE, run, "VERIFIED", verdict=status, updates=upd)
    _emit(json.dumps({"provisional_status": status, "schema_errors": schema_errors,
                      "critics_loaded": "%d/3" % len(loaded_critics), "blocking": blocking,
                      "verified_recorded": True,
                      "checkpoint": ((upd or {}).get("checkpoints") or {}).get("VERIFIED")}))
    return 0


def step_refine_decision(run: str, argv: list[str]) -> int:
    """REFINE? -- print the decision ``floorsynth.refine_required`` takes."""
    from scripts import ctxstore, floorsynth
    passes = ctxstore.get_refine_passes(_BASE, run)
    merged = ctxstore.read_artifact(_BASE, run, "merged_critic.json")
    # THE rule, in one pure function: verdict.should_refine (CRITICAL/HIGH + passes <
    # MAX_PASSES=2) OR V7 (any CORRECTNESS/SECURITY defect at ANY severity, guarded by
    # passes < 1), both over coder-actionable defects only -- ORCHESTRATOR_DEFECT_IDS have
    # their own remediation paths and never burn a coder pass. final_status still reads the
    # FULL merged critic, so the terminal label can never go green on that filter.
    _emit("REFINE=" + str(floorsynth.refine_required(merged, passes)) + " PASSES=" + str(passes))
    return 0


def step_refine_record(run: str, argv: list[str]) -> int:
    """REFINE -- record the pass; refuses unless the last recorded stage is VERIFIED."""
    # ATLAS-CHECKPOINT-CARRIER: REFINE
    from scripts import checkpoint, ctxstore
    # B10: a refine pass follows a RECORDED VERIFIED, never CODED. Refuse, writing nothing.
    last = ctxstore.get_state(_BASE, run).get("current_state")
    if last != "VERIFIED":
        _emit("REFINE_REFUSED: the last recorded stage is %s, not VERIFIED -- run the "
              "Step 4+5 block first (it records VERIFIED), then REFINE? again" % last)
        raise SystemExit(3)
    # checkpoint.updates never raises and needs no git identity; None is simply omitted.
    upd = checkpoint.updates(_BASE, run, "CODED")
    ctxstore.advance(_BASE, run, "REFINE", updates=upd)
    _emit("REFINE_RECORDED checkpoint=" + ((upd or {}).get("checkpoints", {}).get("CODED") or "none"))
    return 0


def step_output(run: str, argv: list[str]) -> int:
    """OUTPUT -- fold the ledger checks, compute the final status, record OUTPUT."""
    import json
    from scripts import ctxstore, floorsynth, verdict
    merged = ctxstore.read_artifact(_BASE, run, "merged_critic.json")
    # S10: the tree must not have mutated AFTER verification. Fold the stage-order
    # check over the append-only ledger -- non-raising, single-change machine only
    # (never the weave root ledger) -- and write the folded defect BACK so the STOP
    # block's residual list (which reads merged_critic.json) can show it.
    log_records = list(ctxstore._iter_log_records(_BASE, run))
    stale = floorsynth.stale_verdict_defects(log_records)
    # B10: the REFINE? decision re-taken from the SAME critic and ledger. A VERIFIED the
    # rule says must be followed by a REFINE, and is not, is a skipped pass -- under V7 a
    # LOW/MEDIUM correctness defect would otherwise print a green.
    stale += floorsynth.refine_skipped_defects(merged, log_records)
    if stale:
        merged["defects"] = list(merged.get("defects", [])) + stale
        merged["verdict"] = "FAIL"
        merged.setdefault("dimensions", {})["DOES-IT-RUN"] = "no"
        ctxstore.write_artifact(_BASE, run, "merged_critic.json", merged)
    # budget_exhausted is True ONLY in the degraded case where VERIFIED could not be
    # re-run after the last refine (e.g. coder timeout), so no fresh critic exists to
    # trust. DERIVED from the ledger, never a literal the model must remember to flip
    # (H6): "no VERIFIED after the last REFINE" IS that condition, and a hard-coded
    # False turned an honest crash-after-REFINE into a printed green. In the normal
    # path a VERIFIED follows every REFINE, so this stays False and the blocking-ness
    # of the final merged critic decides: a run fixed on its 2nd (last) refine pass is
    # legitimately OK, and residual CRITICAL/HIGH already forces UNVERIFIED via
    # final_status's _has_blocking.
    _stages = [r.get("stage") for r in log_records]
    def _last_index(stage):
        return max((i for i, s in enumerate(_stages) if s == stage), default=-1)
    budget_exhausted = _last_index("REFINE") > _last_index("VERIFIED")
    status = verdict.final_status(merged, budget_exhausted)
    # P3 advisory surface -- SAFE-2-wrapped, NON-BLOCKING. Load det_evidence ourselves
    # (this step otherwise reads only merged_critic.json); a missing artifact omits
    # the note. lint messages are attacker-controllable -> wrap_untrusted (SAFE-2).
    from scripts import safewrap
    try:
        _ev = ctxstore.read_artifact(_BASE, run, "det_evidence.json")
    except Exception:
        _ev = {}
    adv = _ev.get("lintlens_advisory", [])
    if adv:
        lines = "\n".join("- [%s/%s] %s%s: %s" % (
            a["lane"], a["tool"], a["path"] or "", (":%d" % a["line"]) if a["line"] else "",
            a["message"]) for a in adv)
        sys.stdout.write(safewrap.wrap_untrusted("lintlens-advisory",
            "Advisory lint (NOT a gate -- informational only):\n" + lines) + "\n")
    # R1. Same firewall, same reason: these are filenames from the TARGET repo, so
    # they are untrusted text, and the convention behind them is not the target's.
    # The wording is explicit that nothing should be renamed, because the blocking
    # version of this message used to tell an autonomous coder exactly that.
    docs_adv = _ev.get("docs_naming_advisory", [])
    if docs_adv:
        sys.stdout.write(safewrap.wrap_untrusted("docs-naming-advisory",
            "Advisory doc naming (NOT a gate). This convention is atlas's own and "
            "this repository never adopted it -- do NOT rename anything on this "
            "basis:\n" + "\n".join("- " + str(d) for d in docs_adv)) + "\n")
    ctxstore.advance(_BASE, run, "OUTPUT", verdict=status)
    st = ctxstore.get_state(_BASE, run)
    _emit(json.dumps({"status": status, "missing": verdict.missing_stages(st)}))
    return 0


def step_activate(run: str, argv: list[str]) -> int:
    """atlas-resume -- point the session handle ``run`` at the selected run ``argv[1]``."""
    from scripts import ctxstore
    run_id = argv[1]
    try:
        st = ctxstore.get_state(_BASE, run_id)
        owner = ctxstore.run_owner(st, run_id) if isinstance(st, dict) else "?"
        adopt = len(argv) > 2 and argv[2] == "--adopt-confirmed"
        ctxstore.activate_run(_BASE, run, run_id, adopt=adopt)
    except PermissionError as exc:
        _emit("RESUME_NEEDS_ADOPTION: %s" % exc)
        raise SystemExit(4)
    except Exception as exc:
        _emit("RESUME_REFUSED: %s" % exc)
        raise SystemExit(3)
    _emit("RESUMING run_id=%s%s" % (run_id, " (adopted from session %s)" % owner if adopt else ""))
    return 0


class Step:
    """One row of ``STEPS``: what ``main`` needs to know to run a step.

    A plain class with named fields. ``typing.NamedTuple`` or a dataclass would say the
    same, but each is an import at module level, and this module may import nothing but
    ``sys`` before ``init-check`` has judged the interpreter (see INVARIANTS).
    """

    __slots__ = ("fn", "takes_run", "fewest", "most", "usage")

    def __init__(self, fn, takes_run: bool, fewest: int, most: int, usage: str) -> None:
        self.fn = fn                # step function: (run key, [step] + further arguments) -> exit code
        self.takes_run = takes_run  # the first argument is the run key (it must be non-empty)
        self.fewest = fewest        # fewest arguments after the run key
        self.most = most            # most arguments after the run key
        self.usage = usage          # the usage line's tail


#: The single list of steps: the SKILL templates name these and no others, and the tests
#: pin both directions. ``main`` enforces every count stated here. ``init-check`` is the
#: one row whose run key may be empty or absent: that is the case its own guard judges,
#: so ``main`` hands it over unchecked and counts only what follows it.
STEPS: dict[str, Step] = {
    "init-check": Step(step_init_check, True, 0, 1, "<session id> [host]"),
    "baseline": Step(step_baseline, False, 0, 0, ""),
    "freeze": Step(step_freeze, True, 1, 1, "<run key> <packet path>"),
    "clarify-trigger": Step(step_clarify_trigger, True, 0, 0, "<run key>"),
    "ground": Step(step_ground, True, 1, 2, "<run key> <digest path> <dispatch id>"),
    "plan": Step(step_plan, True, 1, 1, "<run key> <plan path>"),
    "presnap": Step(step_presnap, True, 0, 0, "<run key>"),
    "coder-dispatch": Step(step_coder_dispatch, True, 1, 1, "<run key> <host dispatch id | ->"),
    "coder-report": Step(step_coder_report, True, 1, 1, "<run key> <report path>"),
    "capture-diff": Step(step_capture_diff, True, 0, 0, "<run key>"),
    "det-lenses": Step(step_det_lenses, True, 0, 0, "<run key>"),
    "critic-dispatch": Step(step_critic_dispatch, True, 2, 3,
                             "<run key> <role> <host dispatch id | -> [retry]"),
    "persist-critic": Step(step_persist_critic, True, 1, 1, "<run key> <raw path>"),
    "gate": Step(step_gate, True, 0, 0, "<run key>"),
    "refine-decision": Step(step_refine_decision, True, 0, 0, "<run key>"),
    "refine-record": Step(step_refine_record, True, 0, 0, "<run key>"),
    "output": Step(step_output, True, 0, 0, "<run key>"),
    "activate": Step(step_activate, True, 1, 2, "<session handle> <run id> [--adopt-confirmed]"),
}


def usage() -> str:
    """The usage text: one line per step (pure)."""
    lines = ["usage: python3 -m scripts.atlasrun <step> [args...]"]
    lines += ["  %s %s" % (name, spec.usage) for name, spec in STEPS.items()]
    return "\n".join(line.rstrip() for line in lines) + "\n"


def _exit_code(exc: SystemExit) -> int:
    code = exc.code
    if code is None:
        return 0
    return code if isinstance(code, int) else 1


def _count_error(step: str, spec: Step) -> int:
    """Report a wrong argument count for ``step`` on stderr; the usage exit code (2)."""
    sys.stderr.write("atlasrun: %s takes %s\nusage: python3 -m scripts.atlasrun %s %s\n"
                     % (step, "no further argument" if spec.most == 0 else
                        "%d to %d further argument(s)" % (spec.fewest, spec.most),
                        step, spec.usage))
    return 2


def main(argv=None) -> int:
    """Run one step; return its exit code.

    ``init-check`` is dispatched first and on its own: its guards must execute before
    any import that ``sys.path`` could redirect, so nothing above it in this function
    imports anything, and it validates its own (possibly empty) session id. Its argument
    count is checked like every other step's -- that needs no import either.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    step = args[0] if args else ""
    if step == "init-check":
        rest = args[1:]
        if not STEPS[step].fewest <= len(rest[1:]) <= STEPS[step].most:
            return _count_error(step, STEPS[step])
        try:
            return step_init_check(rest[0] if rest else "", [step] + rest[1:])
        except SystemExit as exc:
            return _exit_code(exc)
    if step not in STEPS:
        sys.stderr.write("atlasrun: unknown step %r\n%s" % (step, usage()))
        return 2
    spec = STEPS[step]
    rest = args[1:]
    run = ""
    if spec.takes_run:
        if not rest or not rest[0]:
            sys.stderr.write("atlasrun: %s needs a run key\nusage: python3 -m scripts.atlasrun "
                             "%s %s\n" % (step, step, spec.usage))
            return 2
        run, rest = rest[0], rest[1:]
    if not spec.fewest <= len(rest) <= spec.most:
        return _count_error(step, spec)
    _pin_plugin_root()
    try:
        return spec.fn(run, [step] + rest)
    except SystemExit as exc:
        return _exit_code(exc)


if __name__ == "__main__":
    sys.exit(main())
