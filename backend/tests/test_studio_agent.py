"""End-to-end contract from the JSON specification to the isolated Studio archive."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.studio_agent.contract import AgentError, Scene
from backend.studio_agent.model import compile_request, project_document
from backend.studio_agent.service import Studio

ROOT = Path(__file__).resolve().parents[2]


def example():
    return json.loads((ROOT / "examples/agent/ten-metres.json").read_text())


class ModelTests(unittest.TestCase):
    def test_absolute_enu_and_ui_use_the_same_values(self):
        data = example()
        data["radio"].update(txArray=[2, 1], rxArray=[1, 2], normalizeDelays=True)
        data["aps"][0].update(upM=8.5, azimuthDeg=15, elevationDeg=-5)
        pid = str(uuid4())
        spec = Scene.model_validate(data)
        req = compile_request(pid, spec)
        self.assertEqual(req.subcarrierSpacing, 30_000)
        self.assertEqual(req.txs[0].height, 8.5)
        self.assertEqual(req.txs[0].heightReference, "enu")
        self.assertEqual(req.txs[0].enu.z, 8.5)
        self.assertEqual(req.txs[0].antennaArraySize, (2, 1))
        self.assertEqual(req.rxs[0].antennaArraySize, (1, 2))
        self.assertEqual(req.txs[0].beamsteeringElevation, -5)
        self.assertEqual(req.txs[0].beamsteeringAzimuth, 15)
        doc = project_document(spec, req, "2026-12-25T00:00:00Z")
        state = doc["state"]
        self.assertEqual(doc["projectId"], pid)
        self.assertEqual(doc["schemaVersion"], 5)
        self.assertEqual(state["scene"]["buildings"], [req.buildings[0].model_dump(mode="json", exclude_none=True)])
        self.assertEqual(state["devices"]["transmitters"], [req.txs[0].model_dump(mode="json")])
        self.assertEqual(state["solver"]["options"], req.options.model_dump(mode="json"))
        self.assertEqual(state["csi"]["subcarrierSpacingKhz"] * 1000, req.subcarrierSpacing)
        self.assertTrue(state["csi"]["normalizeDelays"])


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "separate"
        self.studio = Studio(self.path)
        self.addCleanup(self.studio.close)

    def call(self, name, **args):
        return self.studio.call("studio_" + name, args)

    def error(self, code, name, **args):
        with self.assertRaises(AgentError) as caught:
            self.call(name, **args)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        return caught.exception

    def create(self, key="create1", data=None):
        return self.call("create_project", requestKey=key, model=data or example())

    def test_revisions_are_atomic_and_scoped(self):
        first = self.create()
        pid = first["projectId"]
        self.assertEqual(self.create()["projectId"], pid)
        self.assertNotEqual(self.create("other")["projectId"], pid)
        revised = self.call("get_project", projectId=pid)["model"]
        self.assertEqual(revised["radio"]["txArray"], [1, 1])
        revised["aps"][0]["powerDbm"] = -5
        self.error("REQUEST_CONFLICT", "create_project", requestKey="create1", model=revised)
        new = self.call("update_project", projectId=pid, expectedRevision=1, model=revised)
        self.assertEqual(new["revision"], 2)
        self.error("STALE_REVISION", "update_project", projectId=pid, expectedRevision=1, model=example())
        self.assertEqual(self.call("get_project", projectId=pid, revision=1)["model"]["aps"][0]["powerDbm"], 20)
        self.assertEqual(self.call("get_project", projectId=pid)["model"]["aps"][0]["powerDbm"], -5)
        self.error("NOT_FOUND", "get_project", projectId=str(uuid4()))
        self.error("NOT_FOUND", "get_project", projectId=pid, revision=3)
        self.error("INVALID_ARGUMENT", "get_project", projectId="../not-a-project")

    def test_bad_input_produces_path_and_does_not_write(self):
        pid = self.create()["projectId"]
        for key, invalid in (("powerDbm", True), ("powerDbm", float("inf")), ("powerDbm", "20"),
                             ("upM", -1), ("id", "ue1"), ("id", "../bad"), ("powerW", 1)):
            with self.subTest(key=key, invalid=invalid):
                model = example()
                model["aps"][0][key] = invalid
                error = self.error("INVALID_ARGUMENT", "update_project", projectId=pid, expectedRevision=1, model=model)
                self.assertTrue(error.issues)
        for key, value in (("maxDepth", 99), ("txArray", [0,1]), ("txArray", [2,True]),
                           ("carrierFrequencyGhz", 0), ("numSubcarriers", 0), ("subcarrierSpacingHz", 30000)):
            model = example()
            model["radio"][key] = value
            error = self.error("INVALID_ARGUMENT", "create_project", model=model, requestKey="impossible")
            self.assertIn("radio", error.issues[0]["field"])
        self.assertEqual(self.call("get_project", projectId=pid)["revision"], 1)
        self.assertEqual(len(self.call("list_projects")["projects"]), 1)

    def test_unrelated_folder_and_second_owner_are_refused(self):
        stranger = self.path.parent / "other"
        stranger.mkdir()
        sentinel = stranger / "existing"
        sentinel.write_text("untouched")
        for location in (stranger, self.path):
            with self.assertRaises(AgentError):
                Studio(location)
        self.assertEqual(list(stranger.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_text(), "untouched")
        self.create()

    def test_export_is_a_stable_version_not_a_file_writer(self):
        pid = self.create()["projectId"]
        params = dict(projectId=pid, revision=1)
        receipt = self.call("export_project", **params)
        path = self.path / receipt["relativePath"]
        self.assertTrue(path.is_relative_to(self.path / "exports"))
        self.assertEqual(json.loads(path.read_bytes())["projectId"], pid)
        self.assertEqual(receipt["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertFalse(receipt["includesHistory"])
        self.assertEqual(receipt["recentRunIds"], [])
        self.assertEqual(self.call("export_project", **params), receipt)
        self.error("INVALID_ARGUMENT", "export_project", **params, path="/tmp/not-allowed")
        path.write_text("preserve this fixture")
        self.error("EXPORT_CONFLICT", "export_project", **params)
        self.assertEqual(path.read_text(), "preserve this fixture")

    def test_missing_engine_keeps_non_solver_tools_usable(self):
        with patch("backend.studio_agent.service.engine_info", side_effect=AgentError("ENGINE_UNAVAILABLE", "offline")):
            capabilities = self.call("capabilities")
        self.assertFalse(capabilities["engine"]["ready"])
        self.assertEqual(capabilities["ui"]["historyRelativePath"], "runs")
        self.assertIn("projectId", self.create())

    def test_bounds_clearance_and_identifiers(self):
        for mutate in (lambda m: m["blocks"][0].update(eastM=0, northM=0),
                       lambda m: m["ues"][0].update(eastM=.001),
                       lambda m: m["blocks"][0].update(lengthM=.25, widthM=.25),
                       lambda m: m["ues"].clear(),
                       lambda m: m.update(coordinateFrame="lon_lat"),
                       lambda m: m.update(aps=m["aps"] * 5),
                       lambda m: m["radio"].update(refraction=True),
                       lambda m: m["radio"].update(pathSamplesPerSource=1_000_000),
                       lambda m: m["aps"][0].update(id="__proto__")):
            model = example()
            mutate(model)
            self.error("INVALID_ARGUMENT", "create_project", requestKey="bad", model=model)
        self.assertEqual(self.call("list_projects")["projects"], [])

    def test_parent_escape_and_redirected_storage_are_refused(self):
        for bad in (Path("relative"), self.path / ".." / "outside"):
            with self.assertRaises(AgentError):
                Studio(bad)
        elsewhere = self.path.parent / "unrelated-user-folder"
        elsewhere.mkdir()
        link = self.path.parent / "redirect"
        link.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(AgentError):
            Studio(link)
        # Even if a path is replaced after opening, refuse to follow it.
        (self.path / "runs").rename(self.path / "original-test-runs")
        (self.path / "runs").symlink_to(elsewhere, target_is_directory=True)
        self.error("WORKSPACE_INVALID", "create_project", requestKey="unsafe", model=example())
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_python_hosts_share_the_process_solver_lock_but_never_use_the_ui_history(self):
        gui = self.path.parent / "unrelated-ui-history"
        shadow = self.path.parent / "another-agent"
        with patch.dict(os.environ, SRTS_RUNS_DIR=str(gui)), Studio(shadow) as other:
            self.assertEqual(other.work.runs.root, shadow.resolve() / "runs")
            self.assertIs(other.jobs.queue._solver_lock, self.studio.jobs.queue._solver_lock)
            self.assertFalse(gui.exists())
            self.create()
            self.assertEqual(other.call("studio_list_projects", {})["projects"], [])

    def test_workspace_file_is_not_overwritten(self):
        fixture = self.path.parent / "not-a-directory"
        fixture.write_bytes(b"existing")
        with self.assertRaises(AgentError) as caught:
            Studio(fixture)
        self.assertEqual(caught.exception.code, "WORKSPACE_INVALID")
        self.assertEqual(fixture.read_bytes(), b"existing")
