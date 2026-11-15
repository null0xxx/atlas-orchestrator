"""Unit tests for scripts.scheduler — the pure flat-W=3 work-stealing decision core.

Pure over plain dag dicts + scalar inputs; the real dispatch / git-apply / suite-runner
/ free-mem sample / lease clock are the ROOT's deferred I/O. Covers the §6 memory rows,
the §7 halting-drive, crash liveness, and the aggregate that never fabricates a pass.
"""
from __future__ import annotations

import unittest

from scripts import planstage, runlimits, scheduler


def _job(job_id, kind, state="RUNNING"):
    return {"job_id": job_id, "node_id": job_id, "kind": kind, "deps": [],
            "attempts": 0, "state": state}


def _dag(jobs, gas=100):
    return {"meta": {"gas_remaining": gas}, "nodes": {}, "jobs": jobs}


class ClassMapTests(unittest.TestCase):
    def test_kind_to_class(self) -> None:
        for kind in ("SCOUT", "CRITIC", "DECOMPOSE"):
            self.assertEqual(scheduler.job_class({"kind": kind}), "read_only")
        for kind in ("DRAFT", "CODE", "LEAF"):
            self.assertEqual(scheduler.job_class({"kind": kind}), "coder")
        for kind in ("BUILD", "INTEGRATE", "INTEGRATION"):
            self.assertEqual(scheduler.job_class({"kind": kind}), "build")

    def test_unknown_kind_is_build_worst_case(self) -> None:
        self.assertEqual(scheduler.job_class({"kind": "???"}), "build")
        self.assertEqual(scheduler.job_class({}), "build")

    def test_class_costs(self) -> None:
        self.assertEqual(scheduler.class_rss_mb("read_only"), 700)
        self.assertEqual(scheduler.class_rss_mb("coder"), 1300)
        self.assertEqual(scheduler.class_rss_mb("build"), 2048)

    def test_constants(self) -> None:
        self.assertEqual(
            (scheduler.ROOT_RSS_MB, scheduler.CEILING_MB, scheduler.FREE_FLOOR_MB, scheduler.W_MAX),
            (1024, 4608, 3072, 3),
        )


class AdmissionTests(unittest.TestCase):
    _HIGH_FREE = 100000  # free_mb high enough that only the ceiling/structural rules bite

    def _empty(self):
        return scheduler.in_flight_acc(_dag([]))

    def test_three_readonly_ok_fourth_rejected_by_w_max(self) -> None:
        acc = self._empty()
        for i in range(3):
            j = _job(f"c{i}", "CRITIC")
            self.assertTrue(scheduler.can_admit(acc, j, self._HIGH_FREE))
            acc = scheduler.admit(acc, j)  # 1024 + 3*700 = 3124 <= 4608
        self.assertFalse(scheduler.can_admit(acc, _job("c3", "CRITIC"), self._HIGH_FREE))

    def test_coder_wave_two_ok_three_rejected_by_ceiling(self) -> None:
        acc = self._empty()
        for i in range(2):
            j = _job(f"d{i}", "DRAFT")
            self.assertTrue(scheduler.can_admit(acc, j, self._HIGH_FREE))
            acc = scheduler.admit(acc, j)  # 1024 + 2*1300 = 3624 <= 4608
        # 3rd coder -> 1024 + 3*1300 = 4924 > 4608
        self.assertFalse(scheduler.can_admit(acc, _job("d2", "DRAFT"), self._HIGH_FREE))

    def test_one_build_plus_two_readonly_ok(self) -> None:
        acc = self._empty()
        b = _job("b", "BUILD")
        self.assertTrue(scheduler.can_admit(acc, b, self._HIGH_FREE))
        acc = scheduler.admit(acc, b)  # 1024 + 2048 = 3072
        for i in range(2):
            j = _job(f"c{i}", "CRITIC")
            self.assertTrue(scheduler.can_admit(acc, j, self._HIGH_FREE))  # +700, +700 -> 4472
            acc = scheduler.admit(acc, j)
        self.assertFalse(scheduler.can_admit(acc, _job("c2", "CRITIC"), self._HIGH_FREE))  # W_MAX

    def test_two_builds_rejected(self) -> None:
        acc = scheduler.admit(self._empty(), _job("b0", "BUILD"))
        self.assertFalse(scheduler.can_admit(acc, _job("b1", "BUILD"), self._HIGH_FREE))

    def test_build_and_coder_forbidden_both_directions(self) -> None:
        # new coder vs running build
        acc = scheduler.admit(self._empty(), _job("b", "BUILD"))
        self.assertFalse(scheduler.can_admit(acc, _job("d", "DRAFT"), self._HIGH_FREE))
        # new build vs running coder
        acc = scheduler.admit(self._empty(), _job("d", "DRAFT"))
        self.assertFalse(scheduler.can_admit(acc, _job("b", "BUILD"), self._HIGH_FREE))

    def test_free_floor_rejects_when_free_low(self) -> None:
        acc = self._empty()
        # free_mb 3400: admitting a 700 read-only leaves 2700 < 3072 -> rejected
        self.assertFalse(scheduler.can_admit(acc, _job("c", "CRITIC"), 3400))
        self.assertTrue(scheduler.can_admit(acc, _job("c", "CRITIC"), 3800))  # 3800-700=3100>=3072

    def test_in_flight_acc_seeds_from_running(self) -> None:
        dag = _dag([_job("b", "BUILD", "RUNNING"), _job("p", "CRITIC", "PENDING")])
        acc = scheduler.in_flight_acc(dag)
        self.assertEqual(acc["count"], 1)       # only RUNNING counted
        self.assertEqual(acc["rss_mb"], 2048)
        self.assertTrue(acc["has_build"])
        self.assertEqual(acc["new_rss_mb"], 0)  # in-flight RSS already in the live free sample

    def test_admit_is_pure(self) -> None:
        acc = self._empty()
        scheduler.admit(acc, _job("c", "CRITIC"))
        self.assertEqual(acc["count"], 0)  # input accumulator unchanged


def _pending_dag(kinds, gas=100):
    jobs = [{"job_id": f"j{i}", "node_id": f"n{i}", "kind": k, "deps": [],
             "attempts": 0, "state": "PENDING"} for i, k in enumerate(kinds)]
    return {"meta": {"gas_remaining": gas}, "nodes": {f"n{i}": {"kind": k} for i, k in enumerate(kinds)},
            "jobs": jobs}


class WaveTests(unittest.TestCase):
    _HIGH = 100000

    def test_wave_width_scalar(self) -> None:
        self.assertEqual(scheduler.wave_width(self._HIGH), 3)      # W_MAX cap
        self.assertEqual(scheduler.wave_width(3072 + 700), 1)      # only 1 fits the free floor
        self.assertEqual(scheduler.wave_width(3072), 0)            # nothing fits

    def test_plan_wave_caps_at_three(self) -> None:
        dag = _pending_dag(["CRITIC"] * 5)
        self.assertEqual(len(scheduler.plan_wave(dag, self._HIGH)), 3)

    def test_plan_wave_gas_cap(self) -> None:  # never dispatch more than remaining gas
        dag = _pending_dag(["CRITIC"] * 3, gas=1)
        self.assertEqual(len(scheduler.plan_wave(dag, self._HIGH)), 1)

    def test_progress_floor_admits_one_when_idle(self) -> None:
        # free below the floor, idle pool, ready work, gas>0 -> admit exactly the smallest job
        dag = _pending_dag(["BUILD", "CRITIC"])
        wave = scheduler.plan_wave(dag, 100)  # free too low for can_admit
        self.assertEqual(len(wave), 1)
        self.assertEqual(scheduler.job_class(wave[0]), "read_only")  # smallest class chosen

    def test_no_progress_floor_when_gas_exhausted(self) -> None:
        dag = _pending_dag(["CRITIC"], gas=0)
        self.assertEqual(scheduler.plan_wave(dag, 100), [])

    def test_unadmitted_job_stays_pending_no_drop(self) -> None:
        dag = _pending_dag(["CRITIC"] * 5)
        wave = scheduler.plan_wave(dag, self._HIGH)
        wave_ids = {j["job_id"] for j in wave}
        # the 2 not in the wave are still PENDING in the dag (untouched)
        still_pending = {j["job_id"] for j in dag["jobs"] if j["state"] == "PENDING"}
        self.assertEqual(still_pending - wave_ids, {"j3", "j4"})


def _mixed_dag(running, pending, gas=100):
    """A dag with ``running`` kinds RUNNING and ``pending`` kinds PENDING (no deps)."""
    jobs = [{"job_id": f"r{i}", "node_id": f"r{i}", "kind": k, "deps": [],
             "attempts": 0, "state": "RUNNING"} for i, k in enumerate(running)]
    jobs += [{"job_id": f"p{i}", "node_id": f"p{i}", "kind": k, "deps": [],
              "attempts": 0, "state": "PENDING"} for i, k in enumerate(pending)]
    return {"meta": {"gas_remaining": gas},
            "nodes": {j["node_id"]: {"kind": j["kind"]} for j in jobs}, "jobs": jobs}


class RaisedMemoryCapTests(unittest.TestCase):
    """#67 (c): a packet that raises ``mem_limit_mb`` raises it for EVERY node's lens 5.

    Two LEAF nodes can verify side by side, so the memory above the default cap is
    reserved once per node that may verify at the same time — never once per wave.
    """

    _CEIL = runlimits.BOUNDS["mem_limit_mb"][1]                    # 8192
    _EXTRA = _CEIL - runlimits.DEFAULT_MEM_LIMIT_MB                # 6144

    def test_the_budgeted_build_is_the_default_cap(self) -> None:
        # the excess is measured from the cap the §6 model already budgets a build at
        self.assertEqual(scheduler.RSS_MB["build"], runlimits.DEFAULT_MEM_LIMIT_MB)

    def test_no_cap_or_a_cap_at_or_below_the_default_reserves_nothing(self) -> None:
        self.assertEqual(scheduler.verify_excess_mb(None), 0)
        self.assertEqual(scheduler.verify_excess_mb(runlimits.DEFAULT_MEM_LIMIT_MB), 0)
        self.assertEqual(scheduler.verify_excess_mb(runlimits.BOUNDS["mem_limit_mb"][0]), 0)

    def test_a_raised_cap_reserves_the_part_above_the_default(self) -> None:
        self.assertEqual(scheduler.verify_excess_mb(self._CEIL), self._EXTRA)
        self.assertEqual(scheduler.verify_excess_mb(runlimits.DEFAULT_MEM_LIMIT_MB + 1), 1)

    def test_a_cap_outside_the_packet_bounds_is_refused(self) -> None:
        for bad in (0, -1, 255, self._CEIL + 1, True, "4096", 4096.0):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    scheduler.verify_excess_mb(bad)
                with self.assertRaises(ValueError):
                    scheduler.plan_wave(_pending_dag(["LEAF"]), 100000, mem_limit_mb=bad)

    def test_the_default_cap_plans_exactly_the_wave_it_always_planned(self) -> None:
        dags = [_pending_dag(["LEAF"] * 3), _pending_dag(["CRITIC"] * 5),
                _pending_dag(["BUILD", "CRITIC", "CRITIC"]),
                _mixed_dag(["LEAF"], ["LEAF", "CRITIC"]), _mixed_dag(["BUILD"], ["CRITIC"] * 3)]
        for dag in dags:
            for free in (100, 3072, 3800, 4400, 5700, 12000, 100000):
                with self.subTest(free=free, kinds=[j["kind"] for j in dag["jobs"]]):
                    before = scheduler.plan_wave(dag, free)
                    self.assertEqual(scheduler.plan_wave(dag, free, mem_limit_mb=None), before)
                    self.assertEqual(scheduler.plan_wave(
                        dag, free, mem_limit_mb=runlimits.DEFAULT_MEM_LIMIT_MB), before)
                    self.assertEqual(scheduler.plan_wave(
                        dag, free, mem_limit_mb=runlimits.BOUNDS["mem_limit_mb"][0]), before)

    def test_two_leaf_nodes_are_not_admitted_where_only_one_raised_cap_fits(self) -> None:
        # The reported defect. 12000 MB available, cap 8192: subtracting the extra once
        # (12000 - 6144 = 5856) admitted two LEAF nodes, whose two verify runs may then
        # use 2 x 8192 = 16384 MB. Reserved per node, only one fits above the free floor.
        dag = _pending_dag(["LEAF"] * 3)
        self.assertEqual(len(scheduler.plan_wave(dag, 12000 - self._EXTRA)), 2)   # the old rule
        wave = scheduler.plan_wave(dag, 12000, mem_limit_mb=self._CEIL)
        self.assertEqual([j["job_id"] for j in wave], ["j0"])

    def test_two_leaf_nodes_are_admitted_where_both_raised_caps_fit(self) -> None:
        dag = _pending_dag(["LEAF"] * 3)
        need = 2 * (scheduler.RSS_MB["coder"] + self._EXTRA) + scheduler.FREE_FLOOR_MB
        self.assertEqual(len(scheduler.plan_wave(dag, need, mem_limit_mb=self._CEIL)), 2)
        self.assertEqual(len(scheduler.plan_wave(dag, need - 1, mem_limit_mb=self._CEIL)), 1)

    def test_an_admitted_wave_always_leaves_the_floor_under_every_raised_cap(self) -> None:
        # for every wave that is not the idle progress floor, the free sample covers the
        # new jobs' resident cost plus the extra of every node that may verify, in flight
        # or new, and still leaves FREE_FLOOR_MB
        for running in ([], ["LEAF"], ["CRITIC"], ["LEAF", "CRITIC"]):
            for pending in (["LEAF"] * 3, ["CRITIC"] * 3, ["LEAF", "CRITIC", "LEAF"], ["BUILD"]):
                dag = _mixed_dag(running, pending)
                for cap in (2049, 3072, 4096, self._CEIL):
                    extra = cap - runlimits.DEFAULT_MEM_LIMIT_MB
                    for free in range(3000, 26000, 500):
                        wave = scheduler.plan_wave(dag, free, mem_limit_mb=cap)
                        floor_case = not running and len(wave) == 1
                        if not wave or floor_case:
                            continue
                        verifying = [k for k in running + [j["kind"] for j in wave]
                                     if scheduler.KIND_CLASS[k] != "read_only"]
                        new_rss = sum(scheduler.class_rss_mb(scheduler.job_class(j)) for j in wave)
                        with self.subTest(running=running, pending=pending, cap=cap, free=free):
                            self.assertGreaterEqual(
                                free - new_rss - extra * len(verifying), scheduler.FREE_FLOOR_MB)

    def test_a_node_in_flight_keeps_its_extra_reserved(self) -> None:
        # The free sample is taken before an in-flight node reaches its own lens 5, so
        # that node's extra is still to come: a second LEAF must wait for it.
        dag = _mixed_dag(["LEAF"], ["LEAF"])
        self.assertEqual(len(scheduler.plan_wave(dag, 12000)), 1)                 # default cap
        self.assertEqual(scheduler.plan_wave(dag, 12000, mem_limit_mb=self._CEIL), [])
        enough = 2 * self._EXTRA + scheduler.RSS_MB["coder"] + scheduler.FREE_FLOOR_MB
        self.assertEqual(len(scheduler.plan_wave(dag, enough, mem_limit_mb=self._CEIL)), 1)

    def test_a_read_only_job_does_not_eat_the_extra_of_a_node_in_flight(self) -> None:
        dag = _mixed_dag(["LEAF"], ["CRITIC"])
        fits = self._EXTRA + scheduler.RSS_MB["read_only"] + scheduler.FREE_FLOOR_MB
        self.assertEqual(len(scheduler.plan_wave(dag, fits, mem_limit_mb=self._CEIL)), 1)
        self.assertEqual(scheduler.plan_wave(dag, fits - 1, mem_limit_mb=self._CEIL), [])

    def test_read_only_jobs_alone_reserve_no_extra(self) -> None:
        # a scout or a critic never runs verify_cmd
        dag = _pending_dag(["CRITIC"] * 3)
        free = 3 * scheduler.RSS_MB["read_only"] + scheduler.FREE_FLOOR_MB
        self.assertEqual(len(scheduler.plan_wave(dag, free, mem_limit_mb=self._CEIL)), 3)

    def test_the_progress_floor_survives_a_raised_cap(self) -> None:
        # an idle pool always moves: one job is admitted however little memory is free
        dag = _pending_dag(["LEAF", "LEAF"])
        self.assertEqual(len(scheduler.plan_wave(dag, 100, mem_limit_mb=self._CEIL)), 1)

    def test_in_flight_acc_counts_the_jobs_that_may_verify(self) -> None:
        acc = scheduler.in_flight_acc(_mixed_dag(["LEAF", "CRITIC", "BUILD"], ["LEAF"]))
        self.assertEqual(acc["verifying"], 2)          # LEAF + BUILD; CRITIC and PENDING not
        acc = scheduler.admit(acc, _job("x", "DRAFT"))
        self.assertEqual(acc["verifying"], 3)
        acc = scheduler.admit(acc, _job("y", "SCOUT"))
        self.assertEqual(acc["verifying"], 3)

    def test_can_admit_without_an_extra_is_the_old_conjunction(self) -> None:
        acc = scheduler.in_flight_acc(_dag([]))
        self.assertTrue(scheduler.can_admit(acc, _job("c", "CRITIC"), 3800))
        self.assertTrue(scheduler.can_admit(acc, _job("c", "CRITIC"), 3800, 0))
        self.assertTrue(scheduler.can_admit(acc, _job("c", "CRITIC"), 3800, self._EXTRA))
        self.assertTrue(scheduler.can_admit(acc, _job("d", "DRAFT"), 4400))
        self.assertFalse(scheduler.can_admit(acc, _job("d", "DRAFT"), 4400, 100))


class DispatchTests(unittest.TestCase):
    def test_charges_exactly_len_pending_wave(self) -> None:
        dag = _pending_dag(["CRITIC", "CRITIC"], gas=5)
        wave = dag["jobs"]
        out = scheduler.dispatch_wave(dag, wave)
        self.assertEqual(out["meta"]["gas_remaining"], 3)  # 5 - 2
        self.assertTrue(all(j["state"] == "RUNNING" for j in out["jobs"]))
        self.assertTrue(all(j.get("lease") for j in out["jobs"]))

    def test_non_pending_job_is_noop_no_double_charge(self) -> None:
        dag = _pending_dag(["CRITIC"], gas=5)
        dag["jobs"][0]["state"] = "RUNNING"  # already running
        out = scheduler.dispatch_wave(dag, dag["jobs"])
        self.assertEqual(out["meta"]["gas_remaining"], 5)  # no charge

    def test_input_dag_not_mutated(self) -> None:
        dag = _pending_dag(["CRITIC"], gas=5)
        scheduler.dispatch_wave(dag, dag["jobs"])
        self.assertEqual(dag["meta"]["gas_remaining"], 5)
        self.assertEqual(dag["jobs"][0]["state"], "PENDING")

    def test_stamp_lease_deterministic(self) -> None:
        self.assertEqual(scheduler.stamp_lease("j0", 0), "j0#0")
        self.assertEqual(scheduler.stamp_lease("j0", 1), "j0#1")


def _running(job_id, kind="LEAF", attempts=0, node_id=None, deps=None):
    j = {"job_id": job_id, "node_id": node_id or job_id, "kind": kind, "deps": deps or [],
         "attempts": attempts, "state": "RUNNING", "lease": scheduler.stamp_lease(job_id, attempts)}
    return j


def _rdag(jobs, nodes=None, gas=100, **meta):
    m = {"gas_remaining": gas, "depth_max": 4, "node_max": 12, "next_seq": 0}
    m.update(meta)
    return {"meta": m, "nodes": nodes or {j["node_id"]: {"kind": j["kind"]} for j in jobs}, "jobs": jobs}


class ApplyReceiptTests(unittest.TestCase):
    def _receipt(self, job, status, **extra):
        r = {"job_id": job["job_id"], "status": status, "lease": job.get("lease")}
        r.update(extra)
        return r

    def test_ok_marks_done(self) -> None:
        j = _running("j0"); dag = _rdag([j])
        out = scheduler.apply_receipt(dag, self._receipt(j, "ok"))
        self.assertEqual(scheduler._find_job(out, "j0")["state"], "DONE")

    def test_timeout_requeues_then_fails_at_cap(self) -> None:
        j = _running("j0"); dag = _rdag([j])
        out = scheduler.apply_receipt(dag, self._receipt(j, "timeout"))
        rj = scheduler._find_job(out, "j0")
        self.assertEqual((rj["state"], rj["attempts"]), ("PENDING", 1))
        rj["lease"] = scheduler.stamp_lease("j0", 1); rj["state"] = "RUNNING"
        out2 = scheduler.apply_receipt(out, self._receipt(rj, "timeout"))
        rj2 = scheduler._find_job(out2, "j0")
        self.assertEqual((rj2["state"], rj2["attempts"]), ("FAILED", 2))  # capped -> terminal

    def test_error_status_fails(self) -> None:
        j = _running("j0"); dag = _rdag([j])
        out = scheduler.apply_receipt(dag, self._receipt(j, "error"))
        self.assertEqual(scheduler._find_job(out, "j0")["state"], "FAILED")

    def test_stale_lease_is_ignored(self) -> None:
        j = _running("j0"); dag = _rdag([j])
        r = self._receipt(j, "ok"); r["lease"] = "j0#9"  # stale
        out = scheduler.apply_receipt(dag, r)
        self.assertEqual(scheduler._find_job(out, "j0")["state"], "RUNNING")  # unchanged

    def test_decompose_ok_expands_and_seeds(self) -> None:
        j = _running("root", kind="DECOMPOSE")
        dag = _rdag([j], nodes={"root": {"kind": "DECOMPOSE", "depth": 0, "deps": [],
                                         "scope_paths": [], "success_criteria_subset": []}})
        child = {"kind": "LEAF", "deps": [], "scope_paths": ["a.py"], "success_criteria_subset": ["c1"]}
        out = scheduler.apply_receipt(dag, self._receipt(j, "ok", children=[child]))
        self.assertEqual(scheduler._find_job(out, "root")["state"], "DONE")
        self.assertEqual(len(out["nodes"]), 2)                       # child grafted
        self.assertTrue(any(job["node_id"] == "root.1" for job in out["jobs"]))  # child seeded

    def test_decompose_over_cap_fails_not_done(self) -> None:  # RED-TEAM: candidate-1 fatal
        j = _running("root", kind="DECOMPOSE")
        dag = _rdag([j], nodes={"root": {"kind": "DECOMPOSE", "depth": 1, "deps": [],
                                         "scope_paths": [], "success_criteria_subset": []}},
                    depth_max=1)  # child depth 2 > depth_max 1 -> CapExceeded
        out = scheduler.apply_receipt(dag, self._receipt(j, "ok", children=[{"kind": "LEAF"}]))
        self.assertEqual(scheduler._find_job(out, "root")["state"], "FAILED")  # never DONE

    def test_decompose_ok_with_no_children_fails(self) -> None:  # never fabricate a resolved node
        j = _running("root", kind="DECOMPOSE")
        dag = _rdag([j], nodes={"root": {"kind": "DECOMPOSE", "depth": 0, "deps": [],
                                         "scope_paths": [], "success_criteria_subset": ["c1"]}})
        out = scheduler.apply_receipt(dag, self._receipt(j, "ok"))  # ok but no children
        self.assertEqual(scheduler._find_job(out, "root")["state"], "FAILED")

    def test_input_not_mutated(self) -> None:
        j = _running("j0"); dag = _rdag([j])
        scheduler.apply_receipt(dag, self._receipt(j, "ok"))
        self.assertEqual(dag["jobs"][0]["state"], "RUNNING")


class SeedJobsTests(unittest.TestCase):
    def test_seeds_one_job_per_unjobbed_node_idempotent(self) -> None:
        dag = {"meta": {"gas_remaining": 10}, "nodes": {"a": {"kind": "LEAF", "deps": []},
                                                        "b": {"kind": "LEAF", "deps": ["a"]}},
               "jobs": []}
        out = scheduler.seed_jobs(dag)
        self.assertEqual({j["node_id"] for j in out["jobs"]}, {"a", "b"})
        self.assertEqual(scheduler._find_job(out, "b#0")["deps"], ["a#0"])
        again = scheduler.seed_jobs(out)  # idempotent
        self.assertEqual(len(again["jobs"]), 2)

    def test_coerced_planner_dag_schedules_its_first_wave(self) -> None:
        # #69 (a), end to end: a valid 2-node planner DAG through coerce_dag and
        # seed_jobs must have a first wave, not read as gas-exhausted.
        packet = {"success_criteria": ["c1", "c2"], "scope_paths": ["a.py", "b.py"],
                  "verify_cmd": "true"}
        planner = {"nodes": {
            "a": {"kind": "LEAF", "depth": 0, "deps": [], "scope_paths": ["a.py"],
                  "success_criteria_subset": ["c1"]},
            "b": {"kind": "LEAF", "depth": 0, "deps": ["a"], "scope_paths": ["b.py"],
                  "success_criteria_subset": ["c2"]}}}
        dag = planstage.coerce_dag(planner, packet, {"depth_max": 4, "node_max": 12, "gas": 30})
        self.assertIsNot(dag, planner)
        dag = scheduler.seed_jobs(dag)
        self.assertFalse(scheduler.is_terminated(dag))
        self.assertEqual([j["job_id"] for j in scheduler.plan_wave(dag, 16000)], ["a#0"])

    def test_single_node_dag_seeds_and_schedules_root(self) -> None:
        dag = planstage.single_node_dag({"success_criteria": ["c"], "scope_paths": ["a.py"],
                                         "verify_cmd": "true"}, {"gas": 3})
        out = scheduler.seed_jobs(dag)
        self.assertEqual(out["meta"], dag["meta"])
        self.assertEqual(out["jobs"], [{"job_id": "root#0", "node_id": "root", "kind": "LEAF",
                                        "deps": [], "attempts": 0, "state": "PENDING"}])
        self.assertEqual([j["job_id"] for j in scheduler.plan_wave(out, 16000)], ["root#0"])

    def test_a_zero_gas_remaining_is_valid_input(self) -> None:
        # Exhausted fuel is a legitimate state (the loop then drains); only a
        # MISSING or non-integer gas_remaining is malformed.
        out = scheduler.seed_jobs({"meta": {"gas_remaining": 0},
                                   "nodes": {"a": {"kind": "LEAF", "deps": []}}, "jobs": []})
        self.assertEqual(len(out["jobs"]), 1)
        self.assertTrue(scheduler.is_terminated(out))

    def test_missing_or_non_integer_gas_remaining_fails_loudly(self) -> None:
        nodes = {"a": {"kind": "LEAF", "deps": []}}
        cases = {
            "no meta": {"nodes": nodes, "jobs": []},
            "meta not a dict": {"meta": None, "nodes": nodes, "jobs": []},
            "empty meta": {"meta": {}, "nodes": nodes, "jobs": []},
            "legacy gas key": {"meta": {"gas": 30}, "nodes": nodes, "jobs": []},
            "string": {"meta": {"gas_remaining": "30"}, "nodes": nodes, "jobs": []},
            "float": {"meta": {"gas_remaining": 30.0}, "nodes": nodes, "jobs": []},
            "None": {"meta": {"gas_remaining": None}, "nodes": nodes, "jobs": []},
            "bool": {"meta": {"gas_remaining": True}, "nodes": nodes, "jobs": []},
        }
        for name, dag in cases.items():
            with self.subTest(case=name):
                with self.assertRaisesRegex(ValueError, r"meta\.gas_remaining"):
                    scheduler.seed_jobs(dag)

    def test_the_error_names_the_offending_value(self) -> None:
        with self.assertRaises(ValueError) as cm:
            scheduler.seed_jobs({"meta": {"gas_remaining": "30"}, "nodes": {}, "jobs": []})
        self.assertEqual(str(cm.exception),
                         "seed_jobs: meta.gas_remaining must be an integer, got '30'; seed the "
                         "DAG's meta from the caps (planstage.coerce_dag does)")


class ReapTests(unittest.TestCase):
    def test_reap_requeues_running_then_caps(self) -> None:
        j = _running("j0", attempts=0); dag = _rdag([j])
        out = scheduler.reap_expired(dag, ["j0"])
        rj = scheduler._find_job(out, "j0")
        self.assertEqual((rj["state"], rj["attempts"]), ("PENDING", 1))
        self.assertNotIn("lease", rj)
        rj["state"] = "RUNNING"
        out2 = scheduler.reap_expired(out, ["j0"])
        self.assertEqual(scheduler._find_job(out2, "j0")["state"], "FAILED")  # capped

    def test_non_running_id_is_noop(self) -> None:
        j = {"job_id": "j0", "node_id": "n0", "kind": "LEAF", "deps": [], "attempts": 0, "state": "PENDING"}
        dag = _rdag([j])
        out = scheduler.reap_expired(dag, ["j0"])
        self.assertEqual(scheduler._find_job(out, "j0")["state"], "PENDING")  # unchanged

    def test_after_reap_fixpoint_can_fire(self) -> None:
        # a lone crashed RUNNING job with attempts at cap-1 -> reap -> FAILED -> fixpoint
        j = _running("j0", attempts=1); dag = _rdag([j])
        out = scheduler.reap_expired(dag, ["j0"])
        self.assertEqual(scheduler._find_job(out, "j0")["state"], "FAILED")
        self.assertTrue(scheduler.is_terminated(out))


class MeasureTests(unittest.TestCase):
    def test_remaining_attempts(self) -> None:
        self.assertEqual(scheduler.remaining_attempts({"attempts": 0}), 2)
        self.assertEqual(scheduler.remaining_attempts({"attempts": 2}), 0)

    def test_measure_components(self) -> None:
        jobs = [{"job_id": "a", "node_id": "a", "kind": "LEAF", "attempts": 0, "state": "PENDING"},
                {"job_id": "b", "node_id": "b", "kind": "LEAF", "attempts": 1, "state": "RUNNING"},
                {"job_id": "c", "node_id": "c", "kind": "LEAF", "attempts": 0, "state": "DONE"}]
        dag = _rdag(jobs, gas=7)
        self.assertEqual(scheduler.measure(dag), (7, 2 + 1, 2))  # gas, Σremaining over non-terminal, count

    def test_dispatch_strictly_decreases_measure(self) -> None:
        dag = _pending_dag(["CRITIC"], gas=5)
        before = scheduler.measure(dag)
        after = scheduler.measure(scheduler.dispatch_wave(dag, dag["jobs"]))
        self.assertLess(after, before)  # lexicographic: gas dropped

    def test_is_terminated_delegates_to_fixpoint(self) -> None:
        done = _rdag([{"job_id": "a", "node_id": "a", "kind": "LEAF", "state": "DONE"}])
        self.assertTrue(scheduler.is_terminated(done))
        pend = _pending_dag(["CRITIC"])
        self.assertFalse(scheduler.is_terminated(pend))


class AggregateTests(unittest.TestCase):
    def _clean_critic(self):
        return {"dimensions": {}, "defects": [], "verdict": "OK"}

    def test_unresolved_nodes(self) -> None:
        jobs = [{"job_id": "a#0", "node_id": "a", "state": "DONE"},
                {"job_id": "b#0", "node_id": "b", "state": "FAILED"}]
        dag = {"meta": {}, "nodes": {"a": {}, "b": {}, "c": {}}, "jobs": jobs}  # c has no job
        self.assertEqual(scheduler.unresolved_nodes(dag), ["b", "c"])

    def test_failed_node_forces_fail_verdict(self) -> None:
        jobs = [{"job_id": "a#0", "node_id": "a", "state": "DONE"},
                {"job_id": "b#0", "node_id": "b", "state": "FAILED"}]
        dag = {"meta": {"gas_remaining": 5}, "nodes": {"a": {}, "b": {}}, "jobs": jobs}
        merged = scheduler.final_aggregate(dag, {"a": self._clean_critic()}, None)
        self.assertEqual(merged["verdict"], "FAIL")
        self.assertEqual(merged["dimensions"]["CORRECTNESS"], "no")
        self.assertTrue(any(d["id"] == "unresolved:b" for d in merged["defects"]))

    def test_done_leaf_without_verdict_is_unverified(self) -> None:  # never fabricate a pass
        dag = {"meta": {"gas_remaining": 5}, "nodes": {"a": {"kind": "LEAF"}},
               "jobs": [{"job_id": "a#0", "node_id": "a", "state": "DONE"}]}
        merged = scheduler.final_aggregate(dag, None, None)  # no verdict supplied, no KeyError
        self.assertEqual(merged["verdict"], "FAIL")  # a DONE leaf with no verdict was never verified

    def test_done_decompose_without_verdict_is_ok(self) -> None:  # children carry the criteria
        dag = {"meta": {"gas_remaining": 5}, "nodes": {"d": {"kind": "DECOMPOSE"}},
               "jobs": [{"job_id": "d#0", "node_id": "d", "state": "DONE"}]}
        merged = scheduler.final_aggregate(dag, None, None)
        self.assertEqual(merged["verdict"], "OK")

    def test_final_aggregate_empty_dag_fails(self) -> None:  # never fabricate a pass from nothing
        # A node-less run verified NOTHING; unresolved_nodes({}) is [] and no other synth
        # fires, so the empty-dag guard is the SOLE thing forcing FAIL. Pin it: a refactor
        # that drops it must break a test, not silently ship an empty run as green.
        for dag in ({}, {"nodes": {}}, {"meta": {"gas_remaining": 5}, "nodes": {}, "jobs": []}):
            merged = scheduler.final_aggregate(dag, None, None)
            self.assertEqual(merged["verdict"], "FAIL")
            self.assertTrue(any(d["id"] == "empty-dag" for d in merged["defects"]))

    def test_run_status_unverified_when_gas_frozen(self) -> None:  # only with unresolved work
        dag = {"meta": {"gas_remaining": 0}, "nodes": {"a": {"kind": "LEAF"}},
               "jobs": [{"node_id": "a", "state": "PENDING"}]}
        self.assertEqual(scheduler.run_status(dag, {"defects": []}), "UNVERIFIED")


class HaltingAcceptanceTests(unittest.TestCase):
    """§7: the whole system's soundness — total dispatches == total gas charged, and the
    lexicographic measure strictly decreases on dispatch/receipt steps (termination under
    DECOMPOSE-expansion rests on the global gas bound), over a full simulated run."""

    def _run(self, kinds, gas, receipt_status):
        """Simulate: seed -> loop [plan_wave -> dispatch_wave -> apply one receipt] until
        terminated. receipt_status(job) -> the status the (simulated) agent returns.
        Returns (dispatch_count, gas_charged, measures)."""
        dag = _pending_dag(kinds, gas=gas)
        gas0 = dag["meta"]["gas_remaining"]
        dispatches = 0
        measures = [scheduler.measure(dag)]
        for _ in range(1000):  # safety bound
            if scheduler.is_terminated(dag):
                break
            wave = scheduler.plan_wave(dag, 100000)
            if wave:
                dag = scheduler.dispatch_wave(dag, wave)
                dispatches += len([w for w in wave])
                measures.append(scheduler.measure(dag))
            # apply exactly one running receipt per iteration
            running = scheduler.running_jobs(dag)
            if running:
                j = running[0]
                dag = scheduler.apply_receipt(
                    dag, {"job_id": j["job_id"], "status": receipt_status(j), "lease": j.get("lease")})
                measures.append(scheduler.measure(dag))
        gas_charged = gas0 - dag["meta"]["gas_remaining"]
        return dispatches, gas_charged, measures

    def test_dispatches_equal_gas_charged_and_measure_decreases(self) -> None:
        dispatches, gas_charged, measures = self._run(["CRITIC"] * 4, gas=100, receipt_status=lambda j: "ok")
        self.assertEqual(dispatches, gas_charged)          # charge on EVERY dispatch
        for a, b in zip(measures, measures[1:]):
            self.assertLessEqual(b, a)                      # non-increasing each step
        self.assertLess(measures[-1], measures[0])         # net strict decrease

    def test_run_terminates_under_repeated_timeouts(self) -> None:
        # every job always times out -> attempts cap drains all to FAILED -> terminates
        dispatches, gas_charged, _ = self._run(["CRITIC"] * 2, gas=100, receipt_status=lambda j: "timeout")
        self.assertEqual(dispatches, gas_charged)
        # bounded: <= jobs * MAX_ATTEMPTS dispatches
        self.assertLessEqual(dispatches, 2 * 2)

    def test_decompose_expand_run_halts_and_dispatches_equal_gas(self) -> None:
        # A DECOMPOSE node expands to 2 leaves. The measure is NOT per-step monotone
        # across the expand (gas fixed, work added), so termination rests on the global
        # gas bound: dispatches == gas charged, bounded by the budget, and the run halts.
        dag = {"meta": {"gas_remaining": 100, "depth_max": 4, "node_max": 12, "next_seq": 0},
               "nodes": {"root": {"kind": "DECOMPOSE", "depth": 0, "deps": [],
                                  "scope_paths": [], "success_criteria_subset": []}}, "jobs": []}
        dag = scheduler.seed_jobs(dag)
        gas0 = dag["meta"]["gas_remaining"]
        dispatches = 0
        children = [{"kind": "LEAF", "deps": [], "scope_paths": ["a.py"], "success_criteria_subset": []},
                    {"kind": "LEAF", "deps": [], "scope_paths": ["b.py"], "success_criteria_subset": []}]
        for _ in range(1000):
            if scheduler.is_terminated(dag):
                break
            wave = scheduler.plan_wave(dag, 100000)
            if wave:
                dag = scheduler.dispatch_wave(dag, wave)
                dispatches += len(wave)
            running = scheduler.running_jobs(dag)
            if running:
                j = running[0]
                receipt = {"job_id": j["job_id"], "status": "ok", "lease": j.get("lease")}
                if j["node_id"] == "root":
                    receipt["children"] = children
                dag = scheduler.apply_receipt(dag, receipt)
        self.assertTrue(scheduler.is_terminated(dag))
        self.assertEqual(dispatches, gas0 - dag["meta"]["gas_remaining"])  # dispatches == gas charged
        self.assertLessEqual(dispatches, gas0)                             # bounded by the budget
        self.assertEqual(len(dag["nodes"]), 3)                            # root + 2 children resolved
