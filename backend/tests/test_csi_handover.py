"""Replaying a saved trajectory only needs its per-AP measurements."""
from copy import deepcopy
import unittest

from pydantic_core import to_jsonable_python

from backend import csi_runs
from backend.models import HandoverAnalysis, HandoverConfig, MobilityStep, TxLinkMetrics


def summary():
    # Deliberately mix AP order. The scalar power is a sum and has no serving ID.
    steps = []
    for i, powers in enumerate([(-65, -80), (-65, -60), (-64, -55), (None, None), (-82, None)]):
        links = [
            TxLinkMetrics(txId=ident, txName=ident.upper(), receivedPowerDbm=p if p is not None else -200,
                          rmsDelaySpreadNs=0, maxDopplerHz=0, numPaths=int(p is not None), losStatus="NLOS")
            for ident, p in zip(("a", "b"), powers)
        ]
        steps.append(MobilityStep(
            index=i, rxPosition={"x": i, "y": 0, "z": 2}, receivedPowerDbm=-50,
            rmsDelaySpreadNs=0, rmsDelaySpreadValid=False, numPaths=sum(link.numPaths for link in links),
            maxDopplerHz=0, losStatus="NLOS", paths=[], perTx=links[::-1] if i % 2 else links,
        ))
    return {"mode": "trajectory", "txIds": ["a", "b"], "txNames": ["A", "B"],
            "timeSeconds": [0, 0.03, 0.16, 0.18, 0.65], "steps": steps, "handover": {"archived": True}}


class TestCsiHandover(unittest.TestCase):
    def test_legacy_missing_version_and_v2_keep_their_own_events(self):
        for version in (1, 2):
            with self.subTest(version=version):
                run = to_jsonable_python(summary())
                saved = run["handover"] = {
                    "hysteresisDb": 3, "timeToTriggerMs": 160, "pingPongWindowS": 1,
                    "servingTxIds": ["a", "a", "b", "b" if version == 1 else None, "a"],
                    "events": [dict(stepIndex=2, timeS=.16, fromTxId="a", toTxId="b",
                                    fromTxName="A", toTxName="B", pingPong=False)],
                    "handoverCount": 1, "pingPongCount": 0, "instantaneousChangeCount": 1,
                }
                if version == 2:
                    saved["associationVersion"] = 2
                before = deepcopy(run)
                recorded = HandoverAnalysis.model_validate(saved)
                self.assertEqual(recorded.associationVersion, version)
                self.assertEqual(recorded.events[0].timeS, .16)
                self.assertIsNone(recorded.events[0].firstQualifiedS)
                self.assertIsNone(recorded.events[0].elapsedMs)
                trial = csi_runs.replay_handover(run, HandoverConfig())
                self.assertEqual(trial.associationVersion, 3)
                self.assertEqual(trial.events, [])
                self.assertEqual(trial.servingTxIds, ["a", "a", "a", None, "a"])
                self.assertEqual(before, run)

    def test_live_and_archived_replay_obey_real_times_and_leave_the_run_intact(self):
        original = summary()
        saved = to_jsonable_python(original)
        for data in [original, saved]:
            before = deepcopy(data)
            replay = csi_runs.replay_handover(data, HandoverConfig())
            self.assertEqual(replay.associationVersion, 3)
            # Qualification begins at .03, leaving only .13 before the outage.
            self.assertEqual(replay.servingTxIds, ["a", "a", "a", None, "a"])
            self.assertEqual(replay.events, [])
            replay = csi_runs.replay_handover(data, HandoverConfig(timeToTriggerMs=130))
            self.assertEqual(replay.servingTxIds, ["a", "a", "b", None, "a"])
            self.assertEqual(replay.handoverCount, 1)
            self.assertEqual(replay.events[0].timeS, 0.16)
            self.assertEqual(replay.events[0].firstQualifiedS, 0.03)
            self.assertEqual(replay.events[0].firstQualifiedStep, 1)
            self.assertEqual(replay.events[0].elapsedMs, 130)
            self.assertEqual(replay.events[0].toTxName, "B")
            self.assertEqual(replay.pingPongCount, 0)
            fast = csi_runs.replay_handover(data, HandoverConfig(timeToTriggerMs=0))
            self.assertEqual(fast.events[0].stepIndex, 1)
            slow = csi_runs.replay_handover(data, HandoverConfig(hysteresisDb=10))
            self.assertEqual(slow.servingTxIds, ["a", "a", "a", None, "a"])
            self.assertEqual(slow.instantaneousChangeCount, 1)
            self.assertEqual(data, before)

    def test_replay_rejects_incomplete_or_ambiguous_series(self):
        data = to_jsonable_python(summary())
        for bad_fields in [
            {"mode": "static"}, {"txIds": ["a"]}, {"txIds": ["a", "a"]},
            {"timeSeconds": [0, 1]}, {"timeSeconds": [0, 1, 1, 2, 3]},
            {"steps": []}, {"steps": data["steps"][::-1]},
        ]:
            with self.subTest(fields=bad_fields.keys()), self.assertRaises(ValueError):
                csi_runs.replay_handover({**data, **bad_fields}, HandoverConfig())
        for invalid_link in [{"txId": "b"}, {"txId": "c"}, {"numPaths": -1},
                             {"receivedPowerDbm": float("nan")}]:
            broken = deepcopy(data)
            broken["steps"][0]["perTx"][0].update(invalid_link)
            with self.subTest(link=invalid_link), self.assertRaises(ValueError):
                csi_runs.replay_handover(broken, HandoverConfig())
