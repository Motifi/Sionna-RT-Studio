"""Synthetic, local-only checks at the last consumer and publication boundaries."""
import ctypes
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.csi_store import CsiArchiveMismatch, CsiRunStore
from backend.studio_agent.mcp import MAX_REPLY, serve
from backend.tests import test_csi_store as fixtures
from backend.tests.test_studio_mcp import META, req


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.project = uuid4()
        self.store = CsiRunStore(self.root)
        self.run = fixtures.TestCsiStore.stage(self, 1)

    def test_replaced_request_not_served_or_exported(self):
        self.store.publish(self.project, self.run)
        record = self.store.get(self.project, self.run.summary["runId"])
        path = record.directory / "request.json"
        request = json.loads(path.read_bytes())
        path.rename(self.root / "original")
        path.write_text(json.dumps({**request, "txs": [{"id": "substitute"}]}))
        with self.assertRaises(ValueError):
            record.detail()
        output = self.root / "download.zip"
        with self.assertRaises(ValueError):
            record.write_export(output, None)
        self.assertFalse(output.exists())

    def test_swap_inside_first_native_call_only_reaches_quarantine(self):
        # Inject *after* every Python check, immediately before the actual syscall.
        stage = Path(self.run.directory.name)
        real = ctypes.CDLL(None, use_errno=True)
        calls = []

        class Native:
            def __getattr__(native, name):
                call = getattr(real, name)
                call.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
                def invoke(*args):
                    calls.append(args[3])
                    stage.rename(self.root / "saved")
                    stage.mkdir()
                    (stage / "replacement").write_bytes(b"keep")
                    return call(*args)
                return invoke

        with patch("backend.archive_fs.ctypes.CDLL", return_value=Native()), self.assertRaises(CsiArchiveMismatch):
            self.store.publish(self.project, self.run)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].startswith(b".stage-"))
        self.assertEqual((stage.parent / calls[0].decode() / "replacement").read_bytes(), b"keep")
        self.assertTrue((self.root / "saved" / "csi.npz").is_file())
        self.assertFalse((stage.parent / self.run.summary["runId"]).exists())


class ReplyTests(unittest.TestCase):
    def test_final_encoded_frame_id_and_next_request(self):
        seen = []
        def call(name, args):
            seen.append(name)
            return {"large": "😀" * 30000}

        params = {"_meta": META, "name": "studio_list_projects"}
        wire = req("tools/call", params, "😀" * 342) + req("tools/call", params, "x" * 4094) + req("ping", {}, 4)
        sink = io.BytesIO()
        serve(call, io.BytesIO(wire), sink)
        frames = sink.getvalue().splitlines(keepends=True)
        self.assertTrue(all(len(line) <= MAX_REPLY and line.endswith(b"\n") for line in frames))
        refused, oversized, ok = map(json.loads, frames)
        self.assertEqual((refused["id"], refused["error"]["code"]), (None, -32600))
        self.assertEqual((oversized["id"], oversized["error"]["code"]), ("x" * 4094, -32603))
        self.assertEqual(seen, ["studio_list_projects"])
        self.assertEqual(ok, {"jsonrpc": "2.0", "id": 4, "result": {}})
