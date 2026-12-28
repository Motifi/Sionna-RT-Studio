"""Only synthetic per-AP observations, never a ray solver or a project folder."""
from copy import deepcopy
from unittest import TestCase

from backend.csi_window import compare_window
from backend.models import HandoverConfig


def scene(times, powers, *, local=False):
    start = times[0]
    steps = []
    for i, t in enumerate(times):
        row = [
            dict(txId=key, txName=name, receivedPowerDbm=-200 if v is None else v,
                 numPaths=int(v is not None), rmsDelaySpreadNs=0, maxDopplerHz=0, losStatus="NLOS")
            for key, name, v in zip(("a", "b"), ("A", "B"), powers(t))
        ]
        steps.append(dict(index=i, rxPosition=dict(x=t, y=0, z=1), receivedPowerDbm=-40,
                          rmsDelaySpreadNs=0, numPaths=1, maxDopplerHz=0, losStatus="NLOS",
                          paths=[], perTx=row[::-1] if i % 2 else row))
    return dict(mode="trajectory", projectId="test", sceneId="room", runId=("b" if local else "a") * 32,
                rxIds=["mobile"], txIds=["a", "b"], txNames=["A", "B"], txPositions=[[0, 0, 2], [5, 0, 2]],
                carrierFrequencyGhz=5, timeSeconds=[t - start for t in times],
                rxPositions=[[[t, 0, 1]] for t in times], steps=steps)


def crossover(t):
    return (-60, -70) if t < 1.5 else (-70, -60)


def pair(times=None, power=crossover, center=3, parent_power=None):
    times = times or [.5, 1, 1.25, 1.5, 1.75, 2, 2.25, 2.5, 2.75, 3, 4, 4.5]
    parent = scene([0, 1, 2, 3, 4, 5], parent_power or power)
    local = scene(times, power, local=True)
    local["refinement"] = dict(parentRunId=parent["runId"], startTimeS=times[0], endTimeS=times[-1],
                               centerSampleIndex=center, localCenterIndex=times.index(center), targetIntervalMs=1000)
    return parent, local


POLICY = HandoverConfig(timeToTriggerMs=1200)


class WindowComparisonTests(TestCase):
    def test_paired_observations_and_controlled_density(self):
        parent, local = pair()
        saved = deepcopy((parent, local))
        report = compare_window(parent, local, POLICY)
        self.assertEqual(saved, (parent, local))
        self.assertEqual(report["parentRunId"], parent["runId"])
        self.assertEqual(report["localRunId"], local["runId"])
        self.assertEqual(report["prefixCount"], 1)
        self.assertEqual(report["associationVersion"], 3)
        self.assertEqual([(r["parentIndex"], r["localIndex"]) for r in report["shared"]],
                         [(1, 1), (2, 5), (3, 9), (4, 10)])
        self.assertEqual(len(report["full"]["serving"]), 6)
        self.assertEqual(len(report["local"]["serving"]), 12)
        for case, count, at, index in (
                ("full", 4, 4, 4), ("sparseHistory", 6, 4, 10), ("sparseReset", 6, 4, 10),
                ("denseHistory", 12, 2.75, 8), ("local", 12, 2.75, 8)):
            self.assertEqual(report[case]["count"], count)
            self.assertEqual(report[case]["firstTxId"], "a")
            event, = report[case]["events"]
            self.assertEqual((event["from"], event["to"], event["timeS"], event["stepIndex"]), ("a", "b", at, index))
        full, fine = (report[key]["events"][0] for key in ("full", "local"))
        self.assertEqual((full["creditedFromS"], full["firstQualifiedS"], full["elapsedMs"]), (2, 2, 2000))
        self.assertEqual((fine["creditedFromS"], fine["firstQualifiedS"], fine["elapsedMs"]), (1.5, 1.5, 1250))
        self.assertEqual(fine["previousMs"], 1000)

    def test_pre_window_history_can_trigger_on_entry_while_reset_has_no_event(self):
        report = compare_window(*pair([2.25, 2.5, 3, 4, 4.25]), HandoverConfig(timeToTriggerMs=250))
        self.assertEqual(report["prefixCount"], 3)
        for key in ("sparseHistory", "denseHistory"):
            event, = report[key]["events"]
            self.assertEqual((event["stepIndex"], event["timeS"], event["creditedFromS"]), (0, 2.25, 2))
            self.assertEqual(event["previousMs"], 0)
        for key in ("sparseReset", "local"):
            self.assertEqual(report[key]["firstTxId"], "b")
            self.assertEqual(report[key]["events"], [])

    def test_both_window_bounds_inclusive_and_no_duplicate_endpoints(self):
        def toggling(t):
            return (-50, -60) if t < 1 or t >= 2 else (-60, -50)
        report = compare_window(*pair([1, 1.5, 2], toggling, 1), HandoverConfig(timeToTriggerMs=0))
        self.assertEqual(len(report["shared"]), 2)
        self.assertEqual(report["sparseHistory"]["count"], 2)
        self.assertEqual([e["timeS"] for e in report["full"]["events"]], [1, 2])
        self.assertEqual([e["timeS"] for e in report["denseHistory"]["events"]], [1, 2])
        self.assertEqual([e["timeS"] for e in report["local"]["events"]], [2])
        self.assertEqual(report["full"]["events"][-1]["pingPong"], True)
        self.assertFalse(report["local"]["events"][-1]["pingPong"])

    def test_history_is_not_a_starting_ap_shortcut(self):
        report = compare_window(*pair([2, 2.125, 2.25, 3]), HandoverConfig(timeToTriggerMs=250))
        self.assertEqual(report["denseHistory"]["firstTxId"], "a")
        self.assertEqual(report["denseHistory"]["events"][0]["timeS"], 2.25)
        self.assertEqual(report["local"]["firstTxId"], "b")
        self.assertEqual(report["sparseReset"]["events"], [])

    def test_outages_and_reacquisition_keep_the_denominator_reset_the_timer(self):
        def gaps(t):
            return (None, None) if t == 2 else (-215, None) if t < 2 else (None, -74)
        report = compare_window(*pair([1, 1.5, 2, 2.5, 3], gaps), POLICY)
        self.assertEqual(len(report["shared"]), 3)
        self.assertEqual(report["local"]["serving"][0], {"txId": "a", "dbm": -215})
        self.assertEqual(report["local"]["serving"][2], {"txId": None, "dbm": None})
        self.assertEqual(report["local"]["events"], [])
        self.assertEqual(report["local"]["serving"][3]["txId"], "b")

    def test_unreachable_serving_ap_is_a_failure_during_ttt(self):
        def lost(t):
            return (-63, None) if t < 2 else (None, -55)
        report = compare_window(*pair(power=lost), POLICY)
        self.assertEqual(report["full"]["serving"][2], {"txId": "a", "dbm": None})
        self.assertEqual(report["full"]["serving"][3], {"txId": "a", "dbm": None})
        self.assertEqual(report["full"]["serving"][4], {"txId": "b", "dbm": -55})

    def test_whole_route_one_shared_point_and_different_rss(self):
        complete = compare_window(*pair([0, 1, 2, 2.5, 3, 4, 5]), POLICY)
        self.assertEqual(complete["prefixCount"], 0)
        self.assertEqual(complete["sparseHistory"], complete["sparseReset"])
        self.assertEqual(complete["denseHistory"]["events"], complete["local"]["events"])
        one = compare_window(*pair([2.75, 3, 3.25]), POLICY)
        self.assertEqual(len(one["shared"]), 1)
        self.assertEqual(one["sparseHistory"]["count"], 3)
        changed = compare_window(*pair(parent_power=lambda _: (-60, -70)), POLICY)
        self.assertEqual(changed["full"]["events"], [])
        self.assertEqual(changed["sparseHistory"]["events"][0]["timeS"], 4)

    def test_misaligned_or_incomplete_archives_are_not_compared(self):
        for field, value in [("sceneId", "other"), ("txIds", ["b", "a"]), ("rxIds", ["other"]),
                             ("projectId", "other"), ("carrierFrequencyGhz", 7), ("refinement", None),
                             ("mode", "static"), ("steps", []), ("rxPositions", []), ("txPositions", [])]:
            parent, local = pair()
            local[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                compare_window(parent, local, POLICY)
        for field, value in [("parentRunId", "a"), ("startTimeS", -.1), ("endTimeS", 8),
                             ("centerSampleIndex", 0), ("localCenterIndex", 1)]:
            parent, local = pair()
            local["refinement"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                compare_window(parent, local, POLICY)
        for times in ([1.9, 2.1, 3], [2, 2 + 1e-11, 3], [2, 2, 3]):
            with self.subTest(times=times), self.assertRaises(ValueError):
                compare_window(*pair(times), POLICY)
        parent, local = pair()
        local["rxPositions"][5][0][0] += .01
        with self.assertRaises(ValueError):
            compare_window(parent, local, POLICY)
