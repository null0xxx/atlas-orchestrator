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

