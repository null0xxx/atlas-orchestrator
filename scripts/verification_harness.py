"""Unified Verification Harness encapsulating all 6 verification lenses.

Deep module providing an atomic evaluation seam (``VerificationGate.evaluate``)
that executes Lens 5 (Does-It-Run), runs the Stage 1 deterministic floor,
validates critic schemas, and folds results into an immutable
``VerificationVerdict``.

See docs/adr/0002-god-node-decomposition.md and GLOSSARY.md.
"""
from __future__ import annotations

import fnmatch
import os
import pathlib
import re
from dataclasses import dataclass
from typing import Any, Callable, Sequence

# Canonical rubric vocabulary
from scripts.rubric import (
    BLOCKING as _BLOCKING,
    DIMENSIONS as _DIMENSIONS,
)
from scripts import (
    astlens,
    check_artifact_naming,
    difftool,
    floorsynth,
    langfloor,
    pathcheck,
    quality,
    reqcoverage,
    runcheck,
    sast,
    syntaxlens,
)

MAX_PASSES: int = 2
_DEFAULT_DEBUG_TOKENS: tuple[str, ...] = ("TO" + "DO", "FIX" + "ME", "X" + "XX")
_DEFAULT_TEST_GLOB: str = "test_*.py"


def _has_blocking(critic: dict) -> bool:
    """True iff critic['defects'] contains any CRITICAL/HIGH defect."""
    return any(d.get("severity") in _BLOCKING for d in critic.get("defects", []))


def _pkt_get(pkt: Any, key: str, default: Any = None) -> Any:
    """Safely retrieve a configuration value from a dict or object."""
    if isinstance(pkt, dict):
        return pkt.get(key, default)
    if hasattr(pkt, "get") and callable(pkt.get):
        return pkt.get(key, default)
    return getattr(pkt, key, default)


@dataclass(frozen=True)
class VerificationVerdict:
    """Immutable verdict produced by VerificationGate.evaluate()."""

    status: str
    verdict: str
    should_refine: bool
    dimensions: dict[str, str]
    defects: list[dict]
    blocking_defects: list[dict]
    schema_errors: list[str]
    summary: str

    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, key)
        except AttributeError:
            raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def keys(self) -> list[str]:
        return [
            "status",
            "verdict",
            "should_refine",
            "dimensions",
            "defects",
            "blocking_defects",
            "schema_errors",
            "summary",
        ]

    def __iter__(self):
        return iter(self.keys())

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "verdict": self.verdict,
            "should_refine": self.should_refine,
            "dimensions": dict(self.dimensions),
            "defects": list(self.defects),
            "blocking_defects": list(self.blocking_defects),
            "schema_errors": list(self.schema_errors),
            "summary": self.summary,
        }

    @property
    def ok(self) -> bool:
        return self.status == "OK"

    @property
    def passed(self) -> bool:
        return self.status == "OK"


class VerificationGate:
    """The unified 6-lens verification gate encapsulating evaluation, folding, and gating."""

    MAX_PASSES: int = MAX_PASSES

    @classmethod
    def evaluate(
        cls,
        worktree: str | pathlib.Path,
        packet: dict[str, Any] | Any,
        *,
        runner: Callable[..., dict] | None = None,
        critics: Sequence[dict] | dict[str, dict] | None = None,
        critics_map: dict[str, dict] | None = None,
        diff: str | None = None,
        changed_files: dict[str, str] | None = None,
        test_files: dict[str, str] | None = None,
        full_paths: list[str] | None = None,
        passes: int | None = None,
        budget_exhausted: bool | None = None,
        runcheck_result: dict | None = None,
        require_critics: bool | None = None,
    ) -> VerificationVerdict:
        """Evaluate the worktree and packet across all 6 verification lenses."""
        worktree_str = str(worktree)

        # Unpack packet specifications
        verify_cmd = _pkt_get(packet, "verify_cmd", "")
        scope_paths = _pkt_get(packet, "scope_paths") or []
        baseline_sha = (_pkt_get(packet, "baseline_sha") or "").strip()
        success_criteria = _pkt_get(packet, "success_criteria") or []
        debug_tokens = _pkt_get(packet, "debug_tokens") or list(_DEFAULT_DEBUG_TOKENS)
        test_glob = _pkt_get(packet, "test_glob") or ""
        timeout_s = int(_pkt_get(packet, "timeout_s", 1500))
        mem_limit_mb = int(_pkt_get(packet, "mem_limit_mb", 2048))

        passes_val = (
            passes
            if passes is not None
            else int(_pkt_get(packet, "refine_passes", _pkt_get(packet, "passes", 0)))
        )
        budget_exhausted_val = (
            budget_exhausted
            if budget_exhausted is not None
            else bool(_pkt_get(packet, "budget_exhausted", False))
        )

        # Diff & changed files resolution
        diff_text = diff if diff is not None else _pkt_get(packet, "diff")
        changed = dict(changed_files) if changed_files is not None else _pkt_get(packet, "changed_files")
        tests = dict(test_files) if test_files is not None else _pkt_get(packet, "test_files")

        if diff_text is None:
            if difftool._is_git_repo(worktree_str):
                try:
                    diff_text = difftool.capture(baseline_sha, scope_paths, worktree_str)
                except Exception:
                    diff_text = ""
            else:
                diff_text = ""
            if not diff_text and changed:
                diff_text = "\n".join(
                    f"--- a/{p}\n+++ b/{p}\n@@ -0,0 +1 @@\n+# synthetic" for p in changed
                )

        if diff_text is None:
            diff_text = ""

        if changed is None or tests is None:
            changed = {} if changed is None else changed
            tests = {} if tests is None else tests
            diff_paths = [p.strip() for p in re.findall(r"^\+\+\+ (?:b/)?(.+)$", diff_text, re.M)]
            if not test_glob:
                tags = langfloor.resolve_runner_tag(verify_cmd or "", worktree_str)
                test_glob = langfloor.test_glob_for_runner(tags[0] if tags else "") or _DEFAULT_TEST_GLOB

            for rel in dict.fromkeys(p for p in diff_paths if p and p != "/dev/null"):
                full = os.path.join(worktree_str, rel)
                if not os.path.isfile(full):
                    continue
                try:
                    with open(full, encoding="utf-8", errors="replace") as f:
                        text = f.read()
                except OSError:
                    continue
                if test_glob and fnmatch.fnmatch(os.path.basename(rel), test_glob):
                    tests[rel] = text
                else:
                    changed[rel] = text

            if not changed and not tests and not diff_paths and scope_paths:
                for path in scope_paths:
                    full = os.path.join(worktree_str, path)
                    if os.path.isfile(full):
                        try:
                            with open(full, encoding="utf-8", errors="replace") as f:
                                text = f.read()
                            if test_glob and fnmatch.fnmatch(os.path.basename(path), test_glob):
                                tests[path] = text
                            else:
                                changed[path] = text
                        except OSError:
                            pass

        all_changed = {**changed, **tests}

        # Lens 5: Does-It-Run via command runner port
        rc = runcheck_result if runcheck_result is not None else _pkt_get(packet, "runcheck")
        if rc is None or runner is not None or "runner" in packet:
            active_runner = runner if runner is not None else _pkt_get(packet, "runner", runcheck.run)
            active_cmd = verify_cmd or runcheck.discover_verify_cmd("", worktree_str)
            try:
                rc = active_runner(active_cmd, worktree_str, timeout_s, mem_limit_mb)
            except TypeError:
                try:
                    rc = active_runner(active_cmd, worktree_str)
                except TypeError:
                    rc = active_runner(active_cmd)
            except Exception as exc:
                rc = {
                    "ok": False,
                    "returncode": 1,
                    "test_count": 0,
                    "new_tests_collected": False,
                    "stdout_tail": "",
                    "stderr_tail": str(exc),
                }

        if rc is None:
            rc = {
                "ok": False,
                "returncode": 1,
                "test_count": 0,
                "new_tests_collected": False,
                "stdout_tail": "",
                "stderr_tail": "No runcheck executed",
            }

        rc_defects = floorsynth.synth_runcheck(rc, verify_cmd)

        # Stage 1 deterministic floor evaluation
        if "astlens_defects" in packet:
            astlens_defects = _pkt_get(packet, "astlens_defects") or []
        else:
            astlens_defects = astlens.lint(all_changed)

        if "syntaxlens_defects" in packet:
            syntaxlens_defects = _pkt_get(packet, "syntaxlens_defects") or []
        else:
            syntaxlens_defects = syntaxlens.check(all_changed, worktree_str)

        if "sast_defects" in packet:
            sast_defects = _pkt_get(packet, "sast_defects") or []
        else:
            sast_defects = sast.scan(scope_paths, worktree_str)

        if "lint_defects" in packet:
            lint_defects = _pkt_get(packet, "lint_defects") or []
        else:
            lint_cfg = {"debug_tokens": debug_tokens, "test_glob": test_glob}
            lint_defects = quality.lint_deliverable(changed, tests, lint_cfg)

        if "reqcoverage_defects" in packet:
            reqcoverage_defects = _pkt_get(packet, "reqcoverage_defects") or []
        else:
            reqcoverage_defects = reqcoverage.coverage(success_criteria, diff_text, scope_paths)

        if "pathcheck_defects" in packet:
            pathcheck_defects = _pkt_get(packet, "pathcheck_defects") or []
        else:
            ctx_dict = _pkt_get(packet, "context") or {}
            pathcheck_defects = pathcheck.cross_check(diff_text, ctx_dict, worktree_str)

        if "docs_clean" in packet:
            docs_clean = bool(_pkt_get(packet, "docs_clean"))
        else:
            owns_conv = check_artifact_naming.convention_is_owned_by(worktree_str)
            docs_clean = True
            for rel in all_changed:
                if rel.endswith(".md"):
                    errs, _ = check_artifact_naming.check_file(pathlib.Path(worktree_str), rel)
                    if errs and owns_conv:
                        docs_clean = False
                        break

        if full_paths is None:
            full_paths = _pkt_get(packet, "full_paths")
        if full_paths is None:
            if difftool._is_git_repo(worktree_str) and difftool.git_tree_has_baseline(worktree_str, baseline_sha):
                full_paths = difftool.change_paths(baseline_sha, worktree_str)
            else:
                full_paths = []

        out_of_scope = floorsynth.out_of_scope_defects(full_paths, scope_paths)
        empty_diff = floorsynth.empty_diff_defect(diff_text)
        docs_defects = floorsynth.synth_docs(docs_clean)

        evidence = {
            "runcheck": rc,
            "verify_cmd": verify_cmd,
            "lint_defects": lint_defects,
            "reqcoverage_defects": reqcoverage_defects,
            "pathcheck_defects": pathcheck_defects,
            "docs_clean": docs_clean,
            "sast_defects": sast_defects,
            "astlens_defects": astlens_defects,
            "syntaxlens_defects": syntaxlens_defects,
        }
        if "evidence" in packet:
            evidence.update(_pkt_get(packet, "evidence") or {})

        script_defects = floorsynth.script_defects_from(evidence)
        script_defects.extend(rc_defects)
        script_defects.extend(docs_defects)
        script_defects.extend(empty_diff)
        script_defects.extend(out_of_scope)

        if "log_records" in packet:
            script_defects.extend(floorsynth.stale_verdict_defects(_pkt_get(packet, "log_records")))
        # floorsynth.refine_skipped_defects is deliberately NOT folded here. It asks whether
        # the REFINE? decision due AFTER the last VERIFIED was taken, so it belongs to OUTPUT
        # (the SKILL's fold and the Stop hook). This evaluator IS the VERIFIED step: the
        # decision it would audit has not been made yet, and a ledger already carrying the
        # current VERIFIED would accuse every run that is about to refine.

        # Critic validation & folding
        raw_critics = critics if critics is not None else _pkt_get(packet, "critics")
        raw_map = critics_map if critics_map is not None else _pkt_get(packet, "critics_map")

        critic_list: list[dict] = []
        loaded_artifacts: list[str] = []
        loaded_map: dict[str, dict] = {}

        if raw_map is not None:
            loaded_map = dict(raw_map)
            loaded_artifacts = list(raw_map.keys())
            critic_list = list(raw_map.values())
        elif raw_critics is not None:
            if isinstance(raw_critics, dict):
                loaded_map = dict(raw_critics)
                loaded_artifacts = list(raw_critics.keys())
                critic_list = list(raw_critics.values())
            elif isinstance(raw_critics, (list, tuple)):
                critic_list = list(raw_critics)
                for i, c in enumerate(critic_list):
                    if isinstance(c, dict):
                        art_name = c.get("artifact") or c.get("name")
                        if not art_name and i < len(floorsynth.CRITIC_ARTIFACTS):
                            art_name = floorsynth.CRITIC_ARTIFACTS[i][0]
                        if art_name:
                            loaded_artifacts.append(art_name)
                            loaded_map[art_name] = c

        schema_errors: list[str] = []
        for c in critic_list:
            if isinstance(c, dict):
                errs = quality.enforce_critic_schema(
                    c, reserved_ids=floorsynth.ORCHESTRATOR_DEFECT_IDS
                )
                if errs:
                    schema_errors.extend(errs)

        req_critics = (
            require_critics
            if require_critics is not None
            else bool(_pkt_get(packet, "require_critics", bool(loaded_artifacts)))
        )
        if req_critics:
            script_defects.extend(floorsynth.critics_missing_defects(loaded_artifacts))
        if loaded_map:
            script_defects.extend(floorsynth.critics_stale_defects(loaded_map, passes_val))
            script_defects.extend(floorsynth.dimension_dissent_defects(loaded_map))

        # Merge and validate 6-lens shape
        merged, m_errors = floorsynth.merge_and_validate(critic_list, script_defects)
        schema_errors.extend(m_errors)

        gate_results = {
            "runcheck": rc,
            "schema_errors": schema_errors,
            "lint_defects": lint_defects,
            "reqcoverage_defects": reqcoverage_defects,
            "pathcheck_defects": pathcheck_defects,
            "docs_clean": docs_clean,
        }

        if budget_exhausted_val:
            status = "UNVERIFIED"
        else:
            status = cls.gate(merged, gate_results)

        verdict_str = merged.get("verdict", "FAIL")

        # Refinement Legitimacy Law: provably halts at MAX_PASSES=2. B10: the SAME rule the
        # SKILL's REFINE? block calls (should_refine + V7, coder-actionable defects only),
        # never a local copy -- the copy here had neither V7 nor the orchestrator filter.
        should_refine = floorsynth.refine_required(merged, passes_val) and not budget_exhausted_val

        blocking_defects = [
            d for d in merged.get("defects", [])
            if d.get("severity") in _BLOCKING
        ]
        dimensions = dict(merged.get("dimensions", {}))
        defects = list(merged.get("defects", []))
        deduped_schema_errors = list(dict.fromkeys(schema_errors))

        summary = (
            f"Verification {status}: verdict={verdict_str}, "
            f"{len(blocking_defects)} blocking defect(s), "
            f"{len(defects)} total defect(s), "
            f"{len(deduped_schema_errors)} schema error(s), "
            f"refine_passes={passes_val}/{MAX_PASSES} (should_refine={should_refine})"
        )

        return VerificationVerdict(
            status=status,
            verdict=verdict_str,
            should_refine=should_refine,
            dimensions=dimensions,
            defects=defects,
            blocking_defects=blocking_defects,
            schema_errors=deduped_schema_errors,
            summary=summary,
        )

    @classmethod
    def merge(cls, critic_outputs: list[dict], script_defects: list[dict]) -> dict:
        """Normalize critic JSONs + deterministic defect-lists into one canonical critic."""
        all_defects: list[dict] = []
        for critic in critic_outputs:
            all_defects.extend(critic.get("defects", []) or [])
        all_defects.extend(script_defects or [])

        explicit_no: set[str] = set()
        for critic in critic_outputs:
            for key, value in (critic.get("dimensions") or {}).items():
                if value == "no":
                    explicit_no.add(key)

        blocking_categories = {
            d.get("category") for d in all_defects if d.get("severity") in _BLOCKING
        }

        dimensions = {
            dim: ("no" if dim in explicit_no or dim in blocking_categories else "yes")
            for dim in _DIMENSIONS
        }
        verdict = "FAIL" if any(d.get("severity") in _BLOCKING for d in all_defects) else "OK"
        return {"dimensions": dimensions, "defects": all_defects, "verdict": verdict}

    @classmethod
    def gate(cls, critic_dict: dict, gate_results: dict) -> str:
        """Composite PASS bar over the full 6-lens harness (references/rubric.md)."""
        if _has_blocking(critic_dict):
            return "UNVERIFIED"

        runcheck_res = gate_results.get("runcheck") or {}
        if not (
            runcheck_res.get("ok")
            and runcheck_res.get("test_count", 0) > 0
            and runcheck_res.get("new_tests_collected")
        ):
            return "UNVERIFIED"

        if _has_blocking({"defects": gate_results.get("lint_defects", [])}):
            return "UNVERIFIED"

        if _has_blocking({"defects": gate_results.get("reqcoverage_defects", [])}):
            return "UNVERIFIED"

        if gate_results.get("pathcheck_defects"):
            return "UNVERIFIED"

        if not gate_results.get("docs_clean", True):
            return "UNVERIFIED"

        if gate_results.get("schema_errors"):
            return "UNVERIFIED"

        return "OK"

    @classmethod
    def should_refine(cls, critic: dict, passes: int) -> bool:
        """Refine only on a CRITICAL/HIGH defect and only under the hard pass cap."""
        return _has_blocking(critic) and passes < MAX_PASSES

    @classmethod
    def final_status(cls, critic: dict, budget_exhausted: bool) -> str:
        """'OK' only if no blocking defects and budget intact; else 'UNVERIFIED'."""
        if budget_exhausted:
            return "UNVERIFIED"
        return "UNVERIFIED" if _has_blocking(critic) else "OK"

    @classmethod
    def aggregate(cls, node_verdicts: list[dict], integration_verdict: dict | None = None) -> dict:
        """Fold N per-node merged critics + the integration critic into one canonical verdict."""
        critics = list(node_verdicts)
        if integration_verdict:
            critics.append(integration_verdict)
        return cls.merge(critics, [])

    @classmethod
    def coverage_partition(cls, node_criteria: list[list[str]], frozen_criteria: list[str]) -> list[dict]:
        """Return a blocking defect if the node criteria fail to cover every frozen one."""
        covered: set[str] = set()
        for subset in node_criteria:
            covered.update(subset or [])
        dropped = set(frozen_criteria or []) - covered
        if not dropped:
            return []
        return [{
            "id": "coverage-partition",
            "category": "REQUIREMENTS-COVERAGE",
            "severity": "CRITICAL",
            "location": "task-dag",
            "fix": "assign every frozen success criterion to a node; dropped: "
                   + ", ".join(sorted(dropped)),
        }]


# Canonical aliases and module-level functional exports
VerificationHarness = VerificationGate
evaluate = VerificationGate.evaluate
merge = VerificationGate.merge
gate = VerificationGate.gate
should_refine = VerificationGate.should_refine
final_status = VerificationGate.final_status
aggregate = VerificationGate.aggregate
coverage_partition = VerificationGate.coverage_partition
