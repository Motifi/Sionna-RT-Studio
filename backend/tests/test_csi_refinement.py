"""A finer solve must use the archived scene and the recorded ENU polyline."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from backend.csi_runs import CsiRunRequest
from backend.csi_store import ArchivedCsiRun, CsiRefinementRequest


class TestCsiRefinement(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.project, self.parent = uuid4(), uuid4().hex
        a, b, c = (dict(zip("xyz", xyz)) for xyz in [(0, 0, 2), (3, 0, 6), (3, 2, 6)])
        req = CsiRunRequest(
            projectId=self.project, mode="trajectory", output="cir", buildings=[], freqGhz=3.7,
            txs=[{"id": "ap", "enu": a, "powerDbm": 17}], rxs=[{"id": "ue", "enu": c}],
            fronthaulMbpsByTxId={"ap": 14.0}, numSubcarriers=32, maxDepth=2, combineMode="sum",
            handover={"timeToTriggerMs": 320}, options={"pathSeed": 24},
            waypoints=[a, b, c], timeSeconds=[0, 2, 3],
        )
        self.source = req.model_dump(mode="json")
        self.summary = dict(projectId=str(self.project), runId=self.parent, mode="trajectory",
                            timeSeconds=[0, 2, 3], rxPositions=[[[0, 0, 2]], [[3, 0, 6]], [[3, 2, 6]]])
        self.plan = dict(projectId=self.project, parentRunId=self.parent, centerSampleIndex=1,
                         targetIntervalMs=500, sourceTimes=[1, 1.5, 2, 2.5, 2.75])

    def archive(self):
        def write(name, data):
            raw = json.dumps(data).encode()
            (self.folder / name).write_bytes(raw)
            return hashlib.sha256(raw).hexdigest()
        request = write("request.json", self.source)
        manifest = write("manifest.json", {"files": {"request.json": request}})
        summary = write("summary.json", self.summary)
        return ArchivedCsiRun(self.folder, {"projectId": str(self.project), "runId": self.parent,
                                            "files": {"summary.json": summary, "manifest.json": manifest}})

    def test_clipped_3d_path_preserves_turns_timing_and_frozen_solver_settings(self):
        record = self.archive()
        before = {p: p.read_bytes() for p in self.folder.iterdir()}
        req, meta = record.refinement(CsiRefinementRequest(**self.plan))
        self.assertEqual(before, {p: p.read_bytes() for p in self.folder.iterdir()})
        self.assertEqual(req.timeSeconds, [0, .5, 1, 1.5, 1.75])
        self.assertEqual(req.waypointFrame, "ENU_m")
        self.assertFalse(req.deriveTimeFromSpeed)
        self.assertEqual([(p.x, p.y, p.z) for p in req.waypoints],
                         [(1.5, 0, 4), (2.25, 0, 5), (3, 0, 6), (3, 1, 6), (3, 1.5, 6)])
        for key, value in req.model_dump(mode="json").items():
            if key not in ("waypoints", "timeSeconds", "waypointFrame"):
                self.assertEqual(value, self.source[key], key)
        self.assertEqual(meta, dict(parentRunId=self.parent, centerSampleIndex=1, localCenterIndex=2,
                                    startTimeS=1, endTimeS=2.75, startDistanceM=2.5, targetIntervalMs=500))

    def test_reject_wrong_parent_missing_turns_spoofed_inputs_and_bad_times(self):
        record = self.archive()
        for changes in [
            dict(parentRunId=uuid4().hex), dict(projectId=uuid4()), dict(centerSampleIndex=0),
            dict(centerSampleIndex=4), dict(targetIntervalMs=0), dict(targetIntervalMs=499),
            dict(sourceTimes=[1, 1.4, 1.8, 2.2, 2.4]), dict(sourceTimes=[1.5, 2, 2]),
            dict(sourceTimes=[2, 1.5]), dict(sourceTimes=[1, 2, 3.2], targetIntervalMs=2000),
            dict(sourceTimes=[i / 50 for i in range(101)]), dict(sourceTimes=[2, float("inf")]),
            dict(sourceTimes=[2]), dict(txs=[]), dict(handover={"timeToTriggerMs": 20}),
            dict(waypoints=[]), dict(sourceTimes=[0, 2, 3], targetIntervalMs=2000),
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                record.refinement(CsiRefinementRequest(**{**self.plan, **changes}))

    def test_reject_static_already_refined_and_corrupt_recordings(self):
        for bad in [dict(mode="static"), dict(refinement={"parentRunId": uuid4().hex}),
                    dict(rxPositions=[[[2, 0, 0]]]), dict(timeSeconds=[0, 2, 2])]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                old = self.summary
                self.summary = {**old, **bad}
                record = self.archive()
                self.summary = old
                record.refinement(CsiRefinementRequest(**self.plan))
        for name in ("summary.json", "request.json", "manifest.json"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "integrity"):
                record = self.archive()
                with (self.folder / name).open("ab") as f:
                    f.write(b" ")
                record.refinement(CsiRefinementRequest(**self.plan))

    def test_refinement_respects_link_limit_even_for_legal_parent(self):
        self.source["txs"] = [{**self.source["txs"][0], "id": str(i)} for i in range(64)]
        self.source["fronthaulMbpsByTxId"] = {}
        with self.assertRaisesRegex(ValueError, "4096"):
            self.archive().refinement(CsiRefinementRequest(**{
                **self.plan, "sourceTimes": [i / 32 for i in range(65)],
            }))
