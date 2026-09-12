"""Deterministic, capability-based model-tier selection for the opencode runtime.

WHY THIS EXISTS. The Claude Code target names its tiers directly — `model: opus` /
`model: sonnet` in each `agents/<role>.md` frontmatter (see "Model tiers" in
`README.md` for the criterion). opencode cannot work that way: it is
provider-agnostic, and the available model set differs per install. Measured on
the development machine, `opencode models` returned **151 models, none of them
Anthropic** — so a committed `model:` string in `runtimes/opencode/agent/*.md`
would break every install that does not happen to have that provider.

The previous answer was "write the model names into your own opencode.json by
hand". That is not a policy, it is a guess that rots: the operator has to know
which of 151 models can even *hold* a role, and re-decide every time their
provider set changes.

WHAT THIS DOES INSTEAD. `opencode models --verbose` emits, per model, the exact
metadata the decision needs:

    capabilities.toolcall    -- can it call tools at all (112 of 151 here)
    capabilities.reasoning   -- does it reason before answering (83 of 151)
    capabilities.interleaved -- interleaved thinking (25 of 151)
    limit.context/output     -- how much it can hold and emit
    cost.input/output        -- price per token
    status                   -- "active" or not

So the tier can be *derived* rather than declared. The eligibility half is not a
preference at all — it is a correctness gate: a role dispatched to a model
without `toolcall` cannot read a file, run a command, or return a structured
result. It does not do the job badly; it cannot do the job.

``status`` CANNOT BE TRUSTED, AND THAT IS NOT A GUESS. Measured 2026-09-12:
``nvidia/mistralai/ministral-14b-instruct-2512`` reported ``status: "active"`` in
this very metadata, was selected by an earlier version of this script, was written
into a live config, and then failed the first real dispatch with **HTTP 410 Gone --
"reached its end of life on 2026-07-27"**. The catalogue had been stale for six
weeks. Its only distinguishing signal was ``release_date`` (2025-12-02, against
2026-04-24 for the model that worked), and a date is a proxy, not a fact.

So the selector no longer hands you a config it has not PROVEN. `probe_model()`
makes one minimal real call per candidate, and `assign(..., verify=...)` walks the
ranked list until a candidate actually answers -- reporting every one it had to
skip. A tier that cannot be dispatched is not a tier, and discovering that at
selection time costs one trivial call; discovering it at dispatch time costs a
failed run.

PURITY. Everything that decides is a pure function over already-parsed model
dicts (`eligible`, `rank_strong`, `rank_fast`, `assign`), so the ranking is
unit-tested without a network call or a subprocess. Only `discover()` and
`apply_to_config()` touch the world. Same split as the rest of `scripts/`.
"""
from __future__ import annotations

import json
import subprocess

# --- the tier POLICY (mirrors README.md "Model tiers" and _REQUIRED_MODEL_TIER) ---
# STRONG: writes, or its output is not mechanically falsifiable, or it steers writes.
STRONG_ROLES = (
    "elite-coder",
    "planner",
    "correctness-critic",
    "code-quality-critic",
    "security-critic",
    "integration-critic",
)
# FAST: read-only, deterministically gated, failure caught-and-retried.
FAST_ROLES = ("context-scout",)

# A role packet plus repo context plus a diff does not fit in a toy window. Below
# this the model cannot hold the job even if it can call tools, so it is excluded
# on the same correctness grounds as a missing toolcall.
MIN_CONTEXT = 32_000
# The coder must be able to emit a whole file; a tiny output cap truncates a diff.
MIN_OUTPUT = 4_000


def eligible(models):
    """Models that can hold an atlas role AT ALL. Not taste — capability.

    A model without ``toolcall`` cannot read, run, or return structured output,
    so it cannot perform any of the seven roles. Context/output floors are the
    same kind of gate: below them the packet does not fit or the diff truncates.
    """
    out = []
    for m in models:
        caps = m.get("capabilities") or {}
        lim = m.get("limit") or {}
        if not caps.get("toolcall"):
            continue
        if m.get("status") not in (None, "active"):
            continue
        if int(lim.get("context") or 0) < MIN_CONTEXT:
            continue
        if int(lim.get("output") or 0) < MIN_OUTPUT:
            continue
        out.append(m)
    return out


def _qualified_id(m):
    return "%s/%s" % (m.get("providerID"), m.get("id"))


def _strong_key(m):
    """Rank for the high-judgment tier: capability first, capacity second.

    Cost is deliberately NOT a term. These roles exist because their output is
    not mechanically falsifiable; picking a cheaper one to save tokens is the
    exact inversion this whole policy was written to correct.
    """
    caps = m.get("capabilities") or {}
    lim = m.get("limit") or {}
    return (
        bool(caps.get("reasoning")),
        bool(caps.get("interleaved")),
        int(lim.get("context") or 0),
        int(lim.get("output") or 0),
        _qualified_id(m),          # total order: ties never depend on input order
    )


def _fast_key(m):
    """Rank for the mechanical tier: NOT-reasoning first, then cheap, then roomy.

    `context-scout` locates files, shas them, and emits a fixed JSON shape -- its
    own body says "Output **only** facts -- no prose, no recommendations, no
    implementation" -- and a wrong path is caught by ``pathcheck.cross_check``.
    A reasoning model is the wrong shape for that: slower, dearer, and its extra
    capability is spent on a task with nothing to deliberate about.

    Cost is only the SECOND term, and that is a correction of a real defect found
    by running this against a live install. Ranking on cost alone looked right
    and was not: of 110 eligible models on the development machine, **79 reported
    ``cost: 0``** -- because the field collapses "genuinely free" and "price not
    reported" into the same value. With 72% of the field tied at zero the sort
    fell through to the alphabetical tie-break and handed the MECHANICAL role a
    premium reasoning model, which is exactly backwards. ``capabilities.reasoning``
    is populated for every model, so it is the term that can actually carry the
    decision; cost stays as a tie-break for the installs where it is real.
    """
    caps = m.get("capabilities") or {}
    cost = m.get("cost") or {}
    lim = m.get("limit") or {}
    total_cost = float(cost.get("input") or 0) + float(cost.get("output") or 0)
    return (
        bool(caps.get("reasoning")),     # False (no reasoning) sorts first
        total_cost,                      # then cheapest, where the field is real
        -int(lim.get("context") or 0),   # then roomiest -- headroom is free upside
        _qualified_id(m),                # total order
    )


def rank_strong(models):
    """Eligible models, best-for-judgment first."""
    return sorted(eligible(models), key=_strong_key, reverse=True)


def rank_fast(models):
    """Eligible models, cheapest-that-qualifies first."""
    return sorted(eligible(models), key=_fast_key)


def _first_that_verifies(ranked, verify, skipped):
    """Walk a ranked list until one candidate actually answers. Pure given `verify`."""
    for m in ranked:
        qid = _qualified_id(m)
        if verify is None or verify(qid):
            return m
        skipped.append(qid)
    return None


def assign(models, strong_roles=STRONG_ROLES, fast_roles=FAST_ROLES, verify=None):
    """Return ``(tiers, report)``: role -> qualified model id, plus the evidence.

    Degrades explicitly rather than silently: with exactly one eligible model
    every role takes it and ``report['degraded']`` says so, because a single
    model is a real answer ("you have one usable model") and pretending to tier
    it would be a lie. With none, ``tiers`` is empty and the caller must stop.
    """
    strong = rank_strong(models)
    fast = rank_fast(models)
    unreachable: list[str] = []
    report = {
        "eligible_count": len(strong),
        "considered_count": len(models),
        "rejected_count": len(models) - len(strong),
        "degraded": False,
        "strong_pick": None,
        "fast_pick": None,
        "strong_runners_up": [_qualified_id(m) for m in strong[1:4]],
        "unreachable": unreachable,
        "verified": verify is not None,
    }
    if not strong:
        return {}, report

    strong_pick = _first_that_verifies(strong, verify, unreachable)
    if strong_pick is None:
        report["eligible_count"] = 0
        return {}, report
    # The fast pick must never be the strong pick unless that is all there is --
    # otherwise "tiering" silently collapses to one model and the operator cannot
    # tell whether that was chosen or merely fell out.
    fast_pick = _first_that_verifies(
        [m for m in fast if _qualified_id(m) != _qualified_id(strong_pick)],
        verify, unreachable,
    ) or strong_pick
    if _qualified_id(fast_pick) == _qualified_id(strong_pick):
        report["degraded"] = True

    report["strong_pick"] = _qualified_id(strong_pick)
    report["fast_pick"] = _qualified_id(fast_pick)

    tiers = {r: _qualified_id(strong_pick) for r in strong_roles}
    tiers.update({r: _qualified_id(fast_pick) for r in fast_roles})
    return tiers, report


# --------------------------- impure edges ---------------------------

def parse_models_verbose(raw):
    """Parse `opencode models --verbose` output.

    The stream interleaves a bare ``provider/id`` line with a JSON object, so a
    line-based parse would drop every model. Decode objects positionally instead.
    """
    models, dec, i = [], json.JSONDecoder(), 0
    while i < len(raw):
        j = raw.find("{", i)
        if j < 0:
            break
        try:
            obj, end = dec.raw_decode(raw, j)
        except ValueError:
            i = j + 1
            continue
        if isinstance(obj, dict) and "id" in obj and "providerID" in obj:
            models.append(obj)
        i = end
    return models


def probe_model(qualified_id, timeout_s=120):
    """One minimal real call. True iff the model actually answers.

    Fail-CLOSED on purpose: a model that errors, times out, or is retired is not
    usable, and the whole point of this probe is that the catalogue's own
    ``status`` field said otherwise.
    """
    try:
        proc = subprocess.run(
            ["opencode", "run", "--model", qualified_id, "reply with exactly: OK"],
            capture_output=True, text=True, timeout=timeout_s,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    blob = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        return False
    # opencode exits 0 even when the provider refuses, so read the transcript.
    for marker in ("end of life", "no longer available", '"status":410',
                   "Gone", "Error:", "failed"):
        if marker in blob:
            return False
    return "OK" in blob


def discover(timeout_s=180):
    """Ask the installed opencode binary what models this host actually has."""
    proc = subprocess.run(
        ["opencode", "models", "--verbose"],
        capture_output=True, text=True, timeout=timeout_s,
    )
    return parse_models_verbose(proc.stdout)


def apply_to_config(config_path, tiers):
    """Merge the tier block into an opencode config, preserving everything else."""
    with open(config_path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    agents = cfg.setdefault("agent", {})
    for role, model in sorted(tiers.items()):
        agents.setdefault(role, {})["model"] = model
    with open(config_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return cfg


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", metavar="CONFIG",
                    help="merge the tier block into this opencode.json")
    ap.add_argument("--json", action="store_true", help="emit the tier block only")
    ap.add_argument("--no-verify", action="store_true",
                    help="skip the live probe (faster; trusts the catalogue's "
                         "`status` field, which is known to go stale)")
    args = ap.parse_args(argv)

    models = discover()
    verify = None if args.no_verify else probe_model
    tiers, report = assign(models, verify=verify)
    if not tiers:
        print("NO ELIGIBLE MODEL: of %d models, none had toolcall + status=active "
              "+ context>=%d + output>=%d. atlas cannot run on this opencode "
              "install." % (report["considered_count"], MIN_CONTEXT, MIN_OUTPUT))
        return 1

    if args.json:
        print(json.dumps({"agent": {r: {"model": m} for r, m in sorted(tiers.items())}},
                         indent=2))
    else:
        print("considered %d models; %d eligible (toolcall + active + context>=%d "
              "+ output>=%d), %d rejected"
              % (report["considered_count"], report["eligible_count"],
                 MIN_CONTEXT, MIN_OUTPUT, report["rejected_count"]))
        print("  strong tier -> %s" % report["strong_pick"])
        if report["strong_runners_up"]:
            print("    runners-up: %s" % ", ".join(report["strong_runners_up"]))
        print("  fast tier   -> %s" % report["fast_pick"])
        if report["unreachable"]:
            print("  SKIPPED as unreachable (the catalogue listed them as active, "
                  "a real call said otherwise):")
            for qid in report["unreachable"]:
                print("    x %s" % qid)
        if not report["verified"]:
            print("  NOT VERIFIED (--no-verify): these picks rest on the "
                  "catalogue's `status` field alone.")
        if report["degraded"]:
            print("  DEGRADED: only one eligible model, so every role takes it.")
        print()
        for role, model in sorted(tiers.items()):
            print("  %-20s %s" % (role, model))

    if args.apply:
        apply_to_config(args.apply, tiers)
        print("\napplied to %s" % args.apply)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
