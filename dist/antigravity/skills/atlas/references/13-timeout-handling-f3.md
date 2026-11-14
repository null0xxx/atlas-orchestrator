## Timeout handling (F3)
Subagents' exact timeout duration is **unconfirmed for Claude Code** (Kimi CLI measured a fixed
30-minute timeout; not yet independently measured on Claude Code — treat 30 min as a working
estimate, not a verified bound). Claude Code **does** document resume-by-id: a subagent can be
resumed via the `SendMessage` tool plus its agent ID, with IDs recoverable from transcript files
under the project's subagents directory. So:
- **Cap coder scope up front** so a single CODED dispatch is unlikely to exceed the ~30 min working
  estimate (narrow the files/behaviour per dispatch).
- **On a timeout,** record the timed-out agent id in the ledger
  (`ctxstore.advance(..., timeout_agent="<id>")` or `write_artifact`), then **degrade by
  re-dispatching a NARROWER sub-task** (a smaller slice of the same change) rather than retrying the
  same too-large task. **Prefer a fresh narrower re-dispatch over `SendMessage` resume as the
  default** — resume is now confirmed to exist, but a fresh bounded re-dispatch keeps the
  degradation ladder's assumptions simple; revisit this default once resume has been exercised
  live. Never treat a timeout as silent success.

**`verify_cmd` limits (lens 5).** `doesitrun.run_lens5` runs `verify_cmd` under two limits, both
constants in `scripts/doesitrun.py`: a **2048 MB resident-memory cap** (`MEM_LIMIT_MB`; a
`systemd-run --user --scope -p MemoryMax=2048M -p MemorySwapMax=0` cgroup where the host has one,
else a `ulimit -v` fallback, else none) and a **1500 s wall-clock budget** (`TIMEOUT_S`), at which
the whole process tree is killed. The coder's role file states both and gives it the capped
self-check, `python3 -m scripts.runcheck --cmd <verify_cmd>` (the command as one shell argument),
which prints the same result JSON.
What each kill looks like in `.atlas/<run_id>/runcheck.json`:
- **Cap kill:** `cap_exceeded: "memory"`, `ok: false`, a signal returncode (`-15` when systemd
  stops the scope after the kernel's OOM kill, `137` for a lone allocator) and usually EMPTY
  `stdout_tail`/`stderr_tail`. `cap_evidence` says how it is known: `"oom_kill"` means the
  kernel confirmed it — the scope's own `memory.events.local` showed both `oom` (its own limit
  reached) and `oom_kill` (a process killed); `"heuristic"` means it is only PROBABLY the cap — a
  process was OOM-killed but the scope's own limit was not confirmed (a host-wide OOM kill looks
  the same), or the counters were unreadable and systemd's `Result=oom-kill` or a signal death
  with nothing on either pipe is all there is. The `runcheck` defect's fix text names the cap. A
  cap kill is fixed by reducing the suite's peak memory (fewer parallel workers, smaller fixtures
  or data), **not by retrying**: the same run is killed again. The `ulimit` and `none` backends
  never report one (`ulimit -v` fails allocations instead of killing).
- **Wall-clock kill:** `timed_out: true` and `returncode: 124`; the fix text names the budget.
  Narrow or speed up the suite.
- `mem_backend` records the backend the reported run actually used (`none` after a fail-open
  re-run), so a RED under no cap is not mistaken for a cap kill.

