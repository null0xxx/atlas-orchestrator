#!/bin/sh
# guard-destructive.sh — atlas-orchestrator OPT-IN destructive-Bash guard (PreToolUse).
#
# ============================ DISABLED BY DEFAULT ============================
# This is the ONLY atlas-orchestrator hook that can BLOCK a tool call, and it is NOT
# wired into hooks/hooks.json. It ships as a documented opt-in. To ENABLE it,
# add an entry under the "PreToolUse" key of hooks/hooks.json (wrapper format):
#     { "matcher": "Bash",
#       "hooks": [ { "type": "command",
#         "command": "sh \"$CLAUDE_PLUGIN_ROOT/hooks/guard-destructive.sh\"",
#         "timeout": 10 } ] }
# Because a blocking PreToolUse hook loads GLOBALLY for every Claude Code
# session once the plugin is installed, it stays opt-in by deliberate design —
# not because the blocking contract is in doubt (see DUAL DENY EMISSION below,
# now confirmed), but because a denylist-based guard is inherently best-effort
# and an operator should choose it explicitly rather than inherit it silently.
# ============================================================================
#
# CONTRACT: read the event JSON on stdin; if the tool call is Claude Code `Bash`
# or Antigravity `run_command` AND the command string matches the EXPLICIT
# destructive denylist below, DENY. Otherwise ALLOW (emitting `{"decision":"allow"}`
# on stdout for Antigravity `toolCall` payloads).
#
# FAIL-OPEN: any parse error, a missing interpreter, or an unexpected shape →
# ALLOW (exit 0). A guard bug must never brick Bash for another session — a false
# allow is recoverable; a false global block is not. (There is deliberately NO
# `trap 'exit 0' EXIT` here, because that would override the deny `exit 2`.)
#
# INTERPRETER ISOLATION (v1.5.1, HARDENING, carried forward unchanged): both JSON
# reads below carry `PYTHONSAFEPATH=1`, because CPython otherwise puts the
# interpreter's OWN working directory on `sys.path` ahead of the stdlib. Hook
# execution cwd for a manifest-registered Claude Code command hook (plugin root
# vs. project root) is unconfirmed for Claude Code — no live probe of this
# specific fact has been run against the real CLI; this hardening is kept
# regardless of that answer, per the blueprint's own risk mitigation for this
# item. `PYTHONDONTWRITEBYTECODE=1` rides along so an
# unexpected import never leaves `__pycache__/` in a tree this hook is only
# supposed to observe.
#
# DUAL DENY EMISSION — Claude Code's PreToolUse hook is CONFIRMED to honor BOTH
# blocking signals (docs.claude.com/hooks: exit 2 blocks "whether or not you
# print JSON", and a `{"hookSpecificOutput":{"permissionDecision":"deny",...}}`
# JSON body is the documented structured-deny shape), so this hook continues to
# emit BOTH, unconditionally, and exit 2:
#   (a) human-readable reason on stderr, then `exit 2`   ← confirmed block signal
#   (b) {"hookSpecificOutput":{"permissionDecision":"deny",...}} on stdout
# This is belt-and-suspenders now that both paths are confirmed honored, not a
# hedge against an unresolved question — no behavior change was made here to
# reflect that (Stage 2's mandate for this file is header/comment rewrite only).
#
# Invoked as: sh "$CLAUDE_PLUGIN_ROOT/hooks/guard-destructive.sh"

# Recursion guard (name kept unchanged on purpose — do not rename it; a rename
# risks colliding with .githooks/pre-commit's unrelated ATLAS_NO_HOOK guard):
# never police a possible future nested atlas CLI child.
[ -n "${KIMI_ATLAS_NO_HOOK:-}" ] && exit 0

INPUT="$(cat 2>/dev/null || printf '%s' '{}')"

# tool_name; fail-open to allow if it cannot be read or is neither Bash nor run_command.
TOOL_AND_TYPE="$(unset PYTHONPATH PYTHONUSERBASE PYTHONHOME; printf '%s' "$INPUT" | PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
    if not isinstance(d, dict):
        d = {}
    name = d.get("tool_name") or ""
    is_agy = "0"
    if not name and isinstance(d.get("toolCall"), dict):
        name = d.get("toolCall", {}).get("name") or ""
        is_agy = "1"
    print(name)
    print(is_agy)
except Exception:
    print("")
    print("0")
' 2>/dev/null)" || exit 0

TOOL="$(printf '%s\n' "$TOOL_AND_TYPE" | sed -n '1p')"
IS_AGY="$(printf '%s\n' "$TOOL_AND_TYPE" | sed -n '2p')"

allow_exit() {
    if [ "$IS_AGY" = "1" ]; then
        printf '{"decision":"allow"}\n'
    fi
    exit 0
}

[ "$TOOL" = "Bash" ] || [ "$TOOL" = "run_command" ] || allow_exit

# The raw command string (may span multiple lines — command substitution keeps
# internal newlines). Empty/unreadable → allow.
CMD="$(unset PYTHONPATH PYTHONUSERBASE PYTHONHOME; printf '%s' "$INPUT" | PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
    if isinstance(d, dict):
        ti = d.get("tool_input") or {}
        if isinstance(ti, dict) and "command" in ti:
            c = ti.get("command")
            sys.stdout.write(c if isinstance(c, str) else "")
            sys.exit(0)
        tc = d.get("toolCall") or {}
        if isinstance(tc, dict):
            args = tc.get("args") or {}
            if isinstance(args, dict):
                c = args.get("CommandLine") or args.get("command")
                sys.stdout.write(c if isinstance(c, str) else "")
                sys.exit(0)
except Exception:
    pass
' 2>/dev/null)" || allow_exit

[ -n "$CMD" ] || allow_exit

# ── Explicit destructive denylist (tight; extend only with clear catastrophes) ─
# Each check is intentionally narrow so ordinary commands (e.g. `rm -rf ./build`)
# are ALLOWED; only whole-system / raw-device catastrophes are denied. This is a
# BEST-EFFORT denylist and is trivially bypassable (e.g. quoting the target,
# `rm -rf "/"`) — it is defense-in-depth behind the permission system, never a
# guarantee. Leading `VAR=val` assignments are treated as command position.
match() { printf '%s' "$CMD" | grep -Eq "$1"; }

# A command name is only "live" at command position: the start of the string/line
# or right after a shell separator (`; | & ( ) { } < >` or a newline via `^`),
# optionally behind a common wrapper (sudo/env/command/exec/nohup). Requiring this
# stops us from denying a keyword that merely appears as an ARGUMENT — e.g.
# `echo running mkfs` or `git commit -m "rm -rf /"` are ALLOWED, while
# `mkfs /dev/sda` and `foo && rm -rf /` are matched. Concatenated with a
# single-quoted pattern so the regex metacharacters stay literal.
CMDPOS='(^|[;&|<>(){}`])[[:space:]]*(([A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*)[[:space:]]+)*((sudo|env|command|exec|nohup)[[:space:]]+)*'

REASON=""

# 1) Fork bomb:  :(){ :|:& };:  (distinctive signature; matched anywhere).
if match ':[[:space:]]*\(\)[[:space:]]*\{.*:[[:space:]]*\|[[:space:]]*:'; then
    REASON="fork bomb ( :(){ :|:& };: )"

# 2) Recursive+forced rm of the root / home / root-wildcard (NOT a relative path).
#    Requires an rm AT COMMAND POSITION, a recursive flag, a force flag, AND a
#    catastrophic target — so `rm -rf ./build` is allowed, `rm -rf /` is not.
elif match "$CMDPOS"'rm([[:space:]]|$)' \
     && match '([[:space:]]-[[:alpha:]]*[rR]|[[:space:]]--recursive)' \
     && match '([[:space:]]-[[:alpha:]]*[fF]|[[:space:]]--force)' \
     && match '([[:space:]](/|/\*|~|\$HOME|\$\{HOME\})([[:space:]]|/|\*|$)|--no-preserve-root)'; then
    REASON="recursive forced delete of a root/home path (rm -rf /)"

# 3) Filesystem creation over a device:  mkfs / mkfs.ext4 ...
elif match "$CMDPOS"'mkfs(\.[[:alnum:]]+)?([[:space:]]|$)'; then
    REASON="filesystem format (mkfs)"

# 4) dd writing to a RAW BLOCK device:  dd ... of=/dev/sdX  (not /dev/null etc.).
elif match "$CMDPOS"'dd([[:space:]].*)?[[:space:]]of=/dev/(sd|nvme|hd|vd|mmcblk|xvd|disk|loop)'; then
    REASON="raw device overwrite (dd of=/dev/...)"

# 5) wipefs (signature wipe of a device).
elif match "$CMDPOS"'wipefs([[:space:]]|$)'; then
    REASON="device signature wipe (wipefs)"

# 6) Redirecting output straight onto a raw block device:  > /dev/sda
elif match '>[[:space:]]*/dev/(sd|nvme|hd|vd|mmcblk|xvd)[[:alnum:]]'; then
    REASON="write to a raw block device (> /dev/sdX)"
fi

if [ -n "$REASON" ]; then
    DENY="atlas-orchestrator guard-destructive: DENY — command matches the destructive denylist: ${REASON}."
    # (a) Human-readable deny reason on stderr (always emitted alongside structured JSON).
    printf '%s\n' "$DENY" >&2
    # (b) Structured deny JSON on stdout via json.dumps (escapes all control chars, quotes,
    #     and backslashes): strict protojson (decision/reason only, exit 0) for Antigravity,
    #     and hookSpecificOutput + exit 2 for Claude Code. Fallback literal stays fail-closed.
    DENY_PAYLOAD="$(unset PYTHONPATH PYTHONUSERBASE PYTHONHOME; PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 python3 -c '
import json, sys
is_agy, msg = sys.argv[1], sys.argv[2]
if is_agy == "1":
    obj = {"decision": "deny", "reason": msg}
else:
    obj = {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": msg}}
sys.stdout.write(json.dumps(obj, separators=(",", ":")))
' "$IS_AGY" "$DENY" 2>/dev/null)"
    if [ "$IS_AGY" = "1" ]; then
        if [ -n "$DENY_PAYLOAD" ]; then
            printf '%s\n' "$DENY_PAYLOAD"
        else
            printf '{"decision":"deny","reason":"atlas-orchestrator guard-destructive: DENY"}\n'
        fi
        exit 0
    else
        if [ -n "$DENY_PAYLOAD" ]; then
            printf '%s\n' "$DENY_PAYLOAD"
        else
            printf '{"hookSpecificOutput":{"permissionDecision":"deny","permissionDecisionReason":"atlas-orchestrator guard-destructive: DENY"}}\n'
        fi
        # Exit 2 is CONFIRMED to block regardless of the JSON body (see header); it
        # is emitted here as the authoritative signal for Claude Code.
        exit 2
    fi
fi

# Not destructive → allow.
allow_exit
