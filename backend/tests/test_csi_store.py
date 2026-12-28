"""Project history stays readable through restart and interrupted publication."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
import errno
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

import numpy as np

from backend.archive_fs import Stage
from backend.csi_runs import CsiRun, _Link, _write_json, _write_additional_paths
from backend.csi_store import CsiArchiveMismatch, CsiRunStore, csi_runs_dir
from backend.simulation_jobs import SimulationCancelled
from backend.models import PropagationPath
from backend.solver import MAX_PATHS, _channel_metrics


class TestCsiStore(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.store = CsiRunStore(self.root)
        self.project = uuid4()

    def stage(self, index):
        directory = Stage(self.store.project(self.project, create=True))
        self.addCleanup(directory.cleanup)
        staged = Path(directory.name)
        np.savez_compressed(staged / "csi.npz", a=np.asarray([index]))
        sha256 = hashlib.sha256((staged / "csi.npz").read_bytes()).hexdigest()
        request = {"projectId": str(self.project), "buildings": [], "anchor": None, "txs": [{"id": "tx"}],
                   "rxs": [{"id": "rx"}], "materials": []}
        _write_json(staged / "request.json", request)
        summary = {
            "projectId": str(self.project), "runId": uuid4().hex, "mode": "static", "output": "cir",
            "sceneId": "scene", "createdAtUtc": f"2026-11-12T12:00:0{index}+00:00",
            "txIds": ["tx"], "rxIds": ["rx"], "timeSeconds": [0.0], "uncompressedBytes": 4,
        }
        manifest = {**summary, "settings": {"projectId": str(self.project)}, "files": {"csi.npz": sha256,
                    "request.json": hashlib.sha256((staged / "request.json").read_bytes()).hexdigest()},
                    "fronthaulMbpsByTxId": {"tx": 4.0}}
        run = CsiRun(directory, summary, manifest, [[_Link([], _channel_metrics([]))]],
                     np.asarray([1.0]), np.asarray([[[[float(index)]]]]))
        return run

    def test_parent_segments_in_config_survive_publish_restart_and_retry(self):
        # Browser deployments often start from .../work and store runs in a sibling.
        work = self.root / "work"
        work.mkdir()
        canonical = self.root / "trial-runs"
        with chdir(work):
            for index, spelling in enumerate((work / ".." / "trial-runs", Path("../trial-runs"), canonical)):
                with self.subTest(spelling=spelling), patch.dict(os.environ, SRTS_RUNS_DIR=str(spelling)):
                    self.store = CsiRunStore(csi_runs_dir())
                    run = self.stage(index)
                    self.store.publish(self.project, run)
                    reopened = CsiRunStore(canonical)
                    self.assertEqual(len(reopened.list(self.project)), index + 1)
                    saved = reopened.get(self.project, run.summary["runId"])
                    self.assertEqual(saved.verified_summary()["projectId"], str(self.project))
                    self.assertFalse(any(saved.directory.parent.glob(".stage-*")))
                    self.assertIsNone(reopened.get(uuid4(), run.summary["runId"]))

    def test_foreign_or_inconsistent_stages_are_rejected_before_commit(self):
        previous = self.stage(0)
        self.store.publish(self.project, previous)
        other = uuid4()
        for fault in ("other_directory", "summary", "manifest", "manifest_run", "settings",
                      "request", "bad_id", "wrong_root", "prefix"):
            with self.subTest(fault=fault):
                run = self.stage(1)
                store, project = self.store, self.project
                if fault == "other_directory":
                    project = other
                    run.summary["projectId"] = run.manifest["projectId"] = str(other)
                elif fault == "summary":
                    run.summary["projectId"] = str(other)
                elif fault == "manifest":
                    run.manifest["projectId"] = str(other)
                elif fault == "manifest_run":
                    run.manifest["runId"] = uuid4().hex
                elif fault == "settings":
                    run.manifest["settings"]["projectId"] = str(other)
                elif fault == "request":
                    _write_json(Path(run.directory.name) / "request.json", {"projectId": str(other)})
                elif fault == "bad_id":
                    run.summary["runId"] = run.manifest["runId"] = "not-a-run"
                elif fault == "wrong_root":
                    store = CsiRunStore(self.root / "second-store")
                else:
                    run.directory.cleanup()
                    run.directory = TemporaryDirectory(dir=store.prepare(project), prefix="other-")
                    self.addCleanup(run.directory.cleanup)
                with self.assertRaises(CsiArchiveMismatch) as raised:
                    store.publish(project, run, before_publish=lambda: self.fail("committed an invalid stage"))
                wrong_location = fault in ("other_directory", "wrong_root", "prefix")
                self.assertEqual(raised.exception.code, "CSI_ARCHIVE_LOCATION" if wrong_location else "CSI_ARCHIVE_IDENTITY")
                self.assertTrue(Path(run.directory.name).exists())
                self.assertEqual(self.store.list(other), [])
                self.assertEqual([r["runId"] for r in self.store.list(self.project)], [previous.summary["runId"]])

    def test_configured_root_alias_can_be_reopened_using_the_physical_root(self):
        physical = self.root / "physical"
        (physical / "work").mkdir(parents=True)
        alias = self.root / "alias"
        try:
            alias.symlink_to(physical / "work", target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        self.store = CsiRunStore(alias / ".." / "runs")
        run = self.stage(1)
        self.store.publish(self.project, run)
        self.assertFalse((self.root / "runs").exists())
        self.assertIsNotNone(CsiRunStore(physical / "runs").get(self.project, run.summary["runId"]))

    def test_project_directory_alias_cannot_redirect_writes_to_another_project(self):
        destination = self.store.prepare(self.project)
        other = uuid4()
        try:
            (self.root / str(other)).symlink_to(destination, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(str(exc))
        with self.assertRaises(ValueError):
            self.store.prepare(other)
        self.assertEqual(list(destination.iterdir()), [])

    def test_cannot_open_another_projects_measurements_under_a_valid_local_index(self):
        for member in ("request.json", "summary.json"):
            with self.subTest(member=member):
                run = self.stage(1)
                self.store.publish(self.project, run)
                saved = self.store.get(self.project, run.summary["runId"])
                target = saved.directory / member
                _write_json(target, {**json.loads(target.read_bytes()), "projectId": str(uuid4())})
                with self.assertRaisesRegex(ValueError, "identity mismatch"):
                    saved.detail()

    def test_reopened_store_previews_and_downloads_oldest_result(self):
        traces = []
        for index in range(3):
            traces.append(self.stage(index))
            self.store.publish(self.project, traces[-1])
        first = traces[0]
        run_id = first.summary["runId"]
        restarted = CsiRunStore(self.root)
        self.assertEqual([entry["runId"] for entry in restarted.list(self.project)],
                         [run.summary["runId"] for run in reversed(traces)])
        record = restarted.get(self.project, run_id)
        self.assertIsNotNone(record)
        self.assertEqual(record.preview(0, "tx", "rx")["magnitudeDb"],
                         first.preview(0, "tx", "rx")["magnitudeDb"])
        self.assertEqual(record.detail()["snapshot"]["txs"], [{"id": "tx"}])
        self.assertEqual(record.detail()["fronthaulMbpsByTxId"], {"tx": 4.0})
        with self.assertRaisesRegex(ValueError, "not in the CSI run"):
            record.preview(0, "outside", "rx")
        for update, expected in ((None, 4.0), ({"tx": 19.0}, 19.0)):
            destination = self.root / f"export-{expected}.zip"
            record.write_export(destination, update)
            with self.assertRaises(FileExistsError):
                record.write_export(destination, update)
            with zipfile.ZipFile(destination) as archive:
                self.assertEqual(hashlib.sha256(archive.read("csi.npz")).hexdigest(),
                                 first.manifest["files"]["csi.npz"])
                self.assertEqual(json.loads(archive.read("manifest.json"))["fronthaulMbpsByTxId"],
                                 {"tx": expected})
        self.assertEqual(record.detail()["fronthaulMbpsByTxId"], {"tx": 4.0})
        other = uuid4()
        self.assertEqual(restarted.list(other), [])
        self.assertIsNone(restarted.get(other, run_id))
        self.assertIsNone(restarted.get(self.project, "../" + run_id))

    def test_full_paths_are_optional_and_survive_restart_without_changing_the_export(self):
        run = self.stage(1)
        count = MAX_PATHS + 5
        rays = [PropagationPath(
            id=f"path_{i}", points=[{"x": 0, "y": 0, "z": 0}, {"x": i, "y": 0, "z": 0}],
            type="NLOS", order=0, distance=i, pathLossDb=50 + i, receivedPowerDbm=-50 - i,
            delayNs=count - i, dopplerHz=-i,
        ) for i in range(count)]
        run.links = [[_Link(rays[:MAX_PATHS], _channel_metrics(rays))]]
        _write_additional_paths(Path(run.directory.name), [[(rays, 0.0)]])
        brief = run.preview(0, "tx", "rx")
        self.assertTrue(brief["morePathsAvailable"])
        self.assertEqual(len(brief["paths"]), MAX_PATHS)
        full = run.preview(0, "tx", "rx", all_paths=True)
        self.assertEqual(len(full["paths"]), count)
        self.assertEqual(len(brief["paths"]), MAX_PATHS)
        self.store.publish(self.project, run)
        record = CsiRunStore(self.root).get(self.project, run.summary["runId"])
        original_hashes = record.index["files"].copy()
        self.assertIn("extra-paths.zip", original_hashes)
        brief = record.preview(0, "tx", "rx")
        full = record.preview(0, "tx", "rx", all_paths=True)
        self.assertEqual(full["paths"], [ray.model_dump() for ray in rays])
        self.assertEqual(brief["paths"], full["paths"][:MAX_PATHS])
        self.assertEqual(brief["metrics"], full["metrics"])
        self.assertEqual(brief["metrics"]["firstArrivalDelayNs"], 1)
        self.assertFalse(full.get("morePathsAvailable"))
        for name, digest in original_hashes.items():
            self.assertEqual(hashlib.sha256((record.directory / name).read_bytes()).hexdigest(), digest)
        destination = self.root / "export.zip"
        record.write_export(destination, None)
        with zipfile.ZipFile(destination) as archive:
            self.assertEqual(set(archive.namelist()), {"manifest.json", "csi.npz", "request.json"})

    def test_legacy_or_small_previews_require_no_sidecar(self):
        run = self.stage(1)
        _write_additional_paths(Path(run.directory.name), [[([], 0.0)]])
        run.links[0][0].metrics.numPaths = 17  # legacy preview without a full path file
        self.store.publish(self.project, run)
        record = self.store.get(self.project, run.summary["runId"])
        self.assertNotIn("extra-paths.zip", record.index["files"])
        brief = record.preview(0, "tx", "rx")
        self.assertFalse(brief.get("morePathsAvailable"))
        self.assertEqual(record.preview(0, "tx", "rx", all_paths=True), brief)

    def test_cancellation_before_atomic_publish_retains_unpublished_files(self):
        old = self.stage(0)
        self.store.publish(self.project, old)
        cancelled = self.stage(1)
        run_id = cancelled.summary["runId"]

        def cancel_before_rename():
            self.assertIsNone(self.store.get(self.project, run_id))
            raise SimulationCancelled()

        with self.assertRaises(SimulationCancelled):
            self.store.publish(self.project, cancelled, before_publish=cancel_before_rename)
        self.assertTrue(Path(cancelled.directory.name).exists())
        self.assertIsNone(self.store.get(self.project, run_id))
        self.assertEqual([entry["runId"] for entry in self.store.list(self.project)],
                         [old.summary["runId"]])

    def test_legacy_trajectory_context_comes_from_the_archived_request_without_rewriting_it(self):
        old = self.stage(1)
        old.summary["mode"] = "trajectory"
        source = Path(old.directory.name) / "request.json"
        request = json.loads(source.read_bytes())
        request.update({"anchor": {"latitude": 12, "longitude": 23}, "maxDepth": 2,
                        "options": {"pathSeed": 17}, "combineMode": "sum",
                        "rxs": [{"id": "rx", "antennaArraySize": [1, 2]}]})
        _write_json(source, request)
        old.manifest["files"]["request.json"] = hashlib.sha256(source.read_bytes()).hexdigest()
        self.store.publish(self.project, old)
        archived = self.store.get(self.project, old.summary["runId"])
        view = archived.detail()["run"]
        self.assertEqual(view.get("trajectoryContext"), {
            "anchor": request["anchor"], "maxDepth": 2, "options": {"pathSeed": 17},
            "combineMode": "sum", "rxArray": [1, 2],
        })
        self.assertNotIn("trajectoryContext", archived.summary)
        self.assertNotIn("trajectoryContext", json.loads((archived.directory / "summary.json").read_bytes()))

    def test_partial_write_is_hidden_and_old_record_survives(self):
        old = self.stage(0)
        self.store.publish(self.project, old)
        broken = self.stage(1)
        old_id = old.summary["runId"]
        broken_id = broken.summary["runId"]

        def fail_rename(*_args):
            with ThreadPoolExecutor(max_workers=1) as readers:
                listed = readers.submit(self.store.list, self.project)
                self.assertEqual([entry["runId"] for entry in listed.result()], [old_id])
                found = readers.submit(self.store.get, self.project, broken_id)
                self.assertIsNone(found.result())
            raise OSError(errno.ENOSPC, "test disk full")

        with patch("backend.csi_store.rename_exclusive", side_effect=fail_rename):
            with self.assertRaisesRegex(OSError, "test disk full"):
                self.store.publish(self.project, broken)
        self.assertTrue(Path(broken.directory.name).exists())
        self.assertIsNotNone(self.store.get(self.project, old_id))
        self.assertIsNone(self.store.get(self.project, broken_id))
