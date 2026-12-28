"""Regression for the original web host after extracting the shared CSI capture service."""
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

import numpy as np

from backend.csi_store import CsiCaptureRequest, CsiRunStore
from backend.models import HandoverConfig
from backend.simulation_jobs import SimulationJobQueue, SOLVER_LOCK
from backend.studio_agent.contract import Scene
from backend.studio_agent.model import compile_request
from backend.studio_agent.service import Studio
from backend.tests.test_studio_agent import example


@unittest.skipUnless(os.getenv("SRTS_TEST_RT") == "1", "Requires the Studio ray tracer")
class WebAndAgentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.web_root = self.root / "work" / ".." / "http-runs"
        with patch.dict(os.environ, SRTS_RUNS_DIR=str(self.web_root)):
            from backend import main
        self.api = main
        self.queue = SimulationJobQueue(SOLVER_LOCK)
        self.enterContext(patch.object(main, "_csi_store", CsiRunStore(self.web_root)))
        self.enterContext(patch.object(main, "_simulation_jobs", self.queue))
        self.addCleanup(self.queue.join)

    def run_async(self, request):
        job = uuid4()
        reply = self.api.api_start_csi_job(request, jobId=job)
        self.assertEqual(reply.status_code, 202)
        self.assertEqual(json.loads(reply.body)["jobId"], str(job))
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            status = asyncio.run(self.api.api_simulation_job_status(job))
            data = json.loads(status.body)
            if data["status"] in {"succeeded", "failed", "cancelled"}:
                self.assertEqual(data["status"], "succeeded", data.get("error"))
                retry = self.api.api_start_csi_job(request, jobId=job)
                self.assertEqual(json.loads(retry.body)["result"]["runId"], data["result"]["runId"])
                return data["result"]
            time.sleep(.02)
        self.fail("CSI job timed out")

    def test_web_and_agent_compute_the_same_capture_with_distinct_storage(self):
        with Studio(self.root / "agent") as studio:
            model = example()
            project = studio.call("studio_create_project", dict(requestKey="new", model=model))
            pid = project["projectId"]
            identity = dict(projectId=pid, revision=1)
            check = studio.call("studio_validate", identity)
            receipt = studio.call("studio_start_csi", dict(**identity, requestKey="one", validationId=check["validationId"]))
            studio.jobs.queue.join()
            job = studio.call("studio_job_status", dict(projectId=pid, jobId=receipt["jobId"]))
            self.assertEqual(job["status"], "succeeded", job)
            stored = studio.call("studio_get_result", dict(projectId=pid, runId=job["runId"]))
            self.assertEqual(self.api.api_csi_history(UUID(pid)), [])
            req = compile_request(pid, Scene.model_validate(model))
            request = CsiCaptureRequest.model_validate(req.model_dump())
            web = self.run_async(request)
            self.assertNotIn("agentSource", web)
            self.assertNotEqual(web["runId"], stored["runId"])
            self.assertEqual(web["sceneId"], stored["sceneId"])
            metrics = web["links"][0]["metrics"]
            for field in ("totalRxPowerDbm", "firstArrivalDelayNs", "rmsDelaySpreadNs", "numPaths"):
                self.assertAlmostEqual(metrics[field], stored["links"][0][field], delta=1e-5)
            folder = self.web_root.resolve() / pid / web["runId"]
            other = self.root / "agent" / "runs" / pid / stored["runId"]
            with np.load(folder / "csi.npz") as a, np.load(other / "csi.npz") as b:
                for key in ("frequencies", "h_freq", "tau_geometric", "a"):
                    np.testing.assert_allclose(a[key], b[key], atol=1e-9, rtol=1e-5)
            self.assertEqual([r["runId"] for r in self.api.api_csi_history(UUID(pid))], [web["runId"]])
            self.assertFalse((self.root / "agent" / "runs" / pid / web["runId"]).exists())

    def test_web_trajectory_a3_survives_store_reopen_and_rejects_other_project(self):
        pid = uuid4()
        model = example()
        model["aps"].append(dict(id="ap2", eastM=20, northM=0, upM=1.5, powerDbm=20))
        req = compile_request(str(pid), Scene.model_validate(model)).model_dump()
        req.update(mode="trajectory", waypointFrame="ENU_m", timeSeconds=[0, .2, .4, .6, .8],
                   waypoints=[dict(x=x, y=0, z=1.5) for x in (2, 6, 12, 15, 18)])
        capture = self.run_async(CsiCaptureRequest.model_validate(req))
        rid = capture["runId"]
        self.assertEqual(capture["handover"]["handoverCount"], 1)
        event = capture["handover"]["events"][0]
        # At x=12 the advantage first reaches 20*log10(12/8) > 3 dB.
        # Dwell starts at .4 s. The first eligible sample for 160 ms is .6 s.
        self.assertEqual((event["fromTxId"], event["toTxId"], event["timeS"]), ("ap1", "ap2", .6))
        self.assertEqual((event["firstQualifiedStep"], event["firstQualifiedS"]), (2, .4))
        self.assertAlmostEqual(event["elapsedMs"], 200)
        with patch.object(self.api, "_csi_store", CsiRunStore(self.web_root.resolve())):
            replay = self.api.api_csi_handover(rid, HandoverConfig(timeToTriggerMs=320), projectId=pid)
            self.assertEqual([e.timeS for e in replay.events], [.8])
            self.assertAlmostEqual(replay.events[0].elapsedMs, 400)
            self.assertEqual(self.api.api_csi_history_detail(pid, rid)["run"]["handover"], capture["handover"])
            link = self.api.api_csi_preview(rid, "ap2", "ue1", sampleIndex=3, projectId=pid)
            self.assertEqual(link["metrics"]["numPaths"], 1)
            with self.assertRaises(self.api.HTTPException) as caught:
                self.api.api_csi_history_detail(uuid4(), rid)
            self.assertEqual(caught.exception.status_code, 404)
