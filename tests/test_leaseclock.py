import unittest

from scripts import leaseclock, runlimits


class TestStamp(unittest.TestCase):
    def test_token_and_deadline(self):
        lease = leaseclock.stamp("a", 0, now=1000)
        self.assertEqual(lease["token"], "a#0")
        self.assertEqual(lease["deadline"], 2800)

    def test_default_ttl_is_1800(self):
        lease = leaseclock.stamp("job", 3, now=0.0)
        self.assertEqual(lease["token"], "job#3")
        self.assertEqual(lease["deadline"], 1800)

    def test_custom_ttl(self):
        lease = leaseclock.stamp("x", 1, now=100.0, ttl_s=60)
        self.assertEqual(lease["deadline"], 160)

    def test_token_omits_timestamp_no_rotation(self):
        # Same job_id + attempts stamped at different wall-clocks yields
        # an identical token (the lease no-rotation invariant).
        a = leaseclock.stamp("j", 2, now=1000.0)
        b = leaseclock.stamp("j", 2, now=9999.0)
        self.assertEqual(a["token"], b["token"])


class TestTtlFor(unittest.TestCase):
    """#67 (c): a node's lease must outlast the node's own lens-5 budget, or the reaper
    requeues a node that is still verifying. The lease is derived here, from the two
    defaults it depends on, never retyped as arithmetic in the SKILL."""

    def test_no_budget_is_the_default_lease(self):
        self.assertEqual(leaseclock.ttl_for(), leaseclock.DEFAULT_TTL_S)
        self.assertEqual(leaseclock.ttl_for(None), leaseclock.DEFAULT_TTL_S)

    def test_the_default_budget_is_the_default_lease(self):
        self.assertEqual(leaseclock.ttl_for(runlimits.DEFAULT_TIMEOUT_S),
                         leaseclock.DEFAULT_TTL_S)

    def test_a_shorter_budget_never_shortens_the_lease(self):
        low = runlimits.BOUNDS["timeout_s"][0]
        self.assertEqual(leaseclock.ttl_for(low), leaseclock.DEFAULT_TTL_S)
        self.assertEqual(leaseclock.ttl_for(runlimits.DEFAULT_TIMEOUT_S - 1),
                         leaseclock.DEFAULT_TTL_S)

    def test_a_longer_budget_lengthens_the_lease_by_the_same_margin(self):
        margin = leaseclock.DEFAULT_TTL_S - runlimits.DEFAULT_TIMEOUT_S
        self.assertEqual(margin, 300)
        self.assertEqual(leaseclock.ttl_for(runlimits.DEFAULT_TIMEOUT_S + 1),
                         leaseclock.DEFAULT_TTL_S + 1)
        self.assertEqual(leaseclock.ttl_for(3600), 3900)

    def test_the_lease_outlasts_every_budget_a_packet_can_set(self):
        low, high = runlimits.BOUNDS["timeout_s"]
        for budget in (low, 600, runlimits.DEFAULT_TIMEOUT_S, 1501, 2700, high):
            with self.subTest(budget=budget):
                self.assertGreater(leaseclock.ttl_for(budget), budget)

    def test_a_budget_outside_the_packet_bounds_is_refused(self):
        for bad in (0, -1, 59, 3601, True, "1800", 1800.0):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    leaseclock.ttl_for(bad)

    def test_the_result_stamps_a_deadline(self):
        lease = leaseclock.stamp("n", 0, now=1000.0, ttl_s=leaseclock.ttl_for(3600))
        self.assertEqual(lease["deadline"], 4900.0)


class TestExpired(unittest.TestCase):
    def test_returns_expired_job_ids(self):
        leases = {"a": {"deadline": 2800}, "b": {"deadline": 500}}
        self.assertEqual(leaseclock.expired(leases, now=1000), ["b"])

    def test_boundary_deadline_equals_now_is_expired(self):
        leases = {"a": {"deadline": 1000}}
        self.assertEqual(leaseclock.expired(leases, now=1000), ["a"])

    def test_deterministic_sorted_output(self):
        leases = {
            "zeta": {"deadline": 10},
            "alpha": {"deadline": 10},
            "mid": {"deadline": 10},
        }
        self.assertEqual(
            leaseclock.expired(leases, now=1000),
            ["alpha", "mid", "zeta"],
        )

    def test_none_expired(self):
        leases = {"a": {"deadline": 5000}, "b": {"deadline": 6000}}
        self.assertEqual(leaseclock.expired(leases, now=1000), [])

    def test_empty_leases(self):
        self.assertEqual(leaseclock.expired({}, now=1000), [])

    def test_malformed_lease_degrades_to_expired(self):
        # A lease missing a deadline is treated as already-expired (fail-safe:
        # reap it rather than let an unbounded turn run forever).
        leases = {"a": {}, "b": {"deadline": 9000}}
        self.assertEqual(leaseclock.expired(leases, now=1000), ["a"])

    def test_non_numeric_deadline_degrades_to_expired(self):
        # A non-numeric deadline hits the except (TypeError, ValueError) fail-safe:
        # it cannot prove the turn is live, so it is reaped, never left running forever.
        leases = {"a": {"deadline": "abc"}, "b": {"deadline": 9000}}
        self.assertEqual(leaseclock.expired(leases, now=1000), ["a"])

    def test_non_dict_lease_degrades_to_expired(self):
        # A lease value that is not a dict fails the isinstance guard -> deadline stays
        # None -> reaped. A malformed lease must never smuggle an unbounded turn through.
        leases = {"a": "notadict", "b": {"deadline": 9000}}
        self.assertEqual(leaseclock.expired(leases, now=1000), ["a"])


if __name__ == "__main__":
    unittest.main()
