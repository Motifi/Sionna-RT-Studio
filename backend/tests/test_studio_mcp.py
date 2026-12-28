"""Wire contract: both initialize-based and per-request MCP clients, no real engine required."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from backend.studio_agent.mcp import Endpoint, MAX_LINE
from backend.studio_agent.service import Studio
from backend.tests.test_studio_agent import ROOT, example

META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "fixture", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {}}
INIT = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}


def req(method, params=None, rid=3):
    value = {"jsonrpc": "2.0", "method": method, "params": {} if params is None else params}
    if rid is not None:
        value["id"] = rid
    return (json.dumps(value, ensure_ascii=False) + "\n").encode()


class StdioContract(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.studio = Studio(self.base / "projects")
        self.addCleanup(self.studio.close)
        self.endpoint = Endpoint(self.studio.call)

    def send(self, method, params=None, rid=3):
        return self.endpoint.process(req(method, params, rid))

    def start(self):
        result = self.send("initialize", INIT)["result"]
        self.assertEqual(result["protocolVersion"], INIT["protocolVersion"])
        self.assertIn("tools", result["capabilities"])
        self.assertIsNone(self.send("notifications/initialized", rid=None))

    def test_legacy_and_modern_are_both_discoverable(self):
        self.assertIn("error", self.send("tools/list"))
        modern = self.send("server/discover", {"_meta": META})["result"]
        self.assertIn("2026-07-28", modern["supportedVersions"])
        self.assertEqual(modern["resultType"], "complete")
        self.assertGreaterEqual(modern["ttlMs"], 0)
        self.assertEqual(modern["cacheScope"], "public")
        self.assertIn("studio_capabilities", modern["instructions"])
        self.assertIn("io.modelcontextprotocol/serverInfo", modern["_meta"])
        change = {**META, "io.modelcontextprotocol/protocolVersion": "2099-10-11"}
        self.assertEqual(self.send("server/discover", {"_meta": change})["error"]["code"], -32022)
        modern_list = self.send("tools/list", {"_meta": META})["result"]
        self.assertEqual(modern_list["resultType"], "complete")
        self.assertGreaterEqual(modern_list["ttlMs"], 0)
        self.assertEqual(modern_list["cacheScope"], "public")
        self.assertIn("error", self.send("tools/list"))
        self.start()
        self.assertNotIn("ttlMs", self.send("tools/list")["result"])
        tools = self.send("tools/list")["result"]["tools"]
        self.assertEqual(tools, modern_list["tools"])
        self.assertEqual(len({t["name"] for t in tools}), len(tools))
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertFalse(t["inputSchema"]["additionalProperties"])
        self.assertIn("studio_start_csi", [t["name"] for t in tools])
        self.assertNotIn("$ref", json.dumps(tools))

    def test_json_rpc_types_unicode_framing_and_errors(self):
        self.start()
        # Generic fruit-list synthetic vectors mapped to our actual protocol methods.
        for ident in (0, -7, "清单-🍊-17", "a\u2028b"):
            self.assertEqual(self.send("ping", rid=ident), {"jsonrpc": "2.0", "id": ident, "result": {}})
        for wire, status in ((b'{"jsonrpc":"2.0","id":1,', -32700), (b'"ping"', -32600),
                             (b'{"id":10,"method":"ping"}', -32600),
                             (b'{"jsonrpc":"1.0","method":"ping","id":0}', -32600),
                             (req("ping", rid=True), -32600), (b'[]', -32600),
                             (req("unknown"), -32601), (req("tools/call", []), -32602),
                             (req("tools/call", {"name": "unknown"}), -32602),
                             (req("tools/list", {"cursor": "not-issued"}), -32602),
                             (b'{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}', -32700),
                             (b'{"a":NaN}', -32700), (b'\xff', -32700)):
            with self.subTest(wire=wire):
                self.assertEqual(self.endpoint.process(wire)["error"]["code"], status)
        for method in ("notifications/initialized", "ping", "no-method"):
            self.assertIsNone(self.send(method, rid=None))
        self.assertIsNone(self.send("tools/call", {"name": "studio_create_project",
                          "arguments": {"requestKey": "silent", "model": example()}}, rid=None))
        self.assertEqual(self.studio.call("studio_list_projects", {})["projects"], [])

    def test_modern_create_then_legacy_read_and_domain_error(self):
        params = {"name": "studio_create_project", "_meta": META, "arguments": {"requestKey": "demo", "model": example()}}
        result = self.send("tools/call", params)["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertFalse(result["isError"])
        self.assertNotIn("cacheScope", result)
        structured = result["structuredContent"]
        self.assertEqual(json.loads(result["content"][0]["text"]), structured)
        self.start()
        fetched = self.send("tools/call", {"name": "studio_get_project",
                            "arguments": {"projectId": structured["projectId"]}})["result"]
        self.assertEqual(fetched["structuredContent"]["model"]["name"], example()["name"])
        params["arguments"]["model"]["radio"]["numSubcarriers"] = "zero"
        bad = self.send("tools/call", params)["result"]
        self.assertTrue(bad["isError"])
        self.assertEqual(bad["structuredContent"]["error"]["code"], "INVALID_ARGUMENT")
        self.assertIn("numSubcarriers", bad["content"][0]["text"])

    def test_real_stdin_eof_recovers_after_an_oversized_frame(self):
        cmd = [sys.executable, "-I", "-B", str(ROOT / "scripts/studio_mcp.py"),
               "--workspace", str(self.base / "separate workspace")]
        payload = (req("initialize", INIT) + req("notifications/initialized", rid=None)
                   + b"x" * (MAX_LINE + 25) + b"\n" + req("tools/list", rid="列出") + req("ping", rid=9))
        out = subprocess.run(cmd, input=payload, cwd=self.base, capture_output=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-500:])
        lines = [json.loads(line) for line in out.stdout.split(b'\n') if line]
        self.assertEqual(len(lines), 4)
        self.assertIn("error", lines[1])
        self.assertEqual(lines[2]["id"], "列出")
        self.assertEqual(lines[3]["id"], 9)
        self.assertFalse((self.base / "separate workspace").exists())

    def test_list_and_initialize_leave_storage_unopened_and_busy_tools_fail_cleanly(self):
        cmd = [sys.executable, "-I", "-B", str(ROOT / "scripts/studio_mcp.py"),
               "--workspace", str(self.base / "projects")]
        payload = (req("server/discover", {"_meta": META}) + req("tools/list", {"_meta": META})
                   + req("tools/call", {"_meta": META, "name": "studio_list_projects"}))
        out = subprocess.run(cmd, input=payload, cwd=self.base, capture_output=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-500:])
        hello, catalogue, failed = [json.loads(line)["result"] for line in out.stdout.splitlines()]
        self.assertIn("tools", hello["capabilities"])
        self.assertTrue(catalogue["tools"])
        self.assertTrue(failed["isError"])
        self.assertEqual(failed["structuredContent"]["error"]["code"], "WORKSPACE_BUSY")

    def test_generated_configuration_and_schema_are_offline_and_portable(self):
        target = self.base / "space in folder"
        cmd = [sys.executable, "-I", "-B", str(ROOT / "scripts/studio_mcp.py")]
        cfg = subprocess.check_output([*cmd, "--workspace", str(target), "--client-config"], cwd=self.base)
        server = json.loads(cfg)["mcpServers"]["studio"]
        self.assertTrue(Path(server["command"]).is_absolute())
        self.assertEqual(server["args"][-2:], ["--workspace", str(target)])
        result = json.loads(subprocess.check_output([*cmd, "--schema"], cwd=self.base))
        self.assertEqual(result["tools"], self.send("tools/list", {"_meta": META})["result"]["tools"])
        self.assertFalse(target.exists())
        self.assertFalse(list(self.base.glob("*.json")))

    def test_example_never_reuses_a_directory_with_existing_files(self):
        target = self.base / "reference"
        target.mkdir()
        (target / "existing").write_text("keep")
        cmd = [sys.executable, "-I", "-B", str(ROOT / "scripts/studio_agent_example.py"),
               "--workspace", str(target), "--brief"]
        result = subprocess.run(cmd, cwd=self.base, capture_output=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"empty absolute directory", result.stderr)
        self.assertEqual(list(target.iterdir()), [target / "existing"])
        self.assertEqual((target / "existing").read_text(), "keep")

    @unittest.skipUnless(os.getenv("SRTS_TEST_RT") == "1", "Set SRTS_TEST_RT=1 for the real stdio example")
    def test_complete_live_stdio_reference_client_and_restart(self):
        target = self.base / "reference"
        cmd = [sys.executable, "-I", "-B", str(ROOT / "scripts/studio_agent_example.py"),
               "--workspace", str(target), "--modern", "--brief"]
        result = subprocess.run(cmd, cwd=self.base, capture_output=True, timeout=200)
        self.assertEqual(result.returncode, 0, result.stderr[-800:])
        self.assertIn(b"NO_PATH", result.stdout)
        self.assertIn(b"LOS", result.stdout)
        self.assertIn(b"PASS", result.stdout)
        self.assertEqual(len(list((target / "exports").glob("*.json"))), 3)
        self.assertEqual(len(list((target / "runs").glob("*/*/csi.npz"))), 3)
