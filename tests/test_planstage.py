"""Unit tests for scripts.planstage — the DECOMPOSED-stage validation + coercion.

Pins the degrade-to-atlas guarantee (any unusable planner output reduces to the
single-node DAG) at the data-model level, using P6's plandag + verdict.
"""
from __future__ import annotations

import pathlib
import unittest

from scripts import planstage, plandag, verdict, validate

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_PLANNER_MD = _ROOT / "agents" / "planner.md"

_PACKET = {
    "intent": "do the thing",
    "success_criteria": ["c1", "c2"],
    "scope_paths": ["src/a.py", "src/b.py"],
    "verify_cmd": "python3 -m unittest",
}
_CAPS = {"depth_max": 4, "node_max": 12, "gas": 100}


class SingleNodeDagTests(unittest.TestCase):
    def test_one_leaf_covers_the_whole_packet(self) -> None:
        dag = planstage.single_node_dag(_PACKET, _CAPS)
        self.assertEqual(list(dag["nodes"]), ["root"])
        node = dag["nodes"]["root"]
        self.assertEqual(node["kind"], "LEAF")
        self.assertEqual(node["success_criteria_subset"], ["c1", "c2"])
        self.assertEqual(node["scope_paths"], ["src/a.py", "src/b.py"])
        self.assertEqual(node["verify_cmd"], "python3 -m unittest")

    def test_single_node_dag_is_valid_and_covers_all_criteria(self) -> None:
        dag = planstage.single_node_dag(_PACKET, _CAPS)
        self.assertTrue(plandag.is_dag(dag["nodes"]))
        self.assertEqual(plandag.disjoint(dag["nodes"]), [])
        subsets = [n["success_criteria_subset"] for n in dag["nodes"].values()]
        self.assertEqual(verdict.coverage_partition(subsets, _PACKET["success_criteria"]), [])

    def test_meta_carries_caps(self) -> None:
        dag = planstage.single_node_dag(_PACKET, _CAPS)
        self.assertEqual(dag["meta"]["node_max"], 12)
        self.assertEqual(dag["meta"]["gas_remaining"], 100)


def _node(scope, crit, deps=None):
    return {"kind": "LEAF", "depth": 1, "deps": deps or [],
            "scope_paths": scope, "success_criteria_subset": crit}


class ValidatePlannerDagTests(unittest.TestCase):
    def test_valid_disjoint_covering_dag_has_no_defects(self) -> None:
        dag = {"nodes": {"a": _node(["src/a.py"], ["c1"]),
                         "b": _node(["src/b.py"], ["c2"])}}
        self.assertEqual(planstage.validate_planner_dag(dag, ["c1", "c2"]), [])

    def test_cyclic_dag_is_critical(self) -> None:
        dag = {"nodes": {"a": _node(["src/a.py"], ["c1"], deps=["b"]),
                         "b": _node(["src/b.py"], ["c2"], deps=["a"])}}
        defects = planstage.validate_planner_dag(dag, ["c1", "c2"])
        self.assertTrue(any(d["category"] == "CORRECTNESS" and d["severity"] == "CRITICAL"
                            for d in defects))

    def test_overlapping_scopes_flagged(self) -> None:
        dag = {"nodes": {"a": _node(["src"], ["c1"]),
                         "b": _node(["src/a.py"], ["c2"])}}
        defects = planstage.validate_planner_dag(dag, ["c1", "c2"])
        self.assertTrue(any(d["id"].startswith("scope-overlap") for d in defects))

    def test_dropped_criterion_flagged(self) -> None:
        dag = {"nodes": {"a": _node(["src/a.py"], ["c1"])}}
        defects = planstage.validate_planner_dag(dag, ["c1", "c2"])
        self.assertTrue(any(d["category"] == "REQUIREMENTS-COVERAGE" for d in defects))


class CoerceDagTests(unittest.TestCase):
    def _valid_output(self):
        return {"nodes": {"a": _node(["src/a.py"], ["c1"]),
                          "b": _node(["src/b.py"], ["c2"])}}

    def test_valid_output_keeps_the_planner_nodes(self) -> None:
        out = self._valid_output()
        coerced = planstage.coerce_dag(out, _PACKET, _CAPS)
        self.assertEqual(coerced["nodes"], self._valid_output()["nodes"])
        self.assertEqual(sorted(coerced["nodes"]), ["a", "b"])  # not the degrade's "root"

    def test_valid_output_is_seeded_with_meta_from_the_caps(self) -> None:
        # #69 (a): a usable planner DAG used to come back without meta, so the
        # scheduler read gas_remaining as 0 and the SCHEDULE loop ended at once.
        caps = {"depth_max": 3, "node_max": 7, "gas": 41}
        coerced = planstage.coerce_dag(self._valid_output(), _PACKET, caps)
        self.assertEqual(coerced["meta"], {"depth_max": 3, "node_max": 7,
                                           "gas_remaining": 41, "next_seq": 0})
        self.assertEqual(coerced["meta"], planstage.single_node_dag(_PACKET, caps)["meta"])
        self.assertEqual(coerced["jobs"], [])

    def test_valid_output_is_copied_never_mutated(self) -> None:
        out = self._valid_output()
        coerced = planstage.coerce_dag(out, _PACKET, _CAPS)
        self.assertEqual(out, self._valid_output())       # no meta/jobs added to the input
        self.assertNotIn("meta", out)
        coerced["nodes"]["a"]["scope_paths"].append("src/z.py")
        self.assertEqual(out["nodes"]["a"]["scope_paths"], ["src/a.py"])  # deep, not shallow

    def test_root_caps_win_over_a_planner_supplied_meta_and_jobs(self) -> None:
        # The planner is an LLM: its meta cannot raise the halting caps, and its
        # jobs cannot pre-mark work DONE. Both are replaced by the root's.
        out = self._valid_output()
        out["meta"] = {"gas_remaining": 10**6, "depth_max": 99, "node_max": 99,
                       "next_seq": 5, "extra": 1}
        out["jobs"] = [{"job_id": "a#0", "node_id": "a", "state": "DONE"}]
        coerced = planstage.coerce_dag(out, _PACKET, _CAPS)
        self.assertEqual(coerced["meta"], planstage.single_node_dag(_PACKET, _CAPS)["meta"])
        self.assertEqual(coerced["jobs"], [])

    def test_valid_output_without_caps_gas_gets_the_single_node_default(self) -> None:
        caps = {"depth_max": 4, "node_max": 12}
        coerced = planstage.coerce_dag(self._valid_output(), _PACKET, caps)
        self.assertEqual(coerced["meta"]["gas_remaining"], plandag.MAX_ATTEMPTS + 1)

    def test_unsafe_node_key_degrades(self) -> None:
        # A node id becomes a run key, a directory and a shell word: an id that is not a
        # safe run id must never reach the scheduler.
        for bad in ("$(id)", "../x", "a/b", "-rf", "..", "", "a b"):
            with self.subTest(key=bad):
                out = {"nodes": {bad: _node(["src/a.py"], ["c1"]),
                                 "b": _node(["src/b.py"], ["c2"])}}
                self.assertEqual(planstage.coerce_dag(out, _PACKET, _CAPS),
                                 planstage.single_node_dag(_PACKET, _CAPS))

    def test_safe_node_keys_are_kept(self) -> None:
        out = {"nodes": {"n1.2": _node(["src/a.py"], ["c1"]),
                         "feat_b-x": _node(["src/b.py"], ["c2"])}}
        self.assertEqual(sorted(planstage.coerce_dag(out, _PACKET, _CAPS)["nodes"]),
                         ["feat_b-x", "n1.2"])

    def test_non_dict_degrades(self) -> None:
        degraded = planstage.coerce_dag("not a dag", _PACKET, _CAPS)
        self.assertEqual(degraded, planstage.single_node_dag(_PACKET, _CAPS))

    def test_empty_nodes_degrades(self) -> None:
        self.assertEqual(planstage.coerce_dag({"nodes": {}}, _PACKET, _CAPS),
                         planstage.single_node_dag(_PACKET, _CAPS))

    def test_over_node_max_degrades(self) -> None:
        caps = {"depth_max": 4, "node_max": 1, "gas": 100}  # 2 nodes > node_max 1
        self.assertEqual(planstage.coerce_dag(self._valid_output(), _PACKET, caps),
                         planstage.single_node_dag(_PACKET, caps))

    def test_invalid_dag_degrades(self) -> None:  # cyclic -> degrade, never ships
        cyclic = {"nodes": {"a": _node(["src/a.py"], ["c1"], deps=["b"]),
                            "b": _node(["src/b.py"], ["c2"], deps=["a"])}}
        self.assertEqual(planstage.coerce_dag(cyclic, _PACKET, _CAPS),
                         planstage.single_node_dag(_PACKET, _CAPS))

    def test_dropped_criterion_degrades(self) -> None:
        partial = {"nodes": {"a": _node(["src/a.py"], ["c1"])}}  # c2 dropped
        self.assertEqual(planstage.coerce_dag(partial, _PACKET, _CAPS),
                         planstage.single_node_dag(_PACKET, _CAPS))

    def test_malformed_node_value_degrades(self) -> None:  # non-dict node value
        malformed = {"nodes": {"a": "not-a-dict",
                               "b": _node(["src/b.py"], ["c2"])}}
        self.assertEqual(planstage.coerce_dag(malformed, _PACKET, _CAPS),
                         planstage.single_node_dag(_PACKET, _CAPS))

    def test_nodes_not_a_dict_degrades(self) -> None:
        self.assertEqual(planstage.coerce_dag({"nodes": "x"}, _PACKET, _CAPS),
                         planstage.single_node_dag(_PACKET, _CAPS))

    def test_nodes_absent_degrades(self) -> None:
        self.assertEqual(planstage.coerce_dag({}, _PACKET, _CAPS),
                         planstage.single_node_dag(_PACKET, _CAPS))

    def test_malformed_node_fields_degrade(self) -> None:
        # null/non-iterable deps, scope_paths, or success_criteria_subset inside
        # an otherwise well-shaped node must degrade, never crash the caller.
        cases = [
            {"nodes": {"a": {"deps": None, "scope_paths": ["x"],
                             "success_criteria_subset": ["c1", "c2"]}}},
            {"nodes": {"a": {"deps": [], "scope_paths": None,
                             "success_criteria_subset": ["c1"]},
                       "b": {"deps": [], "scope_paths": ["src/b.py"],
                             "success_criteria_subset": ["c2"]}}},
            {"nodes": {"a": {"deps": [], "scope_paths": ["x"],
                             "success_criteria_subset": 5}}},
        ]
        for bad in cases:
            self.assertEqual(planstage.coerce_dag(bad, _PACKET, _CAPS),
                             planstage.single_node_dag(_PACKET, _CAPS))

    def test_single_node_malformed_scope_paths_degrades(self) -> None:
        # Regression: a lone node's scope_paths bypasses pairwise disjoint, so the
        # shape gate (not disjoint) must catch a null/non-string scope_paths.
        for bad_scope in (None, 42, [None], [5]):
            dag = {"nodes": {"a": {"deps": [], "scope_paths": bad_scope,
                                   "success_criteria_subset": ["c1", "c2"]}}}
            self.assertEqual(planstage.coerce_dag(dag, _PACKET, _CAPS),
                             planstage.single_node_dag(_PACKET, _CAPS))


class WeaveSkillBudgetedTests(unittest.TestCase):
    """#69 (a): the BUDGETED step must name the meta keys the scheduler reads."""

    _SKILLS = ("skills/atlas-weave/SKILL.md", "runtimes/codex/skill/atlas-weave/SKILL.md",
               "runtimes/opencode/skill/atlas-weave/SKILL.md")

    def _budgeted(self, rel: str) -> str:
        text = (_ROOT / rel).read_text(encoding="utf-8")
        return text[text.index("### BUDGETED"):text.index("### SCHEDULE")]

    def test_budgeted_names_the_real_meta_keys(self) -> None:
        for rel in self._SKILLS:
            with self.subTest(skill=rel):
                section = self._budgeted(rel)
                for key in ("`gas_remaining`", "`depth_max`", "`node_max`", "`next_seq`"):
                    self.assertIn(key, section)
                self.assertIn("`coerce_dag` seeded it from `caps`", section)

    def test_budgeted_never_records_a_bare_gas_key(self) -> None:
        for rel in self._SKILLS:
            with self.subTest(skill=rel):
                section = self._budgeted(rel)
                self.assertNotIn("`gas`", section)
                self.assertNotIn("Record `caps`", section)


class PlannerOutputSchemaTests(unittest.TestCase):
    def test_valid_planner_output(self) -> None:
        obj = {"nodes": {"a": _node(["src/a.py"], ["c1"])}, "risk_features": {}}
        self.assertEqual(validate.validate(obj, "planner-output"), [])

    def test_missing_nodes_reported(self) -> None:
        self.assertIn("missing field: nodes", validate.validate({"risk_features": {}},
                                                                 "planner-output"))

    def test_wrong_type_reported(self) -> None:
        self.assertIn("field nodes must be dict",
                      validate.validate({"nodes": []}, "planner-output"))


class PlannerRoleFileTests(unittest.TestCase):
    def test_planner_role_file_exists_with_frontmatter(self) -> None:
        text = _PLANNER_MD.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---"), "must open with YAML frontmatter")
        self.assertIn("name:", text)
        self.assertIn("description:", text)

    def test_planner_specifies_output_contract_and_safe2(self) -> None:
        text = _PLANNER_MD.read_text(encoding="utf-8")
        # The planner must map to the read-only `plan` builtin, name its JSON
        # output keys, and restate the untrusted-content (SAFE-2) rule.
        self.assertIn("subagent_type", text)  # the plan-builtin mapping must be documented
        self.assertIn("nodes", text)
        self.assertIn("success_criteria_subset", text)
        self.assertIn("scope_paths", text)
        self.assertIn("SAFE-2", text)


class PlanstageStaysPureTests(unittest.TestCase):
    """#69 b Q4: the pure planning core takes its run-id predicate from the pure
    definition (``resume.valid_id``), never from the ledger I/O layer."""

    def test_planstage_imports_no_ledger_module_itself(self) -> None:
        # `verdict` (FROZEN) reaches ctxstore on its own; what is pinned here is that
        # planstage adds no dependency of its own on the ledger I/O layer.
        import ast
        tree = ast.parse((_ROOT / "scripts" / "planstage.py").read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imported |= {node.module or ""} | {f"{node.module}.{a.name}" for a in node.names}
            elif isinstance(node, ast.Import):
                imported |= {a.name for a in node.names}
        self.assertIn("scripts.resume.valid_id", imported)
        self.assertEqual({m for m in imported if "ctxstore" in m or "run_ledger" in m}, set())

    def test_node_keys_are_judged_by_the_shared_run_id_rule(self) -> None:
        from scripts import ctxstore
        for key in ("n1", "a.b-c_d", "$(id)", "../x", "..", "-x", ""):
            with self.subTest(key=key):
                dag = planstage.coerce_dag({"nodes": {key: {"kind": "LEAF"}}}, _PACKET, _CAPS)
                if not ctxstore.valid_run_id(key):
                    self.assertEqual(list(dag["nodes"]), ["root"])
