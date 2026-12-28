"""No SDK needed. Run three real revisions through a child stdio MCP server, then reopen it."""
import argparse
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from tempfile import mkdtemp
from threading import Thread
import time

ROOT = Path(__file__).resolve().parents[1]
CLIENT = {"name": "studio-reference", "version": "1.0"}
META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": CLIENT, "io.modelcontextprotocol/clientCapabilities": {}}


def check(success, message):
    if not success:
        raise RuntimeError(message)


@contextmanager
def connect(workspace, modern):
    cmd = [os.path.abspath(sys.executable), "-I", "-B", "-u", str(ROOT / "scripts/studio_mcp.py"),
           "--workspace", str(workspace)]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        replies = Queue()
        def read():
            for line in process.stdout:
                replies.put(line)
            replies.put(None)

        Thread(target=read, daemon=True).start()
        sequence = 0

        def request(method, params, notify=False):
            nonlocal sequence
            sequence += 1
            if modern:
                params = {**params, "_meta": META}
            msg = {"jsonrpc": "2.0", "method": method, "params": params}
            if not notify:
                msg["id"] = sequence
            process.stdin.write((json.dumps(msg, allow_nan=False) + "\n").encode())
            process.stdin.flush()
            if notify:
                return
            try:
                line = replies.get(timeout=120)
            except Empty as exc:
                raise TimeoutError(method) from exc
            check(line, "MCP host exited. See stderr.")
            response = json.loads(line)
            check(response["jsonrpc"] == "2.0" and response["id"] == sequence, "Unexpected response ID")
            check("result" in response, response.get("error"))
            result = response["result"]
            if modern:
                check(result.get("resultType") == "complete", "Unexpected MCP result type")
            return result

        def call(tool, **kwargs):
            result = request("tools/call", {"name": "studio_" + tool, "arguments": kwargs})
            body = json.loads(result["content"][0]["text"])
            check(not result.get("isError"), body)
            check(body == result["structuredContent"], "Mismatched response bodies")
            return body

        try:
            if modern:
                hello = request("server/discover", {})
                check("2026-07-28" in hello["supportedVersions"], "Unsupported protocol")
            else:
                hello = request("initialize", {"protocolVersion": "2025-11-25", "clientInfo": CLIENT, "capabilities": {}})
                check(hello["protocolVersion"] == "2025-11-25", "Unsupported protocol")
                request("notifications/initialized", {}, notify=True)
            names = [tool["name"] for tool in request("tools/list", {})["tools"]]
            yield call, names
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=120)
            except subprocess.TimeoutExpired:
                process.terminate()
                raise
        check(process.returncode == 0, "MCP server failed on exit")


def trace(call, pid, revision):
    identity = dict(projectId=pid, revision=revision)
    validation = call("validate", **identity)
    start = dict(**identity, validationId=validation["validationId"], requestKey=f"run-{revision}")
    job = call("start_csi", **start)
    print("revision", revision, "submitted", job["jobId"], file=sys.stderr)
    stages = [job["stage"]]
    check(call("start_csi", **start)["jobId"] == job["jobId"], "Retry produced a second job")
    deadline = time.monotonic() + 300
    while True:
        job = call("job_status", projectId=pid, jobId=job["jobId"])
        if stages[-1] != job["stage"]:
            stages.append(job["stage"])
        if job["status"] in ("succeeded", "failed", "cancelled", "interrupted"):
            break
        check(time.monotonic() < deadline, f"Timeout. Check job {job['jobId']} before retrying.")
        time.sleep(.1)
    check(job["status"] == "succeeded", job)
    run = dict(projectId=pid, runId=job["runId"])
    result = call("get_result", **run)
    check(result["validationId"] == validation["validationId"] and result["sceneId"] == validation["sceneId"],
          "Wrong snapshot")
    link = dict(**run, apId="ap1", ueId="ue1")
    paths = call("get_link", **link, limit=2)
    cfr = call("get_cfr", **link, limit=2)
    return {"validation": validation, "job": job, "observedStages": stages, "result": result,
            "pathPage": paths, "cfrPage": cfr, "export": call("export_project", **identity)}


def example(workspace, modern):
    data = json.loads((ROOT / "examples/agent/ten-metres.json").read_text(encoding="utf-8"))
    revisions = []
    with connect(workspace, modern) as (call, tools):
        capabilities = call("capabilities")
        check(capabilities["engine"]["ready"], capabilities["engine"])
        pid = call("create_project", requestKey="example", model=data)["projectId"]
        check(call("list_projects")["projects"][0]["projectId"] == pid, "Project list mismatch")
        for revision in (1, 2, 3):
            if revision > 1:
                data = call("get_project", projectId=pid)["model"]
                if revision == 2:
                    data["blocks"][0]["northM"] = 0  # place the block across the LOS
                else:
                    data.update(blocks=[], template=dict(id="office", name="Office", east=5, north=0,
                                length=30, width=20, height=12, floors=3, layout="office"))
                    data["radio"].update(maxDepth=1, txArray=[2, 1], rxArray=[1, 2])
                    data["ues"].append(dict(id="ue2", eastM=4, northM=4, upM=1.5))
                updated = call("update_project", projectId=pid, expectedRevision=revision - 1, model=data)
                check(updated["revision"] == revision, "Unexpected revision")
            revisions.append(trace(call, pid, revision))

    first, blocked, office = revisions
    metrics = first["result"]["links"][0]
    power = 20 - 20 * math.log10(4 * math.pi * 10 * 3.5e9 / 299_792_458)
    delay = 10 / 299_792_458 * 1e9
    check(metrics["state"] == "LOS" and metrics["numPaths"] == 1, metrics)
    check(abs(metrics["totalRxPowerDbm"] - power) < .01, "Friis check failed")
    check(abs(metrics["firstArrivalDelayNs"] - delay) < .001, "Delay check failed")
    check(blocked["result"]["links"][0]["state"] == blocked["cfrPage"]["state"] == "NO_PATH"
          and not blocked["pathPage"]["paths"]
          and blocked["cfrPage"]["hFreqRealImag"] == [[0, 0], [0, 0]], "Unexpected blocked-link result")
    check(office["result"]["cfrShape"] == [1, 2, 2, 1, 2, 64], "Unexpected MIMO shape")
    with connect(workspace, not modern) as (call, reopened):
        check(tools == reopened, "Inconsistent discovery")
        original = call("get_result", projectId=pid, runId=first["job"]["runId"])
        check(original == first["result"], "Archival reread failed")
    return {"workspace": str(workspace), "projectId": pid, "tools": tools, "engine": capabilities["engine"],
            "initialProtocol": "2026-07-28" if modern else "2025-11-25", "reopenedWithOtherProtocol": True,
            "reference": {"friisDbm": power, "timeOfFlightNs": delay}, "revisions": revisions}


def brief(report):
    engine = report["engine"]
    print(f"{engine['engine']} {engine['sionnaRtVersion']} · {engine['variant']} · {len(report['tools'])} tools")
    print("projectId", report["projectId"])
    for row in report["revisions"]:
        run = row["result"]
        print(f"r{run['revision']}  {row['job']['status']}  runId {run['runId']}")
        for link in run["links"]:
            label = f"  {link['apId']} → {link['ueId']}  {link['state']}  {link['numPaths']} 径"
            if link["numPaths"]:
                label += f"  {link['totalRxPowerDbm']:.3f} dBm  首径 {link['firstArrivalDelayNs']:.3f} ns"
            print(label)
    print("PASS  自由空间功率与时延、遮挡、MIMO 形状和重启复读")
    print("工作区", report["workspace"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, help="New absolute directory. Default: fresh retained temp folder.")
    parser.add_argument("--modern", action="store_true", help="Start with 2026 discovery, reopen with 2025 initialize.")
    parser.add_argument("--brief", action="store_true", help="Show a short terminal summary instead of the full JSON.")
    args = parser.parse_args()
    path = args.workspace or Path(mkdtemp(prefix="studio-mcp-"))
    sys.path.insert(0, str(ROOT))
    from backend.archive_fs import Directory, agent_root
    try:
        path = agent_root(path)
        if Directory.open(path).names():
            parser.error("Use a new empty absolute directory for this demonstration.")
    except FileNotFoundError:
        pass
    except OSError:
        parser.error("Use a new empty absolute directory without links for this demonstration.")
    print("Workspace:", path, file=sys.stderr)
    report = example(path, args.modern)
    if args.brief:
        brief(report)
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
