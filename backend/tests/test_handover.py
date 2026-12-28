"""Unit tests for the A3 hysteresis/TTT handover state machine (no GPU).

Run with:  .venv/bin/python -m unittest discover backend/tests
"""
from itertools import product
import unittest

from backend.handover import NO_PATH_DBM, a3_association, step_durations


def qualifies(row, source, target):
    return row[target] is not None and (row[source] is None or row[target] > row[source] + 3)


def reference(times_ms, rss, ids, ttt_ms):
    """Reconstruct the longest uninterrupted suffix from scratch, without an accumulating timer."""
    served, events, checks = [], [], []
    current = None
    boundary = 0
    for i, row in enumerate(rss):
        heard = [tx for tx in ids if row[tx] is not None]
        entry = dict(source=current, candidate=None, qualifies=None, first_sample=None,
                     first_s=None, dwell_ms=None, switched=False)
        if current is None or not heard:
            current = max(heard, key=row.__getitem__, default=None)
            boundary = i + 1
        else:
            target, = [tx for tx in ids if tx != current]
            ready = qualifies(row, current, target)
            entry.update(candidate=target, qualifies=ready)
            if ready:
                first = i
                while first > boundary and qualifies(rss[first - 1], current, target):
                    first -= 1
                dwell = times_ms[i] - times_ms[first]
                entry.update(first_sample=first + 1, first_s=times_ms[first] / 1000, dwell_ms=dwell)
                if dwell + 1e-9 >= ttt_ms:
                    events.append((i, first, current, target))
                    current = target
                    boundary = i + 1
                    entry["switched"] = True
        entry["served"] = current
        checks.append(entry)
        served.append(current)
    return served, events, checks


def _run(rss, dt=0.1, hyst=3.0, ttt=0.16, window=1.0):
    return a3_association(rss, [0.0] + [dt] * (len(rss) - 1),
                          hysteresis_db=hyst, ttt_s=ttt,
                          ping_pong_window_s=window)


class TestStepDurations(unittest.TestCase):
    def test_distance_over_speed(self):
        d = step_durations([[0, 0, 0], [10, 0, 0], [10, 5, 0]], speed_ms=5.0)
        self.assertEqual(d, [0.0, 2.0, 1.0])

    def test_zero_speed(self):
        self.assertEqual(step_durations([[0, 0, 0], [1, 0, 0]], 0.0), [0.0, 0.0])


class TestA3(unittest.TestCase):
    def test_integer_clock_against_all_short_two_ap_traces(self):
        # 6**4 suffixes, each replayed at three TTT settings. Reconstruct
        # qualifying stretches by timestamp lookup, never an accumulated dt.

        basis = [(-50, -60), (-60, -50), (-60, -57), (None, -80), (-80, None), (None, None)]
        clock = [0, 511, 571, 671, 831]  # ms. The large first gap never earns credit.
        intervals = [0] + [(b-a)/1000 for a, b in zip(clock, clock[1:])]
        for suffix in product(basis, repeat=4):
            rows = [basis[0], *suffix]
            rss = [[p if p is not None else NO_PATH_DBM for p in row] for row in rows]
            for ms in (0, 160, 320):
                served, events, _ = reference(clock, rows, (0, 1), ms)
                result = a3_association(rss, intervals, ttt_s=ms/1000)
                self.assertEqual(result["servingIdx"], [-1 if k is None else k for k in served], (rows, ms))
                self.assertEqual([(e["stepIndex"], e["firstQualifiedStep"], e["fromIdx"], e["toIdx"])
                                  for e in result["events"]], events, (rows, ms))

    def test_bad_clocks_and_misaligned_rows_are_rejected(self):
        rows = [[-60, -80], [-60, -50]]
        for dt in ([0], [1, 1], [0, -.1], [0, float("nan")], [0, float("inf")]):
            with self.assertRaises(ValueError):
                a3_association(rows, dt)
        with self.assertRaises(ValueError):
            a3_association([rows[0], [-70]], [0, .5])
        with self.assertRaises(ValueError):
            a3_association(rows, [0, .5], reachable=[[True, False]])

    def test_observation_clock_excludes_every_gap_before_first_qualification(self):
        for gap in (.001, .2, 12.0):
            with self.subTest(gap=gap):
                powers = [[-50, -70]] + [[-70, -50]] * 4
                r = a3_association(powers, [0, gap, .05, .109, .001], ttt_s=.16)
                event, = r["events"]
                self.assertEqual((event["firstQualifiedStep"], event["stepIndex"]), (1, 4))
                self.assertAlmostEqual(event["elapsedS"], .16)
                self.assertAlmostEqual(event["timeS"], gap + .16)

    def test_single_observation_never_satisfies_positive_ttt(self):
        for ttt in (1e-13, .16, .512):
            self.assertEqual(_run([[-60, -80], [-60, -50]], dt=5, ttt=ttt)["events"], [])
        immediate, = _run([[-60, -80], [-60, -50]], dt=5, ttt=0)["events"]
        self.assertEqual((immediate["firstQualifiedStep"], immediate["elapsedS"]), (1, 0))

    def test_break_at_exact_hysteresis_restarts_timer(self):
        powers = [[-60, p] for p in (-80, -53, -54, -57, -52, -52, -52)]
        event, = a3_association(powers, [0, .6, .15, .1, .2, .08, .08], ttt_s=.16)["events"]
        self.assertEqual((event["firstQualifiedStep"], event["stepIndex"]), (4, 6))
        self.assertAlmostEqual(event["elapsedS"], .16)

    def test_multiple_candidates_keep_independent_streaks(self):
        r = _run([[-60, -80, -85], [-60, -52, -80], [-60, -51, -45], [-60, -51, -44]])
        event, = r["events"]
        self.assertEqual((event["firstQualifiedStep"], event["stepIndex"], event["toIdx"]), (1, 3, 1))

    def test_sample_rate_and_delay_quantization(self):
        for times, expected in (([0, .2, .4, .6, .8], .6),
                                ([0, .1, .2, .3, .4, .5, .6, .7, .8], .6),
                                ([0, .4, .55, .56, .9], .56),
                                ([0, .4, .9], .9)):
            rss = [[-60, -80 if t < .4 else -50] for t in times]
            event, = a3_association(rss, [0] + [b-a for a,b in zip(times,times[1:])])["events"]
            self.assertEqual(times[event["firstQualifiedStep"]], .4)
            self.assertAlmostEqual(event["timeS"], expected)

    def test_missing_neighbor_breaks_streak_without_releasing_reachable_serving(self):
        r = a3_association([[-60, -80]] + [[-60, -50]] * 5, [0] + [.1] * 5,
                           reachable=[[True, i != 2] for i in range(6)])
        event, = r["events"]
        self.assertEqual((event["firstQualifiedStep"], event["stepIndex"]), (3, 5))

    def test_no_pre_outage_dwell_carried_into_reacquisition(self):
        none = [NO_PATH_DBM, NO_PATH_DBM]
        r = _run([[-60,-70], [-60,-50], none, [-60,-80], [-60,-50], [-60,-50]])
        self.assertEqual(r["servingIdx"], [0, 0, -1, 0, 0, 0])
        self.assertFalse(r["events"])

    def test_clean_crossover_hands_over_once(self):
        # Tx0 fades, Tx1 rises; the margin exceeds 3 dB from step 3 on.
        # First observed at 0.3 s. Two more 0.1 s intervals are needed.
        rss = [[-60, -80], [-64, -72], [-68, -66], [-72, -62], [-76, -58], [-80, -54]]
        r = _run(rss)
        self.assertEqual(len(r["events"]), 1)
        self.assertEqual(r["events"][0]["toIdx"], 1)
        self.assertEqual(r["events"][0]["firstQualifiedStep"], 3)
        self.assertEqual(r["events"][0]["stepIndex"], 5)
        self.assertEqual(r["servingIdx"], [0, 0, 0, 0, 0, 1])

    def test_hysteresis_suppresses_flapping(self):
        # Neighbors trade a 1 dB lead every step: the instantaneous server flips
        # constantly but never clears a 3 dB hysteresis.
        rss = [[-60, -61], [-61, -60], [-60, -61], [-61, -60], [-60, -61]]
        r = _run(rss)
        self.assertEqual(len(r["events"]), 0)
        self.assertEqual(r["instantaneousChanges"], 4)
        self.assertEqual(r["servingIdx"], [0] * 5)

    def test_ttt_requires_sustained_margin(self):
        # The 10 dB spike lasts one 0.1 s step — shorter than TTT 0.16 s.
        rss = [[-60, -80], [-60, -50], [-60, -80], [-60, -80]]
        r = _run(rss)
        self.assertEqual(len(r["events"]), 0)

    def test_zero_ttt_hands_over_immediately(self):
        rss = [[-60, -80], [-60, -50], [-60, -80]]
        r = _run(rss, ttt=0.0)
        self.assertEqual(len(r["events"]), 2)          # over and straight back
        self.assertEqual(r["events"][0]["stepIndex"], 1)
        self.assertTrue(r["events"][1]["pingPong"])    # returned within 1 s

    def test_ping_pong_flagged_only_within_window(self):
        rss = [[-60, -80], [-60, -50], [-60, -80]]
        r = _run(rss, ttt=0.0, window=0.05)            # return takes 0.1 s > window
        self.assertEqual(len(r["events"]), 2)
        self.assertFalse(r["events"][1]["pingPong"])

    def test_unreachable_start_latches_when_coverage_appears(self):
        rss = [[NO_PATH_DBM, NO_PATH_DBM], [NO_PATH_DBM, -70], [-75, -70]]
        r = _run(rss)
        self.assertEqual(r["servingIdx"], [-1, 1, 1])  # latches to first coverage
        self.assertEqual(r["instantaneousChanges"], 0) # -1 transitions don't count

    def test_outage_releases_serving_and_reacquires_without_handover(self):
        none = NO_PATH_DBM
        rss = [[-70, -92], [-90, -91], [-96, -94], [none, none], [none, -85], [-82, -82]]
        r = a3_association(rss, [0, 0.1, 0.3, 0.8, 0.1, 0.6])
        self.assertEqual(r["servingIdx"], [0, 0, 0, -1, 1, 1])
        self.assertEqual(r["events"], [])
        self.assertEqual(r["instantaneousChanges"], 2)

    def test_outage_resets_dwell_and_ping_pong_memory(self):
        none = [NO_PATH_DBM, NO_PATH_DBM]
        rss = [[-60, -80], [-60, -50], [-60, -50], [-60, -50], [-60, -80], none,
               none, [-60, -50], [-60, -80], [-60, -80], [-60, -80]]
        r = _run(rss)
        self.assertEqual(r["servingIdx"], [0, 0, 0, 1, 1, -1, -1, 1, 1, 1, 0])
        self.assertEqual([event["stepIndex"] for event in r["events"]], [3, 10])
        self.assertFalse(r["events"][-1]["pingPong"])

    def test_ttt_equality_is_stable_after_subtraction_of_absolute_times(self):
        r = a3_association([[-60, -80], [-60, -50], [-60, -50]], [0, 1, 1.16 - 1])
        self.assertEqual(r["servingIdx"], [0, 0, 1])

    def test_ping_pong_exactly_on_window_boundary(self):
        r = _run([[-60, -80], [-60, -50], [-60, -50], [-60, -80]], ttt=0, window=0.2)
        self.assertTrue(r["events"][-1]["pingPong"])

    def test_three_tx_hands_over_to_strongest_qualifier(self):
        # Both neighbors clear the margin; Tx2 is stronger at expiry.
        rss = [[-60, -80, -80], [-60, -50, -45], [-60, -50, -45], [-60, -50, -45]]
        r = _run(rss)
        self.assertEqual(len(r["events"]), 1)
        self.assertEqual(r["events"][0]["toIdx"], 2)

    def test_empty_series(self):
        r = a3_association([], [], 3.0, 0.16, 1.0)
        self.assertEqual(r["servingIdx"], [])
        self.assertEqual(r["events"], [])


if __name__ == "__main__":
    unittest.main()
