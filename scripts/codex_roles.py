"""Build isolated, portable Codex role invocations.

This is deliberately a command builder, not a replacement orchestrator.  The
shared Atlas ledger owns sequencing and verdicts.  Codex 0.154 plugin manifests
do not package agents, and its registered-agent sandbox override is not proven
enforced, so read-only roles use an OS-enforced ``codex exec`` sandbox instead.

Environment bootstrap (B10, measured defect). Codex shells keep no exports between
tool calls and Codex has no SessionStart hook, so nothing exported a run id: the
binding told the model to "record one UUID run id", no command minted one, and every
measured ``/atlas`` run aborted at the INIT guard with ``$ATLAS_SESSION_ID is empty``.
``env`` is now the one place the id is created -- by code, never by the model:

- The plugin root is THIS file's own install (``ROOT``), never the working
  directory and never a receipt: ``codex plugin`` copies the plugin into its own
  cache and Atlas registers no plugin-root receipt for Codex. The root must pass
  ``pluginroot.validate_root`` and must not overlap the working directory or the
  target's toplevel (the nearest ``.git`` above it, found without running git);
  Atlas never trusts a gate the target can edit.
- On success it prints exactly one ``ATLAS_ENV: export ...`` line
  (``pluginroot.env_line``): ``PYTHONSAFEPATH=1``, ``PYTHONNOUSERSITE=1``,
  ``PYTHONPATH``/``ATLAS_PLUGIN_ROOT`` pinned to the root, the ambient
  ``PYTHONPATH`` kept as ``ATLAS_ORIG_PYTHONPATH`` (an already-recorded value wins,
  as in ``core_env``), ``ATLAS_SESSION_ID`` and ``ATLAS_HOST=codex``.
- The id is ``cx-<CODEX_THREAD_ID>`` when that variable holds a safe token
  (``pluginroot.session_id``: 1..64 chars of ``[A-Za-z0-9-]``), so re-running ``env``
  in the same thread -- after a compaction dropped the line, or under
  ``codex exec resume`` -- yields the same id and the interrupted run is not foreign
  to resume. Otherwise it is ``cx-<16 fresh hex>`` on every call. UNMEASURED: the
  variable name was found as a string in the Codex binary (alongside
  ``CODEX_SESSION_ID``); whether Codex exports it into the shell-tool environment of
  a live run is not yet measured -- the B10 VM run measures it. On failure it prints ``ATLAS-PRECONDITION-FAILED: ...`` on
  stderr, exit 2, and no env line.
- ``PYTHONHOME`` is not in the line: an ``export`` statement can set but not unset
  it, and it needs no help -- ``python3 -I`` already ignores every ``PYTHON*``
  variable for the wrapper itself, and ``core_env`` drops ``PYTHONHOME`` for the
  core child it launches.

``core`` takes the run id from ``--run-id`` or, when omitted, from the exported
``ATLAS_SESSION_ID``. It refuses (``ATLAS-PRECONDITION-FAILED``, exit 2, the core is
never started) an empty or unsafe id and an ``--run-id`` naming any run other than the
exported session or one of its atlas-weave nodes (``<exported>/tasks/<node-id>``), so a
second id can never be minted silently inside one run.

Role sandbox fail-closed (B10, measured defect on candidate 23b4197). In a VM without
bubblewrap every shell call inside every role child failed to start its sandbox while
``codex exec`` itself exited 0, the coder returned ``STATUS: INCOMPLETE`` ("the workspace
rejected writes to both scoped files"), and the root then wrote the change itself.
``run_role`` now runs the child with ``--json``. A nonzero child exit stays an ordinary
failed role (``RuntimeError`` with the child's stderr). Only on exit 0 is the event stream
read (``sandbox_failures``, pure); it raises ``RoleSandboxError`` -- reported by the CLI
as ``ATLAS-PRECONDITION-FAILED``, exit 2, with no role message printed -- when:

- the stream holds no JSON event at all, so no sandbox can be confirmed;
- a command item exited nonzero (any status) with a sandbox-launch failure phrase in its
  own output (``_SANDBOX_ERROR``): exec/open of the bundled or system bubblewrap failed,
  the ``codex-linux-sandbox`` executable is missing or not found, or ``bwrap:`` itself was
  denied (Ubuntu's AppArmor userns restriction: ``setting up uid map: Permission
  denied``, exit 1). Exit 101 alone (cargo's red test, a Rust panic) and the text alone (a
  file the role read, exit 0) never count. Conservative on purpose, so a healthy run is
  never aborted: the binary's warning cluster -- the ``could not find bubblewrap on PATH``
  fallback (the bundled bubblewrap is then used) and the "Linux sandbox uses bubblewrap
  and needs access to create user namespaces" / WSL1 user-namespace texts -- is NOT
  matched, because a warning printed before an honest red test would otherwise abort the
  run. A real launch failure behind those warnings still prints one of the failure
  phrases above, or trips the next rule;
- the role is ``elite-coder``, it attempted at least one ``file_change`` (``apply_patch``),
  and none of its tool calls (commands or file changes) succeeded. This is the ONLY
  denied-write signal: in every measured stream a ``file_change`` item carries just
  ``id``, ``type``, ``status`` and ``changes[{kind, path}]`` -- no error text -- so a failed
  write is never matched by text, and its paths are never searched (a repo under
  ``.../sandbox/...`` must not abort a healthy coder). Commands alone never trip this
  rule: ``rg`` with no match exits 1 and a red baseline suite exits 1 (cargo: 101), so any
  role can honestly see only failing commands. Read-only roles are exempt from it
  entirely -- they make no file changes, and their result is still schema-gated below; a
  broken sandbox is still caught for every role by the phrase rule.

The role's free-text STATUS line is never the signal. Both event shapes are read:
``item.completed`` with a ``command_execution`` (``exit_code``, ``aggregated_output``) or
``file_change`` (``status``) item, and the older ``exec_command_end`` /
``patch_apply_end`` messages (only their ``stdout``/``stderr`` are searched, never a path).
MEASURED: the ``item.completed`` / ``command_execution`` (``exit_code``,
``aggregated_output``) and ``file_change`` (``status``, ``changes``) shapes, in the live
B10 root event streams. UNMEASURED: the failure TEXT of a role child -- the B10 kit
captured no child command output, so the phrases are failure strings the codex 0.166.0
binary carries, plus bubblewrap's own userns error. A model-free sandbox probe is not
added until a ``codex sandbox`` invocation is measured.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

READ_ONLY = {"context-scout", "planner", "correctness-critic", "code-quality-critic",
             "security-critic", "integration-critic"}
ROLES = READ_ONLY | {"elite-coder"}
ROOT = Path(__file__).resolve().parents[1]
# Atlas's shipped Codex routing starts at medium.  The Codex CLI has exposed
# additional upper tiers over time, so retain those explicit selections rather
# than silently narrowing an advanced user override.
EFFORTS = {"medium", "high", "xhigh", "max", "ultra"}
sys.path.insert(0, str(ROOT))

from scripts import pluginroot  # noqa: E402  (stdlib-only; pinned by the line above)

#: Prefix of the run id ``env`` mints (Antigravity uses ``ag-``).
SESSION_PREFIX = "cx-"
HOST = "codex"
#: The variable Codex is expected to set in its shell-tool environment to name the
#: current thread (mirrors ``pluginroot.HOST_SESSION_ENV`` for Antigravity). Found as a
#: string in the Codex binary; its presence inside a live run is UNMEASURED.
HOST_SESSION_ENV = "CODEX_THREAD_ID"


#: Sandbox-launch failure phrases in a failed tool call's own output. Source: failure
#: strings of the codex 0.166.0 binary, plus bubblewrap's own userns errors. UNMEASURED
#: as the output of a live role child. The binary's warning cluster is deliberately NOT
#: here (module docstring).
_SANDBOX_ERROR = re.compile(
    r"failed to (?:exec|open|read|clone|fork for) (?:bundled |system )?bubblewrap"
    r"|bwrap: [^\n]*(?:permission denied|operation not permitted|no permissions|creating new namespace)"
    r"|missing codex-linux-sandbox executable"
    r"|codex-linux-sandbox executable not found", re.IGNORECASE)
_OUTPUT_FIELDS = ("aggregated_output", "formatted_output", "stdout", "stderr", "output")
#: The one role that writes; only it is failed for "every tool call failed".
WRITER = "elite-coder"


class RoleSandboxError(RuntimeError):
    """The role child could not run its commands in its sandbox: a precondition failure."""


def _tool_result(value: dict):
    """``(kind, ok, text, label)`` for a finished tool-call dict, else ``None``."""
    # Only output fields are ever searched -- never a path, a command line or an id.
    text = "\n".join(str(value[k]) for k in _OUTPUT_FIELDS if isinstance(value.get(k), str))
    code = value.get("exit_code")
    if isinstance(code, int) and not isinstance(code, bool):
        return "command", code == 0, text, "%r exited %d" % (value.get("command", "<command>"), code)
    kind = value.get("type")
    if kind == "file_change" and value.get("status") in ("completed", "failed"):
        ok = value["status"] == "completed"
    elif kind == "patch_apply_end" and isinstance(value.get("success"), bool):
        ok = value["success"]
    else:
        return None
    paths = [c.get("path") for c in value.get("changes", []) if isinstance(c, dict)] \
        if isinstance(value.get("changes"), list) else []
    return "file_change", ok, text, "file change %s failed" % (paths or "")


def _tool_results(value, out: dict) -> None:
    """Collect every finished tool call in a decoded event; a later event for the same id wins."""
    if isinstance(value, dict):
        result = _tool_result(value)
        if result is not None:
            key = value.get("id") or value.get("call_id") or len(out)
            out[(result[0], key)] = result
            return
        for child in value.values():
            _tool_results(child, out)
    elif isinstance(value, list):
        for child in value:
            _tool_results(child, out)


def _excerpt(text: str, match: re.Match) -> str:
    start = text.rfind("\n", 0, match.start()) + 1
    end = text.find("\n", match.end())
    return text[start:end if end >= 0 else None].strip()[:200]


def sandbox_failures(stdout: str, role: str) -> list[str] | None:
    """Why a ``codex exec --json`` stream shows a role child that could not work.

    Returns ``None`` when the stream holds no JSON event at all (nothing can be
    confirmed), else one description per finding (empty: healthy). The rules are in the
    module docstring. Pure.
    """
    events, results = 0, {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events += 1
            _tool_results(event, results)
    if not events:
        return None
    failed = []
    for _kind, ok, text, label in results.values():
        if ok:
            continue
        match = _SANDBOX_ERROR.search(text)
        if match:
            failed.append("%s: %s" % (label, _excerpt(text, match)))
    writes = [r for r in results.values() if r[0] == "file_change"]
    if role == WRITER and writes and not any(r[1] for r in results.values()):
        failed.append("every tool call (%d, %d of them file changes) failed and none succeeded"
                      % (len(results), len(writes)))
    return failed


def _check_sandbox(role: str, stdout: str) -> None:
    """Raise ``RoleSandboxError`` unless the child's event stream shows a working sandbox."""
    failed = sandbox_failures(stdout, role)
    if failed is None:
        raise RoleSandboxError(
            "Codex role %s emitted no --json event stream, so its sandbox cannot be confirmed; "
            "no role result is accepted" % role)
    if failed:
        raise RoleSandboxError(
            "the Codex %s child could not run its tool calls in its sandbox (%d finding(s), "
            "first: %s); make the host's sandbox work (on Linux: bubblewrap and unprivileged "
            "user namespaces) and start a new run" % (role, len(failed), failed[0]))


#: Opt-in, read from the ENVIRONMENT of the process that calls ``run_role`` (an operator or an
#: acceptance harness), never from the role packet, which travels on stdin as data. Exactly
#: ``"1"`` keeps each role child's rollout under ``$CODEX_HOME/sessions`` instead of running it
#: ``--ephemeral``; any other value, or none, keeps the default. The rollout is the only
#: per-process record of what a child was given (its tool inventory and
#: ``turn_context.sandbox_policy``) -- ``run_role`` itself keeps only the final message -- so
#: without it a child is unobservable. Off by default so a user's thread history is unchanged.
#: SIDE EFFECTS of opting in, which is why it is for acceptance harnesses and operators only:
#: every role child's rollout is persisted under ``$CODEX_HOME/sessions``, INCLUDING its full
#: role packet (intent, diff, evidence, critic inputs) and its tool outputs, and stays there
#: after the run; and those rollouts are ordinary Codex threads, so in the interactive lane
#: ``codex resume --last`` can pick a role child instead of the user's own session.
#: It changes no gate input: the flag decides only whether the host persists a transcript, and
#: a harness must treat a missing child rollout as UNPROVEN, so a root that clears the
#: variable can withhold evidence but never manufacture it.
KEEP_TRANSCRIPT_ENV = "ATLAS_CODEX_ROLE_TRANSCRIPTS"

#: Every role child is a headless worker whose contract is to RETURN its result; it must
#: never ask the user, so it is never offered ``request_user_input``. MEASURED (B10 Codex
#: ``unavailable`` phase on 62cba8e, codex 0.167.0-alpha.4.1): the root, started with these
#: two switches, listed neither ``request_user_input`` nor ``request_user_input_async``
#: (without them -- candidate f89a1aa, run 20261112T162150Z-9333d942-codex -- it listed both), while all nine children, started
#: with neither, listed ``functions.request_user_input`` in their rollout ``world_state``. The
#: root's ``-c`` flags never reach a child (``-c`` belongs to the one process it is passed to), and a
#: root-owned /etc/codex/requirements.toml ``[feature_requirements]
#: default_mode_request_user_input = false`` did not remove it either. Both switches, because
#: the root evidence cannot tell them apart (it set both at once). The binary's evidence
#: points at the TOOL switch for the inventory: the listed tool already describes itself as
#: "only available in Plan mode" in every child and in the unflagged root, i.e. the feature
#: (which decides whether Default mode may call it) was already off, and the tool was listed
#: anyway; ``tools.experimental_request_user_input`` (``ToolsToml`` ->
#: ``ExperimentalRequestUserInput``) is the remaining registration switch. The feature is
#: pinned off as well so a changed default can never re-admit Default-mode use. UNMEASURED
#: until a live child rollout shows the tool absent.
NO_USER_INPUT = ("-c", "features.default_mode_request_user_input=false",
                 "-c", "tools.experimental_request_user_input.enabled=false")


def command(role: str, review_root: str, model: str | None = None,
            effort: str | None = None, ephemeral: bool = True) -> list[str]:
    """Return a safe noninteractive invocation; packet is supplied on stdin.

    ``ephemeral=False`` (see :data:`KEEP_TRANSCRIPT_ENV`) drops ``--ephemeral`` and nothing else.
    """
    if role not in ROLES:
        raise ValueError("unknown Atlas role: %s" % role)
    role_file = ROOT / "runtimes" / "codex" / "roles" / (role + ".md")
    if not role_file.is_file():
        raise ValueError("missing role instruction: %s" % role_file)
    if effort and effort not in EFFORTS:
        raise ValueError("Atlas Codex roles require reasoning effort medium or higher")
    sandbox = "read-only" if role in READ_ONLY else "workspace-write"
    instruction = role_file.read_text(encoding="utf-8")
    cmd = ["codex", "exec", *(["--ephemeral"] if ephemeral else []), "--ignore-user-config",
           "--ignore-rules", "--skip-git-repo-check", "-C", review_root, "-s", sandbox, "-c", "approval_policy=\"never\"",
           "-c", "agents.enabled=false", "-c", "features.apps=false",
           "-c", "features.plugins=false", "-c", "features.multi_agent=false",
           "-c", "features.multi_agent_v2=false", "-c", "features.hooks=false",
           *NO_USER_INPUT,
           "-c", "developer_instructions=" + json.dumps(instruction)]
    # ignore-user-config does not exclude trusted project layers. Deny every
    # project MCP server explicitly: remote writes are outside the OS sandbox.
    target = Path(review_root).resolve()
    names: set[str] = set()
    for ancestor in (*reversed(target.parents), target):
        config = ancestor / ".codex" / "config.toml"
        if config.is_file():
            data = tomllib.loads(config.read_text(encoding="utf-8"))
            names.update(data.get("mcp_servers", {}))
    for name in sorted(names):
        cmd.extend(["-c", "mcp_servers." + json.dumps(name) + ".enabled=false"])
    if model:
        cmd.extend(["-m", model])
    if effort:
        cmd.extend(["-c", "model_reasoning_effort=" + json.dumps(effort)])
    return cmd


def core_env(run_id: str) -> dict[str, str]:
    """Isolate plugin imports while preserving the target's original Python path."""
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env["ATLAS_ORIG_PYTHONPATH"] = env.get("ATLAS_ORIG_PYTHONPATH", env.get("PYTHONPATH", ""))
    env.update(PYTHONPATH=str(ROOT), PYTHONSAFEPATH="1", PYTHONNOUSERSITE="1",
               ATLAS_PLUGIN_ROOT=str(ROOT), ATLAS_SESSION_ID=run_id, ATLAS_HOST=HOST)
    return env


def bootstrap_env(root: str | os.PathLike = ROOT, cwd: str | os.PathLike | None = None,
                  target_root: str | os.PathLike | None = None,
                  environ: dict | None = None) -> str:
    """The run's ``export ...`` line for the Codex host; raises ``PluginRootError``.

    ``root`` defaults to this install. It is validated and refused when it overlaps
    ``cwd`` (default: the current directory) or ``target_root`` (default: the
    nearest ``.git`` at or above ``cwd``). Every call mints a fresh run id.
    """
    environ = os.environ if environ is None else environ
    cwd = os.getcwd() if cwd is None else cwd
    if target_root is None:
        target_root = pluginroot.find_toplevel(cwd)
    resolved = pluginroot.validate_root(root)
    for label, other in (("working directory", cwd), ("target repository", target_root)):
        if other and os.path.isabs(str(other)) and pluginroot.overlaps(resolved, Path(other)):
            raise pluginroot.PluginRootError(
                "plugin root %s overlaps the %s %s; Atlas does not review the checkout "
                "it runs from" % (resolved, label, Path(other).resolve()))
    orig = environ.get("ATLAS_ORIG_PYTHONPATH", environ.get("PYTHONPATH", ""))
    token = environ.get(HOST_SESSION_ENV)
    return pluginroot.env_line(resolved, HOST, pluginroot.session_id(SESSION_PREFIX, token), orig)


def _node_key(run_id: str, session: str) -> bool:
    """True iff ``run_id`` is ``<session>/tasks/<node-id>`` with one safe node id.

    This is the weave node key the Run Ledger accepts: ``ctxstore.valid_run_key``, the one
    run-key grammar ``RunLedger.start_run`` and every ledger helper share (#68), restricted
    to a key of ``session`` that is a node key, not the bare session id.
    """
    from scripts import ctxstore
    head, sep, _ = run_id.partition("/")
    return bool(sep) and head == session and ctxstore.valid_run_key(run_id)


def core_run_id(flag: str | None, environ: dict | None = None) -> str:
    """The run id ``core`` launches under: ``--run-id`` or the exported one.

    Accepted: the exported ``ATLAS_SESSION_ID`` itself, or -- for an atlas-weave node's
    inner stages -- ``<exported>/tasks/<node-id>`` (``_node_key``). Without an export
    (a legacy caller) the flag must itself be a safe id or a well-formed node key.
    Raises ``PluginRootError`` for an empty or unsafe id, and for a flag naming any
    other run than the exported session or one of its nodes.
    """
    from scripts import ctxstore
    environ = os.environ if environ is None else environ
    exported = environ.get("ATLAS_SESSION_ID", "")
    run_id = flag or exported
    if not run_id:
        raise pluginroot.PluginRootError(
            "$ATLAS_SESSION_ID is empty -- run codex_roles.py env once at INIT and begin "
            "every shell command with the export line it prints")
    if exported and not ctxstore.valid_run_id(exported):
        raise pluginroot.PluginRootError("the exported ATLAS_SESSION_ID %r is not a safe run id"
                                         % (exported,))
    session = exported or run_id.split("/")[0]
    if not (run_id == session and ctxstore.valid_run_id(run_id)) and not _node_key(run_id, session):
        if exported and flag != exported:
            raise pluginroot.PluginRootError(
                "--run-id %r contradicts the exported ATLAS_SESSION_ID %r (only that id or "
                "%s/tasks/<node-id> is accepted); reuse the ATLAS_ENV line of this run, never "
                "mint a second id" % (flag, exported, exported))
        raise pluginroot.PluginRootError("--run-id %r is not a safe run id or weave node key"
                                         % (run_id,))
    return run_id


def role_settings(path: str | None, role: str) -> dict[str, str]:
    """Explicit economy baseline, with configurable per-role overrides."""
    if not path:
        path = str(ROOT / "runtimes" / "codex" / "economy.json")
    config = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(config, dict) or set(config) - ROLES - {"default"}:
        raise ValueError("role config must contain only default or known role names")
    result: dict[str, str] = {} if Path(path).resolve() == (ROOT / "runtimes/codex/economy.json").resolve() else role_settings(None, role)
    for key in ("default", role):
        item = config.get(key, {})
        if not isinstance(item, dict) or set(item) - {"model", "effort"}:
            raise ValueError("role settings allow only model and effort")
        if any(not isinstance(value, str) or not value for value in item.values()):
            raise ValueError("model and effort must be nonempty strings")
        if "effort" in item and item["effort"] not in EFFORTS:
            raise ValueError("Atlas Codex roles require reasoning effort medium or higher")
        result.update(item)
    return result


def run_role(role: str, review_root: str, packet: str, model: str | None = None,
             effort: str | None = None, timeout_s: int = 1800) -> str:
    """Return the final message only; errors and malformed JSON fail closed.

    The host CLI writes its final-message file, outside model-generated command
    execution. No role writes Atlas ledger artifacts. Authentication stays in the
    existing CODEX_HOME; no API credentials or provider overrides are supplied.
    """
    root = Path(review_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("review root is not a directory")
    settings = role_settings(None, role)
    model, effort = model or settings.get("model"), effort or settings.get("effort")
    if not model:
        raise ValueError("role execution requires an explicit model; no CLI-default fallback")
    env = dict(os.environ)
    for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "PYTHONHOME"):
        env.pop(name, None)
    with tempfile.TemporaryDirectory(prefix="atlas-codex-role-") as scratch:
        final = Path(scratch) / "final.txt"
        args = command(role, str(root), model, effort,
                       ephemeral=os.environ.get(KEEP_TRANSCRIPT_ENV) != "1")
        args.extend(["--json", "--output-last-message", str(final), "-"])
        proc = subprocess.run(args, input=packet, text=True, capture_output=True,
                              env=env, timeout=timeout_s, check=False)
        if proc.returncode:
            raise RuntimeError("Codex role failed (exit %s): %s" %
                               (proc.returncode, proc.stderr[-1000:]))
        # Before the message: an exit-0 child whose tool calls never ran is the measured
        # B10 failure, and its message must never reach the root.
        _check_sandbox(role, proc.stdout or "")
        message = final.read_text(encoding="utf-8-sig")
        if not message.strip():
            raise ValueError("Codex role returned an empty final message")
        if role in READ_ONLY:
            value = json.loads(message)
            if not isinstance(value, dict):
                raise ValueError("Codex role must return a JSON object")
            if role.endswith("-critic"):
                from scripts import floorsynth, quality
                errors = quality.enforce_critic_schema(value, reserved_ids=floorsynth.ORCHESTRATOR_DEFECT_IDS)
            elif role == "planner":
                # Planner returns nodes before scheduler adds meta/jobs.
                errors = [] if isinstance(value.get("nodes"), dict) else ["nodes must be a dict"]
            else:
                fields = {"repo_mode": str, "relevant_files": list, "conventions": list,
                          "constraints": list, "entry_points": list, "conflicts": list,
                          "untrusted_excerpts": list, "index": list}
                errors = ["missing/wrong field: " + key for key, kind in fields.items()
                          if not isinstance(value.get(key), kind)]
            if errors:
                raise ValueError("invalid %s result: %s" % (role, "; ".join(errors)))
        return message


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "env":
        parser = argparse.ArgumentParser(description="print this run's ATLAS_ENV export line")
        parser.add_argument("--target-root", help="target repository root (default: nearest .git above cwd)")
        args = parser.parse_args(argv[1:])
        try:
            line = bootstrap_env(target_root=args.target_root)
        except pluginroot.PluginRootError as exc:
            sys.stderr.write("ATLAS-PRECONDITION-FAILED: %s\n" % exc)
            return 2
        sys.stdout.write("ATLAS_ENV: %s\n" % line)
        return 0
    if argv and argv[0] == "core":
        parser = argparse.ArgumentParser(description="run the shared Atlas Python core")
        parser.add_argument("--run-id", help="default: the exported ATLAS_SESSION_ID")
        parser.add_argument("args", nargs=argparse.REMAINDER)
        args = parser.parse_args(argv[1:])
        try:
            run_id = core_run_id(args.run_id)
        except pluginroot.PluginRootError as exc:
            sys.stderr.write("ATLAS-PRECONDITION-FAILED: %s\n" % exc)
            return 2
        trailing = args.args[1:] if args.args[:1] == ["--"] else args.args
        return subprocess.run([sys.executable, *trailing], env=core_env(run_id), check=False).returncode
    parser = argparse.ArgumentParser(description="print an isolated Codex Atlas role command")
    parser.add_argument("role", choices=sorted(ROLES))
    parser.add_argument("--review-root", required=True)
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument("--packet", help="execute with the UTF-8 packet from this file")
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--role-config", help="JSON default/per-role model and effort overrides")
    args = parser.parse_args(argv)
    settings = role_settings(args.role_config, args.role)
    model, effort = args.model or settings.get("model"), args.effort or settings.get("effort")
    if args.packet:
        try:
            packet = Path(args.packet).read_text(encoding="utf-8-sig")
            sys.stdout.write(run_role(args.role, args.review_root, packet, model, effort, args.timeout))
        except RoleSandboxError as exc:
            sys.stderr.write("ATLAS-PRECONDITION-FAILED: %s\n" % exc)
            return 2
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            sys.stderr.write("ATLAS-CODEX-ROLE-FAILED: %s\n" % exc)
            return 1
        return 0
    sys.stdout.write(json.dumps(command(args.role, args.review_root, model, effort)) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
