"""Local, optional GLB appearance is independent of CSI and its portable export."""
import base64
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile

from backend.csi_appearance import Appearance, SceneVisual, VISUAL_FILE
from backend.csi_store import ArchivedCsiRun
from backend.scene_package import read_scene_package
from backend.tests.test_scene_package import package


def visual_data(**options):
    return read_scene_package(package(**options))["visual"]


class TestAppearance(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.raw = visual_data()
        self.raw["bindings"][0]["origin"]["y"] = -3.25
        self.appearance = Appearance.capture(SceneVisual.model_validate(self.raw), {"street"})

    def test_preserve_exact_glb_and_binding_origins(self):
        files = {}
        self.appearance.save(self.folder, files)
        data = (self.folder / VISUAL_FILE).read_bytes()
        self.assertEqual(files[VISUAL_FILE], hashlib.sha256(data).hexdigest())
        self.assertEqual(self.appearance.mode, "model")
        loaded = Appearance.read(self.folder, {"appearance": "model", "files": files}, {"street"})
        self.assertEqual(loaded.visual.model_dump(), self.raw)
        self.assertEqual(loaded, self.appearance)

    def test_missing_damaged_or_invalid_visual_does_not_block_history(self):
        for mode in ("missing", "damaged", "bad_gzip", "invalid_binding", "different_scene"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                folder = Path(tmp)
                files = {}
                self.appearance.save(folder, files)
                path = folder / VISUAL_FILE
                if mode == "missing":
                    path.unlink()
                elif mode == "damaged":
                    path.write_bytes(path.read_bytes() + b"bad")
                elif mode == "bad_gzip":
                    path.write_bytes(b"truncated")
                    files[VISUAL_FILE] = hashlib.sha256(path.read_bytes()).hexdigest()
                elif mode == "invalid_binding":
                    import gzip
                    path.write_bytes(gzip.compress(b'{"glb":"bad","bindings":[]}'))
                    files[VISUAL_FILE] = hashlib.sha256(path.read_bytes()).hexdigest()
                (folder / "summary.json").write_text('{"mode":"static"}')
                (folder / "request.json").write_text(json.dumps({
                    "buildings": [{"id": "pond" if mode == "different_scene" else "street"}],
                    "anchor": None, "txs": [], "rxs": [], "materials": [],
                }))
                (folder / "csi.npz").write_bytes(b"fixture")
                members = {k: hashlib.sha256((folder / k).read_bytes()).hexdigest()
                           for k in ("request.json", "csi.npz")}
                (folder / "manifest.json").write_text(json.dumps({"files": members}))
                for k in ("summary.json", "manifest.json"):
                    files[k] = hashlib.sha256((folder / k).read_bytes()).hexdigest()
                record = ArchivedCsiRun(folder, {"projectId": None, "runId": None, "appearance": "model", "files": files, "fronthaulMbpsByTxId": {}})
                before = {p: p.read_bytes() for p in folder.iterdir()}
                view = record.detail()
                self.assertEqual(view["run"], {"mode": "static"})
                self.assertEqual(view["snapshot"]["appearance"], "unavailable")
                self.assertIsNone(view["snapshot"].get("visual"))
                self.assertEqual(before, {p: p.read_bytes() for p in folder.iterdir()})

    def test_native_and_legacy_geometry_are_distinct_and_never_load_stray_files(self):
        self.appearance.save(self.folder, {})
        self.assertEqual(Appearance.read(self.folder, {"files": {}}, set()).mode, "legacy")
        self.assertEqual(Appearance.capture(None, {"street"}).mode, "geometry")
        for name in ("geometry", "legacy", "unavailable"):
            snapshot = Appearance.read(self.folder, {"appearance": name, "files": {}}, set())
            self.assertIsNone(snapshot.visual)
            self.assertEqual(snapshot.mode, name)

    def test_unbound_or_external_assets_do_not_become_archive_models(self):
        with zipfile.ZipFile(io.BytesIO(package(image_uri="https://example.invalid/a.png"))) as z:
            external = base64.b64encode(z.read("visual.glb")).decode()
        for raw, ids in [
            (self.raw, {"garden"}),
            ({**self.raw, "glb": external}, {"street"}),
            ({**self.raw, "glb": "Z2xURgAAAAAAA=="}, {"street"}),
            ({**self.raw, "bindings": self.raw["bindings"] * 2}, {"street"}),
            ({**self.raw, "bindings": [{**self.raw["bindings"][0], "id": "other"}]}, {"other"}),
        ]:
            result = Appearance.capture(SceneVisual.model_validate(raw), ids)
            self.assertEqual(result.mode, "unavailable")
            self.assertIsNone(result.visual)

    def test_legacy_child_retains_the_reason_for_basic_geometry(self):
        record = ArchivedCsiRun(self.folder, {"files": {}})
        files = {}
        appearance = record.read_appearance(set())
        appearance.save(self.folder, files)
        self.assertEqual(appearance.mode, "legacy")
        self.assertEqual(files, {})
        self.assertFalse(any(self.folder.iterdir()))
