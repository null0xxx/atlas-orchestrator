"""Build isolated, portable Codex role invocations.

This is deliberately a command builder, not a replacement orchestrator.  The
shared Atlas ledger owns sequencing and verdicts.  Codex 0.154 plugin manifests
do not package agents, and its registered-agent sandbox override is not proven
enforced, so read-only roles use an OS-enforced ``codex exec`` sandbox instead.
"""
from __future__ import annotations

import argparse
import json
import os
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


def command(role: str, review_root: str, model: str | None = None,
            effort: str | None = None) -> list[str]:
    """Return a safe noninteractive invocation; packet is supplied on stdin."""
    if role not in ROLES:
        raise ValueError("unknown Atlas role: %s" % role)
    role_file = ROOT / "runtimes" / "codex" / "roles" / (role + ".md")
    if not role_file.is_file():
        raise ValueError("missing role instruction: %s" % role_file)
    if effort and effort not in EFFORTS:
        raise ValueError("Atlas Codex roles require reasoning effort medium or higher")
    sandbox = "read-only" if role in READ_ONLY else "workspace-write"
    instruction = role_file.read_text(encoding="utf-8")
    cmd = ["codex", "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
           "-C", review_root, "-s", sandbox, "-c", "approval_policy=\"never\"",
           "-c", "agents.enabled=false", "-c", "features.apps=false",
           "-c", "features.plugins=false", "-c", "features.multi_agent=false",
           "-c", "features.multi_agent_v2=false", "-c", "features.hooks=false",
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
               ATLAS_PLUGIN_ROOT=str(ROOT), ATLAS_SESSION_ID=run_id)
    return env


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
        args = command(role, str(root), model, effort)
        args.extend(["--output-last-message", str(final), "-"])
        proc = subprocess.run(args, input=packet, text=True, capture_output=True,
                              env=env, timeout=timeout_s, check=False)
        if proc.returncode:
            raise RuntimeError("Codex role failed (exit %s): %s" %
                               (proc.returncode, proc.stderr[-1000:]))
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
    if argv and argv[0] == "core":
        parser = argparse.ArgumentParser(description="run the shared Atlas Python core")
        parser.add_argument("--run-id", required=True)
        parser.add_argument("args", nargs=argparse.REMAINDER)
        args = parser.parse_args(argv[1:])
        trailing = args.args[1:] if args.args[:1] == ["--"] else args.args
        return subprocess.run([sys.executable, *trailing], env=core_env(args.run_id), check=False).returncode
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
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            sys.stderr.write("ATLAS-CODEX-ROLE-FAILED: %s\n" % exc)
            return 1
        return 0
    sys.stdout.write(json.dumps(command(args.role, args.review_root, model, effort)) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
