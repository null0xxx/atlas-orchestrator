#!/bin/sh
# stop-completeness.sh — atlas-orchestrator Claude Code Stop hook: completeness control.
#
# Claude Code ONLY (registered in hooks/hooks.json under "Stop"; the Antigravity
# bundle's own root hooks.json does not register it). On every Stop of the main
# session it asks scripts/stop_completeness.py whether this session invoked
# /atlas-orchestrator:atlas (or atlas-weave / atlas-resume) and left that run
# incomplete: no run ledger, stopped before OUTPUT, no final_status, or a VERIFIED
# whose ledger skipped a mandatory stage. If so it prints
#   {"decision": "block", "reason": "..."}
# on stdout (Claude Code's JSON Stop-hook control) at most MAX_BLOCKS times per
# invocation, then lets the stop through with a systemMessage and an
# INCOMPLETE/UNVERIFIED record under .atlas/. Legitimate stops (no invocation,
# ping, a run parked awaiting input, the precondition abort, a cancelled or
# finished run) print nothing. See the module docstring for the full rule.
#
# FAIL-OPEN: the decision travels on stdout with exit status 0, never as exit 2,
# so the EXIT trap below can force 0 on any failure without turning an error into
# a block. A missing python3, an unparsable payload or any internal error prints
# nothing and exits 0: a bug in this hook must never wedge an unrelated session.
#
# The module is run BY PATH from the plugin root under an isolated interpreter
# (-I: no cwd, no user site, no PYTHON* environment; -B: no bytecode), because the
# hook's cwd is the session's working directory -- untrusted target code.
trap 'exit 0' EXIT INT TERM
[ -n "${KIMI_ATLAS_NO_HOOK:-}" ] && exit 0
ROOT="$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)"
[ -f "$ROOT/scripts/stop_completeness.py" ] || exit 0
PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 python3 -I -B "$ROOT/scripts/stop_completeness.py" hook 2>/dev/null
exit 0
