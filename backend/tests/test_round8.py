"""Real directory entries and synthetic jobs, confined to a fresh private directory per test."""
from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

import numpy as np

from backend.archive_fs import rename_exclusive
from backend.studio_agent import metadata
from backend.studio_agent.workspace import inspect_workspace
from backend.csi_store import CsiArchiveMismatch, CsiRunStore
from backend.handover import a3_association
from backend.studio_agent.contract import AgentError
from backend.studio_agent.mcp import Endpoint
from backend.studio_agent.service import Studio
from backend.tests import test_csi_store as fixtures
from backend.tests.test_studio_agent import example
from backend.tests.test_studio_mcp import INIT, META, req


def identity(path):
    st = path.lstat()
    return st.st_dev, st.st_ino, st.st_mode, st.st_size


def inventory(folder):
    return {str(p.relative_to(folder)): (identity(p), os.readlink(p) if p.is_symlink()
            else hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
            for p in folder.rglob("*")}


class PrivateCase(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "private"
        self.other = self.base / "unrelated"
        self.other.mkdir()
        (self.other / "sentinel").write_text("untouched")

    def assert_rejected(self, path):
        before = inventory(self.other)
        try:
            with self.assertRaises(AgentError) as rejected:
                with Studio(path) as host:
                    host.call("studio_list_projects", {})
            self.assertEqual(rejected.exception.code, "WORKSPACE_INVALID")
        finally:
            self.assertEqual(inventory(self.other), before)


class RootTests(PrivateCase):
    def test_existing_parent_link_never_creates_a_child_in_the_target(self):
        alias = self.base / "alias"
        alias.symlink_to(self.other, target_is_directory=True)
        self.assert_rejected(alias / "nested" / "workspace")

    def test_close_and_reopen_rejects_an_aliased_existing_workspace(self):
        with Studio(self.other / "saved") as host:
            host.call("studio_create_project", dict(requestKey="fixture", model=example()))
        alias = self.base / "alias"
        alias.symlink_to(self.other, target_is_directory=True)
        self.assert_rejected(alias / "saved")

    def test_swapping_an_ancestor_after_open_does_not_redirect_export(self):
        parent = self.root / "parent"
        path = parent / "owner"
        (self.other / "owner" / "exports").mkdir(parents=True)
        before = inventory(self.other)
        with Studio(path) as host:
            pid = host.call("studio_create_project", dict(requestKey="p", model=example()))["projectId"]
            parent.rename(self.root / "detached")
            parent.symlink_to(self.other, target_is_directory=True)
            try:
                with self.assertRaises(AgentError):
                    host.call("studio_export_project", dict(projectId=pid, revision=1))
            finally:
                self.assertEqual(inventory(self.other), before)

    def test_regular_replacement_of_owner_does_not_grant_a_second_writer(self):
        with Studio(self.root) as host:
            lock = self.root / ".studio-agent-v1"
            saved = lock.read_bytes()
            lock.rename(self.root / "renamed-owner")
            lock.write_bytes(saved)
            with self.assertRaises(AgentError):
                with Studio(self.root):
                    self.fail("Workspace already held")
            with self.assertRaises(AgentError):
                host.call("studio_list_projects", {})

    @unittest.skipUnless(sys.platform == "darwin", "Darwin system aliases")
    def test_normal_alias_and_canonical_paths_share_one_writer(self):
        if not self.base.is_relative_to("/private"):
            self.skipTest("use a private temporary directory")
        alias = Path("/") / self.root.relative_to("/private")
        with Studio(alias) as host:
            self.assertEqual(host.work.root, self.root)
            with self.assertRaises(AgentError) as raised:
                Studio(self.root)
            self.assertEqual(raised.exception.code, "WORKSPACE_BUSY")
        with Studio(self.root) as host:
            self.assertEqual(host.call("studio_list_projects", {})["projects"], [])

    def test_foreign_sqlite_journal_and_uncertain_metadata_are_preserved(self):
        for name in ("metadata.sqlite3-journal", "metadata.sqlite3-wal", "metadata.sqlite3-shm",
                     ".studio-metadata-previous"):
            with self.subTest(name=name):
                workspace = self.root / ("case-" + name)
                with Studio(workspace):
                    pass
                (workspace / name).write_bytes(b"evidence")
                before = inventory(workspace)
                with self.assertRaises(AgentError):
                    with Studio(workspace):
                        self.fail("Uncertain storage should remain closed")
                self.assertEqual(before, inventory(workspace))

    def test_ordinary_export_directory_swap_and_metadata_swap_are_refused(self):
        for leaf in ("exports", "metadata.sqlite3", "runs"):
            workspace = self.root / leaf
            with Studio(workspace) as host:
                pid = host.call("studio_create_project", dict(requestKey="p", model=example()))["projectId"]
                original = workspace / leaf
                original.rename(workspace / "detached")
                if leaf == "metadata.sqlite3":
                    original.write_bytes(b"undisturbed")
                else:
                    original.mkdir()
                before = inventory(workspace)
                with self.assertRaises(AgentError):
                    host.call("studio_export_project", dict(projectId=pid, revision=1))
                self.assertEqual(before, inventory(workspace))

    def test_export_rebinding_between_final_check_and_create_never_follows_replacement(self):
        with Studio(self.root) as host:
            pid = host.call("studio_create_project", dict(requestKey="p", model=example()))["projectId"]
            before, opened = inventory(self.other), os.open
            def change(path, *args, **kwargs):
                if path == f"{pid}-r1.json" and (self.root / "exports").is_dir():
                    (self.root / "exports").rename(self.root / "saved")
                    (self.root / "exports").symlink_to(self.other)
                return opened(path, *args, **kwargs)
            with patch("os.open", side_effect=change), self.assertRaises(AgentError):
                host.call("studio_export_project", dict(projectId=pid, revision=1))
            self.assertTrue((self.root / "exports").is_symlink(), "did not exercise the race")
            self.assertEqual(before, inventory(self.other))

    def test_busy_read_snapshot_is_not_an_unacknowledged_memory_commit(self):
        import fcntl
        data = dict(requestKey="busy", model=example())
        with Studio(self.root) as host:
            with (self.root / metadata.DB).open("rb") as reading:
                fcntl.flock(reading, fcntl.LOCK_SH)
                with self.assertRaises(AgentError) as error:
                    host.call("studio_create_project", data)
                self.assertEqual(error.exception.code, "WORKSPACE_BUSY")
            self.assertEqual(host.call("studio_list_projects", {})["projects"], [])
            pid = host.call("studio_create_project", data)["projectId"]
        with Studio(self.root) as reopened:
            self.assertEqual(reopened.call("studio_create_project", data)["projectId"], pid)

    def test_torn_metadata_write_retains_prior_image_and_refuses_new_owner(self):
        with Studio(self.root) as host:
            data = dict(requestKey="existing", model=example())
            host.call("studio_create_project", data)
            clean = (self.root / metadata.DB).read_bytes()
            original = metadata._store

            def fault(fd, payload):
                if fd == host.work._metadata.fd:
                    os.pwrite(fd, b"incomplete", 0)
                    raise OSError(errno.ENOSPC, "synthetic partial write")
                return original(fd, payload)

            with patch.object(metadata, "_store", side_effect=fault), self.assertRaises(AgentError):
                host.call("studio_create_project", {**data, "requestKey": "new"})
            self.assertEqual((self.root / metadata.PREVIOUS).read_bytes(), clean)
            with self.assertRaises(AgentError):
                host.call("studio_list_projects", {})
        before = inventory(self.root)
        self.assertEqual(inspect_workspace(self.root)["metadata"], "unconfirmed")
        for _ in range(2):
            with self.assertRaises(AgentError) as error:
                Studio(self.root)
            self.assertEqual(error.exception.code, "METADATA_UNCONFIRMED")
            self.assertEqual(before, inventory(self.root))

    def test_export_conflicts_preserve_files_links_and_directories(self):
        with Studio(self.root) as host:
            for kind in ("different", "directory", "link", "dangling", "hardlink", "fifo"):
                with self.subTest(kind=kind):
                    pid = host.call("studio_create_project", dict(requestKey=kind, model=example()))["projectId"]
                    path = self.root / "exports" / (pid + "-r1.json")
                    if kind == "different":
                        path.write_bytes(b"not a project")
                    elif kind == "directory":
                        path.mkdir()
                    elif kind == "hardlink":
                        path.hardlink_to(self.other / "sentinel")
                    elif kind == "fifo":
                        os.mkfifo(path)
                    else:
                        path.symlink_to(self.other / ("missing" if kind == "dangling" else "sentinel"))
                    before = inventory(self.root), inventory(self.other)
                    with self.assertRaises(AgentError) as error:
                        host.call("studio_export_project", dict(projectId=pid, revision=1))
                    self.assertEqual(error.exception.code, "EXPORT_CONFLICT")
                    self.assertEqual((inventory(self.root), inventory(self.other)), before)

    def test_old_marker_and_sqlite_open_without_mutating_old_records(self):
        with Studio(self.root) as host:
            pid = host.call("studio_create_project", dict(requestKey="origin", model=example()))["projectId"]
        legacy = self.base / "legacy"
        legacy.mkdir()
        for entry in ("runs", "exports"):
            (legacy / entry).mkdir()
        for leaf in (".studio-agent-v1", metadata.DB):
            (legacy / leaf).write_bytes((self.root / leaf).read_bytes())
        before = inventory(legacy)
        with Studio(legacy) as host:
            self.assertEqual(host.call("studio_get_project", dict(projectId=pid))["projectId"], pid)
            self.assertEqual(host.call("studio_create_project", dict(requestKey="origin", model=example()))["projectId"], pid)
        self.assertEqual(inventory(legacy), before)

    def test_host_inspection_keeps_unattributed_entries_and_explains_scope(self):
        with Studio(self.root) as host:
            pid = host.call("studio_create_project", dict(requestKey="p", model=example()))["projectId"]
        folder = self.root / "runs" / pid
        folder.mkdir()
        (folder / "unknown").write_bytes(b"unknown")
        (folder / ".stage-pending").mkdir()
        candidate = uuid4().hex
        (folder / candidate).mkdir()
        (folder / "linked").symlink_to(self.other)
        before = (inventory(self.root), inventory(self.other))
        info = inspect_workspace(self.root)
        self.assertTrue(info["readOnly"])
        self.assertEqual(info["rootIdentity"]["inode"], str(self.root.stat().st_ino))
        self.assertEqual(info["unconfirmedReceipts"], [])
        entry, = info["projects"]
        self.assertEqual(entry["unpublished"]["directories"], 1)
        self.assertEqual(set(entry["unmatchedEntries"]), {"unknown", "linked", candidate})
        self.assertEqual(before, (inventory(self.root), inventory(self.other)))

    def test_unpublished_and_unattributable_entries_are_read_only(self):
        with Studio(self.root) as host:
            pid = host.call("studio_create_project", dict(requestKey="p", model=example()))["projectId"]
        folder = self.root / "runs" / pid
        hidden = folder / ".stage-fixture"
        hidden.mkdir(parents=True)
        (hidden / "csi.npz").write_bytes(b"unfinished")
        (folder / ".stage-unknown").symlink_to(self.other, target_is_directory=True)
        (folder / ".stage-not-a-folder").write_bytes(b"keep")
        before = inventory(folder), inventory(self.other)
        for _ in range(2):
            with Studio(self.root) as host:
                project = host.call("studio_get_project", {"projectId": pid})
                self.assertEqual(project["recentJobs"], [])
                self.assertEqual(project["unpublished"]["directories"], 1)
                self.assertEqual(project["unpublished"]["uncertain"], 2)
                self.assertEqual(host.work.runs.list(UUID(pid)), [])
        self.assertEqual((inventory(folder), inventory(self.other)), before)


class PublishTests(PrivateCase):
    def setUp(self):
        super().setUp()
        self.store = CsiRunStore(self.root)
        self.project = uuid4()

    def run_fixture(self, value=1):
        return fixtures.TestCsiStore.stage(self, value)

    def test_broken_link_order_never_pairs_a_preview_with_another_summary(self):
        run = self.run_fixture()
        self.store.publish(self.project, run)
        rid = run.summary["runId"]
        folder = self.root / str(self.project) / rid
        raw = json.loads((folder / "index.json").read_bytes())
        raw["txIds"] = ["different"]
        (folder / "index.json").write_text(json.dumps(raw))
        with self.assertRaises(ValueError):
            self.store.get(self.project, rid).verified_summary()

    def test_changed_after_kernel_commit_is_unconfirmed_and_preserved(self):
        run = self.run_fixture()
        target = self.root / str(self.project) / run.summary["runId"]
        observations = []

        def change(parent, source, name):
            rename_exclusive(parent, source, name)
            (target / "csi.npz").rename(self.root / "saved-csi")
            (target / "csi.npz").write_bytes(b"changed-at-boundary")
            observations.append(inventory(self.root))

        with patch("backend.csi_store.rename_exclusive", side_effect=change), self.assertRaises(CsiArchiveMismatch) as error:
            self.store.publish(self.project, run)
        self.assertEqual(error.exception.code, "CSI_ARCHIVE_UNCONFIRMED")
        self.assertEqual(observations, [inventory(self.root)])

    def test_preexisting_entries_never_replaced_even_if_created_at_commit(self):
        for kind in ("empty", "sentinel", "file", "symlink", "dangling"):
            with self.subTest(kind=kind):
                run = self.run_fixture()
                target = self.root / str(self.project) / run.summary["runId"]
                original = []

                def collide():
                    if kind in ("empty", "sentinel"):
                        target.mkdir()
                        if kind == "sentinel":
                            (target / "keep").write_bytes(b"archive")
                    elif kind == "file":
                        target.write_bytes(b"report")
                    else:
                        target.symlink_to(self.other if kind == "symlink" else self.other / "missing")
                    original.append((identity(target), inventory(target.parent), inventory(self.other)))

                with self.assertRaises(CsiArchiveMismatch) as raised:
                    self.store.publish(self.project, run, before_publish=collide)
                self.assertEqual(raised.exception.code, "CSI_ARCHIVE_CONFLICT")
                self.assertEqual(original[0], (identity(target), inventory(target.parent), inventory(self.other)))

    def test_concurrent_identical_targets_have_exactly_one_winner(self):
        jobs = [self.run_fixture(i) for i in (1, 2)]
        ready = Barrier(2, timeout=10)
        for run in jobs:
            run.summary["runId"] = run.manifest["runId"] = jobs[0].summary["runId"]

        def submit(run):
            try:
                self.store.publish(self.project, run, before_publish=ready.wait)
                return "winner"
            except CsiArchiveMismatch as error:
                return error.code

        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(submit, jobs))
        self.assertCountEqual(result, ["winner", "CSI_ARCHIVE_CONFLICT"])
        winner = jobs[result.index("winner")]
        archived = self.store.get(self.project, winner.summary["runId"])
        self.assertEqual(archived.verified_summary(), winner.summary)
        self.assertEqual(hashlib.sha256((archived.directory / "csi.npz").read_bytes()).hexdigest(),
                         winner.manifest["files"]["csi.npz"])
        self.assertTrue(Path(jobs[result.index("CSI_ARCHIVE_CONFLICT")].directory.name).is_dir())

    def test_collision_at_kernel_call_preserves_sentinel_and_does_not_replace_empty_folder(self):
        for sentinel in (False, True):
            run = self.run_fixture()
            dest = self.root / str(self.project) / run.summary["runId"]
            before = []

            def occupy(parent, source, target):
                dest.mkdir()
                if sentinel:
                    (dest / "proof").write_bytes(b"competing process")
                before.append((identity(dest), inventory(dest)))
                rename_exclusive(parent, source, target)

            with patch("backend.csi_store.rename_exclusive", side_effect=occupy), self.assertRaises(CsiArchiveMismatch) as error:
                self.store.publish(self.project, run)
            self.assertEqual(error.exception.code, "CSI_ARCHIVE_CONFLICT")
            self.assertEqual(before, [(identity(dest), inventory(dest))])

    def test_native_entry_rechecks_pinned_source_and_never_moves_replacement(self):
        for link in (True, False):
            with self.subTest(link=link):
                run = self.run_fixture()
                stage = Path(run.directory.name)
                original = []
                def substitute(parent, source, destination):
                    stage.rename(stage.with_suffix(".protected"))
                    if link:
                        stage.symlink_to(self.other)
                    else:
                        stage.mkdir()
                        (stage / "untouched").write_bytes(b"external entry")
                    original.append((inventory(self.root), inventory(self.other)))
                    rename_exclusive(parent, source, destination)
                with patch("backend.csi_store.rename_exclusive", side_effect=substitute), self.assertRaises(CsiArchiveMismatch):
                    self.store.publish(self.project, run)
                self.assertEqual(original, [(inventory(self.root), inventory(self.other))])

    def test_unsupported_native_operation_does_not_fall_back_to_replacing(self):
        run = self.run_fixture()
        stage = Path(run.directory.name)
        with patch("backend.archive_fs.ctypes.CDLL", return_value=SimpleNamespace()), \
                patch("os.rename", side_effect=AssertionError("unsafe fallback")), \
                patch("os.replace", side_effect=AssertionError("unsafe fallback")), \
                self.assertRaises(OSError) as raised:
            self.store.publish(self.project, run)
        self.assertEqual(raised.exception.errno, errno.ENOTSUP)
        self.assertTrue((stage / "index.json").is_file())
        self.assertFalse((stage.parent / run.summary["runId"]).exists())

    def test_stage_or_payload_replacement_never_becomes_a_formal_run(self):
        for kind in ("stage-directory", "stage-link", "payload-link", "payload-altered", "unlisted", "index"):
            with self.subTest(kind=kind):
                run = self.run_fixture()
                stage = Path(run.directory.name)
                before = []
                def replace_at_commit():
                    if kind.startswith("stage-"):
                        stage.rename(stage.with_suffix(".kept"))
                        if kind.endswith("link"):
                            stage.symlink_to(self.other)
                        else:
                            stage.mkdir()
                            (stage/"keep").write_bytes(b"not created by the solver")
                    elif kind == "payload-link":
                        (stage/"csi.npz").rename(stage/"original.npz")
                        (stage/"csi.npz").symlink_to(self.other/"sentinel")
                    elif kind == "unlisted":
                        (stage/"unattributed").write_bytes(b"keep")
                    else:
                        (stage / ("index.json" if kind == "index" else "csi.npz")).write_bytes(b"partial")
                    before.append((inventory(self.root), inventory(self.other)))
                with self.assertRaises(CsiArchiveMismatch):
                    self.store.publish(self.project, run, before_publish=replace_at_commit)
                self.assertEqual(before, [(inventory(self.root), inventory(self.other))])
                self.assertIsNone(self.store.get(self.project, run.summary["runId"]))

    def test_parent_rebound_at_commit_protects_both_ends(self):
        run = self.run_fixture()
        stage = Path(run.directory.name)
        parent = stage.parent
        moved = self.root / "old-project"
        original = []

        def swap():
            parent.rename(moved)
            (self.other / stage.name).mkdir()
            (self.other / stage.name / "keep").write_bytes(b"sentinel")
            parent.symlink_to(self.other, target_is_directory=True)
            original.append((inventory(self.other), inventory(moved)))

        try:
            with self.assertRaises(CsiArchiveMismatch):
                self.store.publish(self.project, run, before_publish=swap)
            self.assertEqual(original[0], (inventory(self.other), inventory(moved)))
        finally:
            if parent.is_symlink():
                parent.unlink()  # remove only this synthetic link before the fixture's own cleanup


class ProtocolTests(unittest.TestCase):
    def test_client_identity_required_before_handshake_or_discovery(self):
        for bad in ({}, None, {"name": "test"}, {"version": "1"}, {"name": "", "version": "1"},
                    {"name": "test", "version": " "}, {"name": 2, "version": "3"}):
            for modern in (True, False):
                with self.subTest(bad=bad, modern=modern):
                    ep = Endpoint(lambda *_: self.fail("no tool call"))
                    wire = (req("server/discover", {"_meta": {**META, "io.modelcontextprotocol/clientInfo": bad}})
                            if modern else req("initialize", {**INIT, "clientInfo": bad}))
                    reply = ep.process(wire)
                    self.assertEqual(reply.get("error", {}).get("code"), -32602)
                    self.assertFalse(ep.initialized)
                    self.assertIn("result", ep.process(req("initialize", INIT)))


class AssociationTests(unittest.TestCase):
    def test_three_ap_eligibility_and_ties_follow_archived_order(self):
        # t=210, 295, 370 ms. Candidate 1 has 160 ms, 2 has only 75 ms.
        changing = [[-70, -80, -90], [-70, -62, -68], [-70, -65, -54], [-70, -65, -53]]
        event, = a3_association(changing, [0, .210, .085, .075])["events"]
        self.assertEqual((event["firstQualifiedStep"], event["stepIndex"], event["toIdx"]), (1, 3, 1))
        for final, chosen in (([-70, -65, -53], 2), ([-70, -53, -53], 1)):
            both = [[-70, -80, -90], [-70, -61, -62], final]
            event, = a3_association(both, [0, .020, .160])["events"]
            self.assertEqual((event["firstQualifiedStep"], event["stepIndex"], event["toIdx"]), (1, 2, chosen))

    def test_two_candidates_cross_ttt_in_one_gap_older_timer_does_not_break_the_tie(self):
        rss = [[-70, -80, -90], [-70, -75, -61], [-70, -60, -63], [-70, -53, -53]]
        event, = a3_association(rss, [0, .020, .040, .180])["events"]
        self.assertEqual((event["firstQualifiedStep"], event["stepIndex"], event["toIdx"]), (2, 3, 1))
        self.assertAlmostEqual(event["elapsedS"], .180)


class ProjectIdTests(unittest.TestCase):
    def test_uuid_contract_remains_v4_only_in_mcp(self):
        from backend.studio_agent.contract import Project
        for key in ("00000000-0000-0000-0000-000000000000", "abcddcba-5555-1222-abcd-000000000000",
                    "abcddcba-5555-4222-0000-000000000000", str(uuid4()).upper()):
            with self.assertRaises(ValueError):
                Project(projectId=key)
        self.assertEqual(Project(projectId=(ident := str(uuid4()))).projectId, ident)


class MaterialTests(unittest.TestCase):
    def test_shape_id_and_depth_pairing_rejects_missing_invalid_and_ambiguous_ids(self):
        from backend.solver import _material_hits, _path_materials

        def shape(i, n):
            return SimpleNamespace(object_id=i, radio_material=SimpleNamespace(name=n))

        scene = SimpleNamespace(objects={"g": shape(8, "ground_plane"), "b": shape(12, "itu_glass")})
        ids = np.array([12, 8, 0xffffffff], dtype=np.uint32).reshape(3, 1, 1, 1)
        paths = SimpleNamespace(objects=ids)
        hit = _material_hits(scene, paths, ids.shape)
        self.assertEqual(_path_materials(hit, 0, 0, 0, [(0, 1), (1, 4)]), ["itu_glass", "itu_concrete"])
        for bounces in ([(0, 1), (2, 1)], [(0, 16)], [(1, 8)], [(0, 999)], []):
            self.assertEqual(_path_materials(hit, 0, 0, 0, bounces), [])
        self.assertIsNone(_material_hits(scene, SimpleNamespace(), ids.shape))
        self.assertIsNone(_material_hits(scene, paths, (3, 1, 1, 2)))
        scene.objects["alias"] = shape(12, "itu_wood")
        self.assertEqual(_path_materials(_material_hits(scene, paths, ids.shape), 0, 0, 0, [(0, 1)]), [])

    def test_legacy_or_incomplete_path_is_not_given_a_material(self):
        from backend.studio_agent.results import _materials
        specular = dict(order=1, interactionKinds=["specular"])
        for previous in ([], ["itu_metal"], ["wall"], None):
            self.assertEqual(_materials(dict(specular, materialsReached=previous)),
                             {"materials": [], "materialStatus": "unknown"})
        self.assertEqual(_materials(dict(order=0, interactionKinds=[], materialsReached=[])),
                         {"materials": [], "materialStatus": "not_applicable"})
        raw = dict(specular, materialsReached=["itu_metal"], materialSource="sionna_scene_object")
        self.assertEqual(_materials(raw), {"materials": ["itu_metal"], "materialStatus": "resolved"})
        for bad in (dict(order=2), dict(materialsReached=[""]), dict(materialsReached=["guessed"]), dict(interactionKinds=["other"])):
            self.assertEqual(_materials({**raw, **bad})["materialStatus"], "unknown")


class ColdStartTests(PrivateCase):
    def test_health_probe_never_imports_sionna_or_its_optional_modules(self):
        package = self.base / "sionna"
        package.mkdir()
        guard = self.base / "unexpected-import"
        (package / "__init__.py").write_text(
            f"from pathlib import Path\nPath({str(guard)!r}).touch()\nraise RuntimeError('unexpected cold import')\n")
        root = Path(__file__).resolve().parents[2]
        check = ("import sys; sys.path[:0]=sys.argv[1:]; from backend.linkphy import phy_available; "
                 "print(phy_available()); assert 'sionna' not in sys.modules")
        for available in (False, True):
            with self.subTest(available=available):
                if available:
                    (package / "phy.py").write_text("raise RuntimeError('must not load PHY')\n")
                observed = subprocess.check_output([sys.executable, "-I", "-B", "-c", check,
                                                   str(self.base), str(root)], text=True)
                self.assertEqual(observed.strip(), str(available))
                self.assertFalse(guard.exists())
