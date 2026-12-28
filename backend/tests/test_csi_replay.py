"""Exercise the extracted replay entry point without a running Studio service."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

import numpy as np

from backend.csi_replay import _verify_files
from backend.csi_runs import CsiRunRequest, _sha256, _trace_batched, solve_csi_run
from backend.csi_store import CsiRefinementRequest, CsiRunStore
from backend.models import HandoverConfig


def _point(x, y, z=0):
    return {"x": x, "y": y, "z": z}


def _device(ident, x, y=0):
    return {"id": ident, "enu": _point(x, y), "height": 2.5, "antennaArraySize": [1, 1]}


class TestReplayIntegrity(unittest.TestCase):
    def test_checksums_detect_changed_meshes(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            mesh = folder / "ground.ply"
            mesh.write_bytes(b"archived mesh")
            files = {mesh.name: _sha256(mesh)}
            _verify_files(folder, files)
            mesh.write_bytes(b"edited mesh")
            with self.assertRaisesRegex(ValueError, "checksum differs: ground.ply"):
                _verify_files(folder, files)


@unittest.skipUnless(os.getenv("SRTS_TEST_RT"), "requires an initialized Mitsuba runtime")
class TestOfflineCsiReplay(unittest.TestCase):
    def test_static_display_model_independent_of_physical_request_and_channel(self):
        from backend import main
        from backend.csi_store import CsiCaptureRequest
        from backend.tests.test_csi_appearance import visual_data

        project = uuid4()
        config = dict(
            projectId=project, mode="static", freqGhz=3.5, numSubcarriers=8, maxDepth=0,
            txs=[_device("ap", -5)], rxs=[_device("ue", 5)],
            buildings=[{"id": "street", "category": "infrastructure", "rfRole": "visual",
                        "height": 0, "enuPoints": [_point(0, 0)]}],
            options={"txPattern": "iso", "pathSamplesPerSource": 10000},
        )
        visual = visual_data()
        with TemporaryDirectory() as tmp, patch.object(main, "_csi_store", CsiRunStore(Path(tmp))):
            records = []
            for model, mode in ((None, "geometry"), (visual, "model"), ({**visual, "glb": "broken"}, "unavailable")):
                run = main.api_csi_run(CsiCaptureRequest(**config, sceneVisual=model))
                record = main._csi_store.get(project, run["runId"])
                snapshot = record.detail()["snapshot"]
                self.assertEqual(snapshot["appearance"], mode)
                self.assertEqual(snapshot.get("visual"), visual if mode == "model" else None)
                records.append(record)
            self.assertEqual(len({r.summary["sceneId"] for r in records}), 1)
            self.assertEqual(len({_sha256(r.directory / "request.json") for r in records}), 1)
            with np.load(records[0].directory / "csi.npz") as original:
                self.assertTrue(original["valid_paths"].any())
                for record in records[1:]:
                    with np.load(record.directory / "csi.npz") as other:
                        self.assertEqual(original.files, other.files)
                        for key in original.files:
                            np.testing.assert_array_equal(original[key], other[key], err_msg=key)

    def test_queued_refinement_retraces_once_and_keeps_parent_bytes(self):
        from fastapi import HTTPException
        from backend import main
        from backend.csi_store import CsiCaptureRequest
        from backend.csi_appearance import VISUAL_FILE
        from backend.tests.test_csi_appearance import visual_data

        project_id = uuid4()
        visual = visual_data()
        req = CsiCaptureRequest(
            projectId=project_id, mode="trajectory", freqGhz=3.5, numSubcarriers=8,
            txs=[_device("ap1", -5), _device("ap2", 5)], rxs=[_device("ue", -4)],
            buildings=[{"id": "street", "category": "infrastructure", "rfRole": "visual",
                        "height": 0, "enuPoints": [_point(0, 0)]}], sceneVisual=visual,
            maxDepth=0, options={"txPattern": "iso", "pathSamplesPerSource": 10000},
            waypoints=[_point(x, 1) for x in [-4, 3, 4]], timeSeconds=[0, 0.05, 0.10],
        )
        with TemporaryDirectory() as tmp, patch.object(main, "_csi_store", CsiRunStore(Path(tmp))):
            original = main.api_csi_run(req)
            ident = original["runId"]
            plan = CsiRefinementRequest(projectId=project_id, parentRunId=ident, centerSampleIndex=1,
                                        targetIntervalMs=25, sourceTimes=[.05, .075, .1])
            files = {p: _sha256(p) for p in Path(tmp).rglob("*") if p.is_file()}
            with self.assertRaises(HTTPException) as missing:
                main.api_start_csi_refinement(plan.model_copy(update={"projectId": uuid4()}))
            self.assertEqual(missing.exception.status_code, 404)
            job_id = uuid4()
            with patch("backend.csi_runs._trace_batched", wraps=_trace_batched) as trace:
                for _ in range(2):
                    response = main.api_start_csi_refinement(plan, job_id)
                    self.assertEqual(json.loads(response.body)["jobId"], str(job_id))
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline:
                    job = main._simulation_jobs.get(str(job_id))
                    if job["status"] in ("succeeded", "failed", "cancelled"):
                        break
                    time.sleep(0.05)
                self.assertEqual(job["status"], "succeeded", job.get("error"))
                trace.assert_called_once()
            self.assertEqual(files, {p: _sha256(p) for p in files})
            run = job["result"]
            self.assertNotEqual(run["runId"], ident)
            self.assertEqual(original["handover"].servingTxIds, ["ap1"] * 3)
            self.assertEqual(run["handover"].servingTxIds, ["ap2"] * 3)
            store = CsiRunStore(Path(tmp))
            child = store.get(project_id, run["runId"])
            self.assertEqual(len(store.list(project_id)), 2)
            self.assertEqual(store.list(project_id)[0]["refinement"]["parentRunId"], ident)
            self.assertEqual(child.summary["refinement"]["localCenterIndex"], 0)
            for stored in [store.get(project_id, ident), child]:
                view = stored.detail()
                self.assertEqual(view["snapshot"]["appearance"], "model")
                self.assertEqual(view["snapshot"]["visual"], visual)
                self.assertIn(VISUAL_FILE, stored.index["files"])
                self.assertNotIn("sceneVisual", json.loads((stored.directory / "request.json").read_bytes()))
                portable = Path(tmp) / (stored.summary["runId"] + ".zip")
                stored.write_export(portable, None)
                with zipfile.ZipFile(portable) as archive:
                    self.assertNotIn(VISUAL_FILE, archive.namelist())
                    self.assertNotIn("sceneVisual", json.loads(archive.read("manifest.json"))["settings"])
            self.assertEqual(_sha256(child.directory / VISUAL_FILE),
                             _sha256(store.get(project_id, ident).directory / VISUAL_FILE))
            self.assertEqual(json.loads((child.directory / "manifest.json").read_bytes())["refinement"],
                             child.summary["refinement"])
            with np.load(child.directory / "csi.npz") as data:
                np.testing.assert_allclose(data["time_seconds"], [0, .025, .05])
                np.testing.assert_allclose(data["rx_positions"][:, 0, 0], [3, 3.5, 4])
                np.testing.assert_allclose(data["rx_velocities"][:, 0, 0], [20, 20, 20])
                self.assertEqual(data["h_freq"].shape, (3, 1, 1, 2, 1, 8))

            def digests():
                return {p: _sha256(p) for p in Path(tmp).rglob("*") if p.is_file()}

            before = digests()
            with patch("backend.csi_runs._trace_batched", side_effect=AssertionError("unexpected trace")), \
                    patch("backend.csi_store.ArchivedCsiRun.detail", side_effect=AssertionError("loaded GLB")):
                result = main.api_csi_handover_window(project_id, run["runId"], HandoverConfig())
            self.assertEqual(digests(), before)
            self.assertEqual(result["parentRunId"], ident)
            self.assertEqual(result["full"]["firstTxId"], "ap1")
            self.assertEqual(result["local"]["firstTxId"], "ap2")
            self.assertEqual(len(result["shared"]), 2)
            for scope, key, status in ((uuid4(), run["runId"], 404), (project_id, ident, 400)):
                with self.assertRaises(HTTPException) as bad:
                    main.api_csi_handover_window(scope, key, HandoverConfig())
                self.assertEqual(bad.exception.status_code, status)
            # A comparison cannot trust a modified parent. The child remains readable.
            (store.get(project_id, ident).directory / "summary.json").write_text("{}")
            with self.assertRaises(HTTPException) as corrupt:
                main.api_csi_handover_window(project_id, run["runId"], HandoverConfig())
            self.assertEqual(corrupt.exception.status_code, 409)
            self.assertEqual(child.summary["runId"], run["runId"])

    def test_preview_sidecar_is_local_only_in_new_replay_bundles(self):
        from backend import main

        req = CsiRunRequest(mode="static", freqGhz=3.5, numSubcarriers=8, txs=[_device("ap", -5)],
                            rxs=[_device("ue", 5)], buildings=[], maxDepth=0)
        with TemporaryDirectory() as tmp, patch("backend.csi_runs.MAX_PATHS", 0):
            run = solve_csi_run(req)
            self.addCleanup(run.directory.cleanup)
            self.assertTrue((Path(run.directory.name) / "extra-paths.zip").is_file())
            dest = Path(tmp) / "replay.zip"
            run.write_export(dest, None)
            with zipfile.ZipFile(dest) as bundle:
                self.assertNotIn("extra-paths.zip", bundle.namelist())
                self.assertNotIn("extra-paths.zip", json.loads(bundle.read("manifest.json"))["files"])

    def test_a3_replay_uses_scoped_measurements_without_retracing_or_writing(self):
        from fastapi import HTTPException
        from backend import main

        project_id = uuid4()
        config = dict(
            mode="trajectory", output="cir", txs=[_device("ap1", -5), _device("ap2", 5)],
            rxs=[_device("ue", -4)], buildings=[], freqGhz=3.5, maxDepth=0, numSubcarriers=8,
            options={"txPattern": "iso", "pathSamplesPerSource": 10000},
            waypoints=[_point(x, 1) for x in [-4, 3, 4]], timeSeconds=[0, 0.05, 0.10],
        )
        with TemporaryDirectory() as tmp, patch.object(main, "_csi_store", CsiRunStore(Path(tmp))):
            for project in [None, project_id]:
                run = main.api_csi_run(CsiRunRequest(**config, projectId=project))
                ident = run["runId"]
                if project is None:
                    self.addCleanup(main._csi_runs[ident].directory.cleanup)
                    self.addCleanup(main._csi_runs.pop, ident)
                self.assertEqual(run["handover"].servingTxIds, ["ap1"] * 3)
                self.assertEqual(run.get("trajectoryContext", {}).get("maxDepth"), 0)
                self.assertEqual(run["trajectoryContext"]["options"]["txPattern"], "iso")
                self.assertEqual(run["trajectoryContext"]["rxArray"], [1, 1])
                self.assertEqual(run["handover"].associationVersion, 3)
                files = {p: _sha256(p) for p in Path(tmp).rglob("*") if p.is_file()}
                with patch("backend.csi_runs._trace_batched", side_effect=AssertionError("retrace")):
                    fast = main.api_csi_handover(ident, HandoverConfig(timeToTriggerMs=0), project)
                    self.assertEqual(fast.servingTxIds, ["ap1", "ap2", "ap2"])
                    self.assertEqual(fast.events[0].timeS, 0.05)
                    with self.assertRaises(HTTPException) as missing:
                        main.api_csi_handover(ident, HandoverConfig(), uuid4())
                    self.assertEqual(missing.exception.status_code, 404)
                    self.assertEqual(main.api_csi_handover(ident, HandoverConfig(), project), run["handover"])
                self.assertEqual(files, {p: _sha256(p) for p in Path(tmp).rglob("*") if p.is_file()})

    def test_csi_export_velocity_matches_sample_times_and_terrain_positions(self):
        from backend import main  # Initializes the selected real solver.

        req = CsiRunRequest(
            mode="trajectory", output="cir", txs=[_device("ap", -5)],
            rxs=[{**_device("ue", 0, 1), "heightReference": "ground", "height": 1.5}],
            buildings=[{
                "id": "slope", "kind": "mesh", "category": "terrain", "rfRole": "ground",
                "height": 0, "enuPoints": [], "mesh": {
                    "vertices": [0, 0, 0, 10, 0, 10, 10, 2, 10, 0, 2, 0],
                    "triangles": [0, 1, 2, 0, 2, 3],
                },
            }],
            freqGhz=3.5, maxDepth=0, numSubcarriers=8, speedKmh=3.6,
            waypoints=[_point(0, 1), _point(10, 1)], timeSeconds=[0, 20],
        )
        for timing, duration, component in (
            ({"timeSeconds": [0, 20]}, 20, 0.5),
            ({"deriveTimeFromSpeed": True, "timeSeconds": []}, 14.1421356237, 0.707106781187),
        ):
            with self.subTest(timing=timing):
                request = CsiRunRequest.model_validate({**req.model_dump(), **timing})
                summary = main.api_csi_run(request)
                run = main._csi_runs.pop(summary["runId"])
                self.addCleanup(run.directory.cleanup)
                self.assertEqual(summary["rxPositions"], [[[0, 1, 1.5]], [[10, 1, 11.5]]])
                np.testing.assert_allclose(summary["timeSeconds"], [0, duration], rtol=1e-9)
                with np.load(Path(run.directory.name) / "csi.npz") as archive:
                    np.testing.assert_array_equal(archive["time_seconds"], summary["timeSeconds"])
                    np.testing.assert_allclose(archive["rx_velocities"][:, 0], [[component, 0, component]] * 2, rtol=1e-9)

        impossible = req.model_copy(update={"timeSeconds": [0, 1e-300]})
        with patch("backend.csi_runs.build_scene", side_effect=AssertionError("Scene loaded")):
            with self.assertRaisesRegex(ValueError, "velocity is outside"):
                solve_csi_run(impossible)

    def test_static_and_multi_ap_trajectory_replay(self):
        from backend import main  # Initializes the selected real solver.

        tree = {
            "id": "tree", "category": "terrain", "rfRole": "foliage", "height": 0, "enuPoints": [],
            "baseZ": 1,
            "foliage": {"center": _point(0, 0, 1.5), "radii": _point(2, 1, 1), "attenuationDbPerM": 3},
        }
        wall = {
            "id": "partition", "category": "building", "kind": "wall", "height": 4,
            "enuPoints": [_point(0, -15), _point(0, 15)],
        }
        base = {
            "mode": "static", "txs": [_device("ap1", -7)], "rxs": [_device("ue", 5)],
            "freqGhz": 3.5, "numSubcarriers": 16, "normalizeDelays": False, "maxDepth": 0,
            "options": {"txPattern": "iso", "specularReflection": False,
                        "pathSamplesPerSource": 10_000, "pathSeed": 13},
        }
        trajectory = {
            **base, "mode": "trajectory", "output": "cir", "normalizeDelays": True,
            "txs": [*base["txs"], _device("ap2", 12, 3)], "speedKmh": 3.6, "waypointFrame": "ENU_m",
            "waypoints": [_point(5, 0, 5.5 + 0.5 * i) for i in range(7)],
            "deriveTimeFromSpeed": True, "buildings": [tree],
        }
        material = {"id": "itu_concrete", "relativePermittivity": 5.0, "conductivity": 0.1}
        reflected = {
            **base, "maxDepth": 1, "buildings": [tree], "materials": [material],
            "options": {**base["options"], "specularReflection": True},
        }
        for name, config, expect_paths in (
            ("foliage-and-reflection", reflected, True),
            ("blocked", {**base, "buildings": [wall]}, False),
            ("trajectory", trajectory, True),
        ):
            with self.subTest(case=name), TemporaryDirectory() as folder:
                self._check_replay(Path(folder), config, expect_paths, main.health()["variant"])

    def _check_replay(self, folder, config, expect_paths, variant):
        project_id = uuid4()
        store = CsiRunStore(folder / "runs")
        request = CsiRunRequest(**config, projectId=project_id)
        bundle = folder / "download.zip"
        with patch("backend.csi_runs._trace_batched", wraps=_trace_batched) as trace:
            run = solve_csi_run(request, staging_parent=store.prepare(project_id))
            store.publish(project_id, run)
            reopened_store = CsiRunStore(store.root)
            archived = reopened_store.get(project_id, run.summary["runId"])
            self.assertEqual(archived.preview(0, "ap1", "ue")["magnitudeDb"],
                             run.preview(0, "ap1", "ue")["magnitudeDb"])
            archived.write_export(bundle, None)
            trace.assert_called_once()
        extraction = folder / "offline copy"
        with zipfile.ZipFile(bundle) as archive:
            archive.extractall(extraction)
        manifest = json.loads((extraction / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["sceneId"], run.summary["sceneId"])
        original = extraction / "csi.npz"
        self.assertEqual(_sha256(original), manifest["files"]["csi.npz"])
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve().parents[1] / "csi_replay.py"),
             str(extraction)], cwd=extraction,
            env={**os.environ, "SRTS_MITSUBA_VARIANT": variant},
            capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(_sha256(original), manifest["files"]["csi.npz"])
        with np.load(original) as a, np.load(extraction / "csi-replay.npz") as b:
            self.assertEqual(set(a.files), set(b.files))
            for field in ("tx_ids", "rx_ids", "tx_positions", "rx_positions", "rx_velocities",
                          "time_seconds", "frequencies"):
                np.testing.assert_array_equal(a[field], b[field])
            self.assertEqual(bool(a["valid_paths"].any()), expect_paths)
            if request.mode == "trajectory":
                self.assertEqual(b["time_seconds"].tolist(), [0.5 * i for i in range(7)])
                self.assertEqual(b["rx_positions"][:, 0, 2].tolist(), [5.5 + 0.5 * i for i in range(7)])
                np.testing.assert_allclose(b["rx_velocities"][:, 0], [[0, 0, 1]] * 7)
            if request.output == "cir_cfr":
                np.testing.assert_allclose(a["h_freq"], b["h_freq"], rtol=2e-5, atol=1e-10)
                if not expect_paths:
                    self.assertFalse(b["h_freq"].any())
            self._check_paths(a, b)

    def _check_paths(self, a, b):
        a_valid, b_valid = a["valid_paths"], b["valid_paths"]
        self.assertEqual(a_valid.shape, b_valid.shape)
        self.assertEqual(a["a"].shape, b["a"].shape)
        for time, rx, tx in np.ndindex(a_valid.shape[:-1]):
            delays, coeffs = [], []
            for archive, valid in ((a, a_valid), (b, b_valid)):
                mask = valid[time, rx, tx]
                delay = archive["tau_geometric"][time, rx, tx, mask]
                order = np.argsort(delay)
                delays.append(delay[order])
                coeffs.append(archive["a"][time, rx, :, tx][..., mask][..., order])
            np.testing.assert_allclose(*delays, rtol=2e-5, atol=1e-12)
            np.testing.assert_allclose(*coeffs, rtol=2e-5, atol=1e-10)
