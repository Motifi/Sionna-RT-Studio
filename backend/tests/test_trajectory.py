"""Regression tests for sampled A3 and explicit time validation."""
import math
import unittest

from pydantic import ValidationError

from backend.models import TxLinkMetrics, HandoverConfig
from backend.studio_agent.trajectory import Plan, timeline


def hand(times_ms, powers, ttt=100):
    rows = [[TxLinkMetrics(txId=key, txName=key, numPaths=int(v is not None),
                           receivedPowerDbm=-200 if v is None else v,
                           losStatus="NLOS", rmsDelaySpreadNs=0, maxDopplerHz=0)
             for key, v in zip("abc", row)] for row in powers]
    return timeline(rows, [t / 1000 for t in times_ms], HandoverConfig(timeToTriggerMs=ttt))


class HandCases(unittest.TestCase):
    def test_strict_reset_first_zero_and_exact_expiry(self):
        # -57 equals -60+3. At 900 ms, only the first qualifying point has been seen.
        a, obs = hand([0, 100, 190, 900, 999, 1000],
                      [[-60, -65], [-60, -56], [-60, -57], [-60, -56], [-60, -56], [-60, -56]])
        self.assertEqual(obs[2]["candidates"], [])
        self.assertEqual(obs[3]["candidates"][0]["elapsedMs"], 0)
        self.assertFalse(obs[4]["candidates"][0]["ready"])
        self.assertEqual(a["servingTxIds"], list("aaaaab"))
        e, = a["events"]
        self.assertEqual((e["firstQualifiedStep"], e["stepIndex"]), (3, 5))
        self.assertAlmostEqual(e["elapsedMs"], 100)

    def test_each_timer_survives_a_new_leader(self):
        a, obs = hand([0, 20, 80, 120, 220],
                      [[-60, -65, -70], [-60, -55, -65], [-60, -54, -49],
                       [-60, -54, -48], [-60, -54, -48]])
        self.assertEqual(obs[3]["best"], 2)
        self.assertEqual([c["ready"] for c in obs[3]["candidates"]], [True, False])
        self.assertAlmostEqual(obs[3]["candidates"][1]["elapsedMs"], 40)
        self.assertEqual(a["servingTxIds"], list("aaabb"))
        self.assertEqual(obs[4]["candidates"][0]["firstQualifiedStep"], 4)

    def test_ties_and_ttt_zero(self):
        for ttt, step in [(0, 1), (100, 2)]:
            a, _ = hand([0, 50, 150], [[-60]*3, [-60, -50, -50], [-60, -50, -50]], ttt)
            self.assertEqual(a["servingTxIds"][0], "a")
            self.assertEqual(a["events"][0]["stepIndex"], step)
            self.assertEqual(a["events"][0]["toTxId"], "b")
        a, _ = hand([0, 1, 101], [[-60]*3, [-60, -51, -55], [-60, -54, -49]])
        self.assertEqual(a["events"][0]["toTxId"], "c")

    def test_no_path_is_not_a_numeric_threshold(self):
        a, obs = hand([0, 10, 50, 110, 300, 310, 410],
                      [[-210, None], [None, -230], [None, None], [None, -240],
                       [-200, None], [-201, None], [-202, None]])
        self.assertEqual(a["servingTxIds"], ["a", "a", None, "b", "b", "b", "a"])
        self.assertEqual(obs[2]["candidates"], [])
        e, = a["events"]
        self.assertEqual((e["firstQualifiedStep"], e["stepIndex"], e["pingPong"]), (4, 6, False))

    def test_outage_erases_ping_pong_history(self):
        a, _ = hand([0, 10, 20, 30, 40], [[-60, -80], [-60, -50], [None, None],
                                         [None, -50], [-40, -50]], 0)
        self.assertEqual(a["handoverCount"], 2)
        self.assertEqual(a["pingPongCount"], 0)


class Bounds(unittest.TestCase):
    def test_time_and_position(self):
        first = dict(x=1, y=2, z=3, timeS=0)
        other = dict(first, timeS=1)
        def make(samples):
            return Plan(coordinateFrame="ENU_m", samples=samples, ueId="u", handover={})
        self.assertEqual(len(make([first, other]).samples), 2)
        self.assertEqual(len(make([dict(first, timeS=i) for i in range(100)]).samples), 100)
        for samples in [[first], [dict(first, timeS=i) for i in range(101)], [other, dict(first, timeS=2)],
                        [first, other, dict(first, timeS=.9)], [first, first]]:
            with self.assertRaises(ValidationError):
                make(samples)
        for k, v in [('timeS', 1e-8), ('timeS', 3601), ('timeS', True), ('timeS', '1'), ('z', 0),
                     ('x', 251), ('y', float('nan')), ('z', float('inf')), ('height', 2)]:
            with self.assertRaises(ValidationError):
                make([first, {**other, k: v}])

    def test_decimal_microsecond(self):
        for start, end in [(0., .000001), (.000010, .000011), (.000013, .000014),
                           (1., 1.000001), (3599., 3599.000001)]:
            for t in (math.nextafter(end, 0), end, math.nextafter(end, math.inf), start, start / 2):
                times = ([0] if start else []) + [start, t]
                data = dict(coordinateFrame="ENU_m", ueId="u", handover={},
                            samples=[dict(x=0, y=0, z=2, timeS=v) for v in times])
                with self.subTest(times=times):
                    if t < end:
                        with self.assertRaises(ValidationError):
                            Plan(**data)
                    else:
                        Plan(**data)
