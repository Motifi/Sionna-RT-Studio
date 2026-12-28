"""Exercise the same runtime, job queue, archive and complex tensors as Studio."""
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np

from backend.csi_service import capture_archived_csi
from backend.studio_agent.contract import AgentError
from backend.studio_agent.service import Studio
from backend.tests.test_studio_agent import example


@unittest.skipUnless(os.getenv("SRTS_TEST_RT") == "1", "Set SRTS_TEST_RT=1 for the real Sionna RT engine")
class RealStaticTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "isolated"
        self.open()
        self.pid = self.call("create_project", requestKey="project", model=example())["projectId"]

    def open(self):
        self.studio = Studio(self.directory)
        self.addCleanup(self.studio.close)

    def call(self, name, **arguments):
        return self.studio.call("studio_" + name, arguments)

    def error(self, code, name, **arguments):
        with self.assertRaises(AgentError) as caught:
            self.call(name, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return caught.exception

    def start(self, revision=1, key="first"):
        snapshot = dict(projectId=self.pid, revision=revision)
        check = self.call("validate", **snapshot)
        return {**snapshot, "validationId": check["validationId"], "requestKey": key}

    def wait(self, job, status="succeeded"):
        deadline = time.monotonic() + 100
        while time.monotonic() < deadline:
            last = self.call("job_status", projectId=self.pid, jobId=job["jobId"])
            if last["status"] in {"succeeded", "interrupted", "cancelled", "failed"}:
                self.assertEqual(last["status"], status, last)
                return last
            time.sleep(.02)
        self.fail("Static example timed out")

    def trace(self, **options):
        return self.wait(self.call("start_csi", **self.start(**options)))

    def test_reference_link_blockage_ownership_edits_and_restart(self):
        pid = self.pid
        other = self.call("create_project", requestKey="second", model=example())["projectId"]
        check = self.call("validate", projectId=pid, revision=1)
        self.assertEqual(check["resolvedPositionsM"], {"ap1": [0, 0, 1.5], "ue1": [10, 0, 1.5]})
        self.assertEqual((check["links"], check["subcarrierSpacingHz"], check["cfrBytes"]), (1, 30000, 512))
        first = self.start()
        self.error("VALIDATION_MISMATCH", "start_csi", **{**first, "validationId": "0" * 64})
        self.error("VALIDATION_MISMATCH", "start_csi", **{**first, "projectId": other})
        self.assertEqual(self.call("get_project", projectId=pid)["recentJobs"], [])
        job = self.call("start_csi", **first)
        self.assertEqual(job["jobId"], self.call("start_csi", **first)["jobId"])
        data = example()
        data["blocks"][0]["northM"] = 0
        self.call("update_project", projectId=pid, expectedRevision=1, model=data)
        self.error("STALE_REVISION", "start_csi", **{**first, "requestKey": "late"})
        self.error("STALE_REVISION", "validate", projectId=pid, revision=1)
        self.error("REQUEST_CONFLICT", "start_csi", **self.start(revision=2))
        for name in ("job_status", "cancel_job"):
            self.error("NOT_FOUND", name, projectId=other, jobId=job["jobId"])
        job = self.wait(job)
        run = dict(projectId=pid, runId=job["runId"])
        link = dict(**run, apId="ap1", ueId="ue1")
        self.error("NOT_FOUND", "get_result", projectId=other, runId=run["runId"])
        self.error("LINK_NOT_FOUND", "get_link", **{**link, "apId": "ap2"})
        result = self.call("get_result", **run)
        self.assertEqual((result["revision"], result["sceneId"]), (1, check["sceneId"]))
        direct = result["links"][0]
        self.assertEqual((direct["state"], direct["numPaths"]), ("LOS", 1))
        c = 299_792_458
        theoretical = 20 - 20 * math.log10(4 * math.pi * 10 * 3.5e9 / c)
        self.assertAlmostEqual(direct["totalRxPowerDbm"], theoretical, delta=.01)
        self.assertAlmostEqual(direct["firstArrivalDelayNs"], 10 / c * 1e9, delta=.001)
        path = self.call("get_link", **link)["paths"][0]
        self.assertEqual((path["powerRank"], path["distanceM"]), (1, 10))
        self.assertAlmostEqual(path["receivedPowerDbm"], theoretical, delta=.01)
        self.error("OUT_OF_RANGE", "get_link", **link, offset=2)
        for arg in ({"rxPort": 1}, {"txPort": 1}, {"offset": 64}):
            self.error("OUT_OF_RANGE", "get_cfr", **link, **arg)
        page = self.call("get_cfr", **link, limit=64)
        self.assertEqual((page["state"], page["numPaths"]), ("LOS", 1))
        h = np.array([complex(*v) for v in page["hFreqRealImag"]])
        self.assertEqual(page["frequencyOffsetsHz"], [30_000 * f for f in range(-32, 32)])
        self.assertAlmostEqual(20 + 20 * math.log10(abs(h[32])), theoretical, delta=.01)
        np.testing.assert_allclose(h / h[32], np.exp(-2j * math.pi * np.arange(-32, 32) * 30_000 * 10 / c),
                                   rtol=1e-5)
        self.assertIsNone(page["nextOffset"])
        blocked = self.trace(revision=2, key="blocked")
        target = {**link, "runId": blocked["runId"]}
        hidden = self.call("get_link", **target)
        self.assertEqual(hidden["paths"], [])
        self.assertEqual(hidden["metrics"]["state"], "NO_PATH")
        for k in ("totalRxPowerDbm", "firstArrivalDelayNs", "rmsDelaySpreadNs", "strongestPathPowerDbm"):
            self.assertIsNone(hidden["metrics"][k])
        zero = self.call("get_cfr", **target, limit=64)
        self.assertEqual((zero["state"], zero["numPaths"]), ("NO_PATH", 0))
        self.assertEqual(zero["hFreqRealImag"], [[0, 0]] * 64)
        self.studio.close()
        self.open()
        self.assertEqual(self.call("start_csi", **first)["runId"], job["runId"])
        self.assertEqual(self.call("get_result", **run), result)
        self.assertEqual(len(list((self.directory / "runs" / pid).iterdir())), 2)
        self.assertEqual(self.call("get_project", projectId=pid, revision=1)["recentJobs"][0]["runId"], job["runId"])
        for revision, expected in ((1, job), (2, blocked)):
            exported = self.call("export_project", projectId=pid, revision=revision)
            self.assertEqual(exported["recentRunIds"], [expected["runId"]])
            self.assertEqual(exported["historyRelativePath"], "runs")

    def test_multi_ap_multi_ue_complex_values_match_each_port_of_saved_npz(self):
        model = example()
        model["radio"].update(normalizeDelays=True, txArray=[2, 1], rxArray=[1, 2],
                              subcarrierSpacingKhz=15, numSubcarriers=65)
        model["aps"].append(dict(id="ap2", eastM=-3, northM=2, upM=3, powerDbm=11, azimuthDeg=75))
        model["ues"].append(dict(id="ue2", eastM=3, northM=-6, upM=2))
        self.call("update_project", projectId=self.pid, expectedRevision=1, model=model)
        job = self.trace(revision=2)
        ref = dict(projectId=self.pid, runId=job["runId"])
        result = self.call("get_result", **ref)
        self.assertEqual(result["cfrShape"], [1, 2, 2, 2, 2, 65])
        self.assertEqual(len(result["links"]), 4)
        directory = self.directory / "runs" / self.pid / job["runId"]
        with np.load(directory / "csi.npz", allow_pickle=False) as arrays:
            h = arrays["h_freq"]
            for tx, ap in enumerate(["ap1", "ap2"]):
                for rx, ue in enumerate(["ue1", "ue2"]):
                    args = dict(**ref, apId=ap, ueId=ue)
                    path = self.call("get_link", **args)
                    self.assertEqual(path["delayReference"], "absolute")
                    self.assertGreater(path["paths"][0]["delayNs"], 0)
                    for tp in (0, 1):
                        for rp in (0, 1):
                            channels = dict(**args, txPort=tp, rxPort=rp, limit=64)
                            a = self.call("get_cfr", **channels)
                            b = self.call("get_cfr", **channels, offset=a["nextOffset"])
                            self.assertEqual(a["delayReference"], "first_arrival_per_link")
                            self.assertEqual(b["offset"], 64)
                            self.assertIsNone(b["nextOffset"])
                            self.assertEqual(len(b["hFreqRealImag"]), 1)
                            actual = [complex(*z) for z in a["hFreqRealImag"] + b["hFreqRealImag"]]
                            np.testing.assert_array_equal(actual, h[0, rx, rp, tx, tp, :])
                            np.testing.assert_allclose(actual, actual[32], atol=1e-9)

    def test_fallback_material_and_generated_wall_are_not_accepted(self):
        model = example()
        model["blocks"][0]["material"] = "itu_brick"
        model["radio"]["carrierFrequencyGhz"] = 60
        self.call("update_project", projectId=self.pid, expectedRevision=1, model=model)
        err = self.error("INVALID_SCENE", "validate", projectId=self.pid, revision=2)
        self.assertIn("itu_brick", str(err.issues))
        self.assertEqual(err.issues[0]["field"], "/model/blocks/0/material")
        model.update(blocks=[], template=dict(id="office", name="Office", east=5, north=0,
                     length=30, width=20, height=12, floors=3, layout="office"))
        model["radio"].update(carrierFrequencyGhz=3.5, maxDepth=1)
        model["aps"][0].update(eastM=-10, northM=-10, upM=2)
        self.call("update_project", projectId=self.pid, expectedRevision=2, model=model)
        err = self.error("INVALID_SCENE", "validate", projectId=self.pid, revision=3)
        self.assertIn("ap1", str(err.issues))
        self.assertEqual(err.issues[0]["field"], "/model/aps/0")
        model["aps"][0].update(eastM=0, northM=0, upM=1.5)
        self.call("update_project", projectId=self.pid, expectedRevision=3, model=model)
        run = self.trace(revision=4)
        args = dict(projectId=self.pid, runId=run["runId"], apId="ap1", ueId="ue1")
        first = self.call("get_link", **args, limit=1)
        self.assertEqual(first["nextOffset"], 1)
        rest = self.call("get_link", **args, offset=1, limit=20)
        paths = first["paths"] + rest["paths"]
        self.assertEqual([p["powerRank"] for p in paths], list(range(1, len(paths) + 1)))
        self.assertEqual(len({p["pathId"] for p in paths}), len(paths))
        self.assertEqual(paths, sorted(paths, key=lambda p: -p["receivedPowerDbm"]))
        self.assertTrue(any(p["order"] > 0 for p in paths))

    def test_queue_pressure_cancel_and_graceful_drain(self):
        entered, release = Event(), Event()
        def paused(store, req, context, **kwargs):
            entered.set()
            if not release.wait(15):
                raise TimeoutError("test gate")
            return capture_archived_csi(store, req, context, **kwargs)

        with patch("backend.studio_agent.jobs.capture_archived_csi", side_effect=paused):
            active = self.call("start_csi", **self.start())
            try:
                self.assertTrue(entered.wait(5))
                jobs = [self.call("start_csi", **self.start(key=f"wait{i}")) for i in range(5)]
                self.assertEqual([j["queuePosition"] for j in jobs[:4]], [1, 2, 3, 4])
                self.assertEqual(jobs[4]["errorCode"], "QUEUE_FULL")
                self.assertEqual(jobs[4]["status"], "failed")
                for j in jobs[:3]:
                    out = self.call("cancel_job", projectId=self.pid, jobId=j["jobId"])
                    self.assertEqual(out["status"], "cancelled")
                    self.assertIsNone(out["runId"])
                out = self.call("cancel_job", projectId=self.pid, jobId=active["jobId"])
                self.assertEqual(out["status"], "cancelling")
            finally:
                release.set()
            self.studio.close()  # simulate normal EOF during a solve
        self.open()
        self.wait(active, "cancelled")
        last = self.wait(jobs[3])
        self.assertEqual(self.call("cancel_job", projectId=self.pid, jobId=last["jobId"])["status"], "succeeded")
        self.assertEqual(len(list((self.directory / "runs" / self.pid).iterdir())), 1)

    def pending(self, job):
        self.studio.close()
        db = sqlite3.connect(self.directory / "metadata.sqlite3")
        try:
            with db:
                db.execute("UPDATE jobs SET state='pending',run=NULL WHERE job=?", (job["jobId"],))
                db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,'pending',NULL,NULL)",
                           (str(uuid4()), self.pid, 1, job["validationId"], "missing", job["submittedAtUtc"]))
        finally:
            db.close()
        self.open()

    def test_reconcile_lost_receipt_and_do_not_resubmit_an_unknown_job(self):
        job = self.trace()
        self.pending(job)
        self.assertEqual(self.wait(job)["runId"], job["runId"])
        other = self.call("start_csi", **self.start(key="missing"))
        self.assertEqual((other["status"], other["runId"]), ("interrupted", None))
        self.assertEqual(other["errorCode"], "STATUS_UNCONFIRMED")

    def test_damaged_archive_is_not_served_or_promoted_during_recovery(self):
        job = self.trace()
        folder = self.directory / "runs" / self.pid / job["runId"]
        run = dict(projectId=self.pid, runId=job["runId"])
        link = dict(**run, apId="ap1", ueId="ue1")
        for artifact, name, args in (("csi.npz", "get_cfr", link), ("manifest.json", "get_cfr", link),
                                    ("preview.zip", "get_link", link), ("summary.json", "get_result", run)):
            file = folder / artifact
            file.write_bytes(file.read_bytes() + b" ")
            self.error("ARCHIVE_INVALID", name, **args)
        self.pending(job)
        self.wait(job, "interrupted")

    def test_conflicting_nested_identity_and_replay_proofs_remain_unconfirmed(self):
        """Faults on separate copies of one private, real trace, even with recalculated checksums."""
        from backend.studio_agent.results import review_document

        job = self.trace()
        self.call("export_project", projectId=self.pid, revision=1)
        self.studio.close()
        scope = dict(projectId=self.pid, runId=job["runId"])

        def write(target, data):
            raw = json.dumps(data).encode()
            target.write_bytes(raw)
            return sha256(raw).hexdigest()

        def hashes(folder):
            return {p.relative_to(folder): sha256(p.read_bytes()).hexdigest()
                    for p in folder.rglob("*") if p.is_file()}

        for case in ("foreign-owner", "different-settings", "shadow", "missing-replay", "different-runtime"):
            with self.subTest(case=case):
                copy = self.directory.with_name(case)
                shutil.copytree(self.directory, copy)
                folder = copy / "runs" / self.pid / job["runId"]
                index, manifest, summary = (json.loads((folder / name).read_bytes())
                                            for name in ("index.json", "manifest.json", "summary.json"))
                if case == "foreign-owner":
                    manifest["settings"]["projectId"] = str(uuid4())
                elif case == "different-settings":
                    manifest["settings"]["freqGhz"] = 28
                elif case == "shadow":
                    index["files"]["csi.npz"] = manifest["files"]["csi.npz"]
                    manifest["files"]["csi.npz"] = "0" * 64
                elif case == "missing-replay":
                    (folder / "backend/solver.py").rename(copy / "saved-solver.py")
                    manifest["files"].pop("backend/solver.py")
                else:
                    summary["solverRuntime"]["variant"] = "other"
                    manifest["solverRuntime"] = summary["solverRuntime"]
                    index["files"]["summary.json"] = write(folder / "summary.json", summary)
                index["files"]["manifest.json"] = write(folder / "manifest.json", manifest)
                write(folder / "index.json", index)
                before = hashes(folder)
                review = "accepted"
                try:
                    review_document(copy, scope)
                except AgentError as exc:
                    review = exc.code
                with Studio(copy) as source:
                    with self.assertRaises(AgentError) as raised:
                        source.call("studio_get_result", scope)
                    self.assertEqual(raised.exception.code, "ARCHIVE_INVALID")
                db = sqlite3.connect(copy / "metadata.sqlite3")
                try:
                    with db:
                        db.execute("UPDATE jobs SET state='pending',run=NULL WHERE job=?", (job["jobId"],))
                finally:
                    db.close()
                for _ in range(2):
                    with Studio(copy) as host:
                        status = host.call("studio_job_status", dict(projectId=self.pid, jobId=job["jobId"]))
                    self.assertEqual(hashes(folder), before)
                    self.assertEqual((review, status["status"], status["errorCode"], status["runId"]),
                                     ("ARCHIVE_INVALID", "interrupted", "STATUS_UNCONFIRMED", None))

    def test_broken_index_never_crashes_healthy_project_reads(self):
        job = self.trace()
        target = self.directory / "runs" / self.pid / job["runId"] / "index.json"
        target.write_text(json.dumps([]))
        self.error("ARCHIVE_INVALID", "get_result", projectId=self.pid, runId=job["runId"])
        self.pending(job)
        self.wait(job, "interrupted")
        self.assertEqual(self.call("get_project", projectId=self.pid)["revision"], 1)

    def test_partial_commit_with_healthy_summary_but_corrupt_npz_is_not_confirmed(self):
        job = self.trace()
        target = self.directory / "runs" / self.pid / job["runId"] / "csi.npz"
        target.write_bytes(b"broken temporary tensor")
        self.pending(job)
        self.wait(job, "interrupted")

    def test_review_uses_exact_export_and_can_run_while_writer_is_open(self):
        from backend.studio_agent.results import review_document
        job = self.trace()
        args = dict(projectId=self.pid, runId=job["runId"])
        with self.assertRaises(AgentError) as caught:
            review_document(self.directory, args)
        self.assertEqual(caught.exception.code, "EXPORT_REQUIRED")
        receipt = self.call("export_project", projectId=self.pid, revision=1)
        exported = self.directory / receipt["relativePath"]
        self.call("update_project", projectId=self.pid, expectedRevision=1, model={**example(), "blocks": []})
        self.call("export_project", projectId=self.pid, revision=2)
        self.assertEqual(review_document(self.directory, args), json.loads(exported.read_bytes()))
        with self.assertRaises(AgentError) as caught:
            review_document(self.directory, {**args, "projectId": str(uuid4())})
        self.assertEqual(caught.exception.code, "NOT_FOUND")
        exported.write_text("{}")
        with self.assertRaises(AgentError) as caught:
            review_document(self.directory, args)
        self.assertEqual(caught.exception.code, "EXPORT_CONFLICT")
