"""Small, verified reads from the same immutable archive that Studio opens."""
from __future__ import annotations

from dataclasses import asdict
import json
import math
import zlib
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import UUID
import zipfile

import numpy as np

from ..archive_fs import Directory, agent_root
from ..csi_replay import check_meshes
from ..csi_runs import CsiRunRequest, _REPLAY_MODULES, _json_bytes, resolve_inputs
from ..csi_store import ArchivedCsiRun, CsiRunStore, verify_tree
from ..scene_build import MATERIAL_MAP
from .contract import AgentError, Link, Paths, Run, Scene, Spectrum
from .model import canonical, compile_request, project_document, validation_id
from .workspace import Workspace, invalid_storage, not_found, review_row


def _metrics(raw: dict) -> dict:
    # Studio's solver uses -200 dBm as an internal sentinel on a missing link.
    if not raw["numPaths"]:
        return {"state": "NO_PATH", "numPaths": 0, "totalRxPowerDbm": None, "firstArrivalDelayNs": None,
                "rmsDelaySpreadNs": None, "strongestPathPowerDbm": None}
    return {"state": raw["losStatus"], "numPaths": raw["numPaths"], "totalRxPowerDbm": raw["totalRxPowerDbm"],
            "firstArrivalDelayNs": raw["firstArrivalDelayNs"],
            "rmsDelaySpreadNs": raw["rmsDelaySpreadNs"] if raw.get("rmsDelaySpreadValid", True) else None,
            "strongestPathPowerDbm": raw["strongestPathPowerDbm"]}


_DATA_ERRORS = (KeyError, IndexError, TypeError, ValueError, AttributeError, OSError,
                  EOFError, zipfile.BadZipFile, zlib.error, OverflowError, RecursionError, RuntimeError)
ARCHIVE_ERRORS = (AgentError, *_DATA_ERRORS)

# SHA-256 of canonical {portable Python path: file SHA-256}. In particular,
# only the exact round7 code set predates archive_fs. Never import these files.
_LEGACY_CODE = {
    "b02183efc5eb861a2511a74cd37eef67355aaa971ca7fdf62a45aa8548c58ce6",  # round7
    "5fe7c417ddcc918119b0043cf8b50ed22f6b62d24aaaa9db63705b1930b34308",  # round8
}


def _check_code(files):
    code = {k: v for k, v in files.items() if k.endswith(".py")}
    if sha256(canonical(code).encode()).hexdigest() in _LEGACY_CODE:
        return
    local = Path(__file__).resolve().parents[1]
    expected = {f"backend/{m}.py": sha256((local / f"{m}.py").read_bytes()).hexdigest()
                for m in _REPLAY_MODULES}
    expected["replay_csi.py"] = sha256((local / "csi_replay.py").read_bytes()).hexdigest()
    if code != expected:
        raise ValueError("Unknown or incomplete replay implementation")


# Minimum common portable replay inventory for the original and current agent.
# Newer runs also declare extra modules, meshes and previews. Verify all declared entries.
_REQUIRED = frozenset({
    "csi.npz", "request.json", "scene.xml", "replay_csi.py", "README.md", "requirements.txt",
    "backend/__init__.py", "backend/csi_runs.py", "backend/models.py", "backend/scene_build.py",
    "backend/solver.py", "backend/foliage.py", "backend/handover.py", "backend/solver_runtime.py",
    "backend/runtime_env.py",
})


def _verified_inputs(record: ArchivedCsiRun, summary: dict) -> tuple[dict, dict]:
    """Cross-check the portable and local records before trusting either file inventory."""
    manifest = record.verified_manifest()
    for key in ("projectId", "runId", "shape", "txIds", "rxIds", "sceneId", "mode", "output",
                "solverRuntime", "carrierFrequencyGhz", "normalizeDelays", "subcarrierSpacing",
                "numSubcarriers", "timeSeconds", "frequenciesHz", "rxPositions", "rxVelocities", "txPositions",
                "pathCount", "archiveBytes"):
        if manifest[key] != summary[key]:
            raise ValueError("CSI manifest mismatch")
    files, local = manifest["files"], record.index["files"]
    if (not isinstance(files, dict) or not isinstance(local, dict) or not _REQUIRED.issubset(files)
            or not {"summary.json", "manifest.json", "preview.zip"}.issubset(local)
            or not files.keys().isdisjoint(local) or "index.json" in files or "index.json" in local):
        raise ValueError("Incomplete or conflicting archive inventories")
    _check_code(files)
    saved = json.loads(record.verified_bytes("request.json", files))
    resolved = saved.pop("resolved")
    req = CsiRunRequest.model_validate(saved)
    expected = resolve_inputs(req)
    moving = req.mode == "trajectory"

    def positions(values):
        return [[v] for v in values] if moving else [values]

    settings = {k: v for k, v in saved.items() if k != "buildings"}
    origin = summary["agentSource"]
    if (saved["projectId"] != summary["projectId"] or manifest["settings"] != settings
            or saved["mode"] != summary["mode"] or saved["output"] != summary["output"]
            or req.normalizeDelays != summary["normalizeDelays"] or req.freqGhz != summary["carrierFrequencyGhz"]
            or req.subcarrierSpacing != summary["subcarrierSpacing"] or req.numSubcarriers != summary["numSubcarriers"]
            or summary["txIds"] != [tx.id for tx in req.txs] or summary["rxIds"] != [rx.id for rx in req.rxs]
            or summary["txPositions"] != [spec.pos for spec in expected.tx_specs]
            or summary["rxPositions"] != positions(expected.rx_positions)
            or summary["rxVelocities"] != positions(expected.rx_velocities)
            or summary["timeSeconds"] != expected.time_seconds
            or canonical(resolved) != canonical(json.loads(_json_bytes(asdict(expected))))
            or (not moving and validation_id(saved, origin["revision"], summary["sceneId"], summary["solverRuntime"])
                != origin["validationId"])):
        raise ValueError("Conflicting archived inputs, runtime or validation receipt")
    return files, saved


def _verify_measurements(record, summary, files, rows):
    """Reconcile each reported link against the actual mask and preview, including weak APs."""
    shape = tuple(summary["shape"])
    times, receivers, _, transmitters, _, bins = shape
    slots = summary["pathCount"]
    mask_shape = (times, receivers, transmitters, slots)
    payload = record.verified_bytes("csi.npz", files)
    if len(payload) != summary["archiveBytes"]:
        raise ValueError("CSI byte count mismatch")
    with np.load(BytesIO(payload), allow_pickle=False) as data:
        for key, field in (("tx_ids", "txIds"), ("rx_ids", "rxIds"), ("tx_positions", "txPositions"),
                           ("rx_positions", "rxPositions"), ("rx_velocities", "rxVelocities"),
                           ("time_seconds", "timeSeconds"), ("frequencies", "frequenciesHz"),
                           ("normalize_delays", "normalizeDelays"), ("subcarrier_spacing", "subcarrierSpacing")):
            if data[key].tolist() != summary[field]:
                raise ValueError("CSI axis metadata mismatch")
        valid = data["valid_paths"]
        if (valid.shape != mask_shape or valid.dtype != bool or len(data["frequencies"]) != bins
                or data["carrier_frequency"].item() != summary["carrierFrequencyGhz"] * 1e9):
            raise ValueError("CSI axes mismatch")
        for k, dims, dtype in (("a", shape[:-1] + (slots,), np.complex64),
                               ("h_freq", shape, np.complex64), ("tau_geometric", mask_shape, np.float32)):
            values = data[k]
            if values.shape != dims or values.dtype != dtype or not np.isfinite(values).all():
                raise ValueError("Invalid CSI tensor")
            del values
    counts = valid.sum(axis=-1)
    with zipfile.ZipFile(BytesIO(record.verified_bytes("preview.zip"))) as preview:
        if len(preview.namelist()) != counts.size:
            raise ValueError("Incomplete previews")
        for i, r, t in np.ndindex(counts.shape):
            entry = json.loads(preview.read(f"{i}/{r}/{t}.json"))
            metrics = entry["metrics"]
            if metrics["numPaths"] != counts[i, r, t]:
                raise ValueError("Path count mismatch")
            if rows is not None:
                link = rows[i][t]
                if (link.numPaths != metrics["numPaths"]
                        or link.receivedPowerDbm != metrics["totalRxPowerDbm"]):
                    raise ValueError("Archived A3 measurements disagree")
            if i == 0:
                link = summary["links"][r * transmitters + t]
                if (link["metrics"] != metrics or link["txId"] != summary["txIds"][t]
                        or link["rxId"] != summary["rxIds"][r]):
                    raise ValueError("CSI link mismatch")


def _verify_archive(record: ArchivedCsiRun, summary: dict, request=None, *, work=None):
    files, saved = _verified_inputs(record, summary)
    if summary["mode"] == "trajectory":
        from .trajectory import verify_plan
        plan = verify_plan(work, summary, saved)
        request = plan[0]
    else:
        plan = None
    if saved != request.model_dump(mode="json"):
        raise ValueError("Archived inputs differ from this revision")
    expected = [len(summary["timeSeconds"]), len(request.rxs), math.prod(request.rxs[0].antennaArraySize),
                len(request.txs), math.prod(request.txs[0].antennaArraySize), request.numSubcarriers]
    if summary["shape"] != expected:
        raise ValueError("Incorrect channel dimensions")
    check_meshes(record.verified_bytes("scene.xml", files), files)
    _verify_measurements(record, summary, files, plan[1] if plan else None)
    raw_index = (record.storage / "index.json").read_bytes()
    if (json.loads(raw_index) != record.index
            or any(record.index[k] != summary[k] for k in ("mode", "sceneId", "txIds", "rxIds", "timeSeconds"))):
        raise ValueError("Archive index mismatch")
    verify_tree(record.storage, {**files, **record.index["files"], "index.json": sha256(raw_index).hexdigest()})
    return plan


def verify_run(work, pid, name, origin, mode):
    record = work.runs.get(UUID(pid), name)
    if record is None:
        raise ValueError("Missing record")
    summary = record.verified_summary()
    if summary.get("agentSource") != origin or summary["mode"] != mode:
        raise ValueError("Incorrect origin")
    request = None
    if mode == "static":
        model = work.read(pid, origin["revision"])["model"]
        request = compile_request(pid, Scene.model_validate_json(model))
    return summary, _verify_archive(record, summary, request, work=work)


def committed_runs(work: Workspace, pid: str, origin: dict) -> list[str]:
    """Only exact, unique, checksummed published matches. Never promote a stage."""
    try:
        folder = work.runs.project(UUID(pid))
        names = folder.names()
    except (ValueError, OSError):
        return []
    mode = "trajectory" if "." in origin["validationId"] else "static"
    matches = []
    for name in names:
        try:
            verify_run(work, pid, name, origin, mode)
            matches.append(name)
        except ARCHIVE_ERRORS:
            continue
    folder.check()
    return matches


def review_document(root: Path, identity: dict) -> dict:
    """Read the existing v5 document only when the receipt, archive and revision agree."""
    args = Run.model_validate(identity)
    try:
        folder = Directory.open(agent_root(root))
        row = review_row(folder, args.projectId, args.runId)
        exports, history = folder.child("exports"), folder.child("runs")
        source = exports / f"{args.projectId}-r{row['revision']}.json"
        if not source.is_file():
            raise AgentError("EXPORT_REQUIRED", f"Call studio_export_project on revision {row['revision']} first.")
    except OSError as exc:
        raise invalid_storage() from exc
    spec = Scene.model_validate_json(row["model"])
    request = compile_request(args.projectId, spec)
    model = project_document(spec, request, row["saved"])
    if source.read_bytes() != (canonical(model) + "\n").encode():
        raise AgentError("EXPORT_CONFLICT", "The exported project does not match this saved revision.")
    try:
        record = CsiRunStore(history).get(UUID(args.projectId), args.runId)
        if record is None:
            raise ValueError("Missing summary")
        summary = record.verified_summary()
        origin = {"jobId": row["job"], "revision": row["revision"], "validationId": row["validation"]}
        if summary.get("agentSource") != origin or summary["mode"] != "static":
            raise ValueError("Wrong job or revision")
        _verify_archive(record, summary, request)
        exports.check()
        history.check()
    except ARCHIVE_ERRORS as exc:
        raise AgentError("ARCHIVE_INVALID", "Cannot confirm the selected archived inputs and outputs.") from exc
    return model


def _materials(path: dict) -> dict:
    kinds, values, order = path.get("interactionKinds"), path.get("materialsReached"), path["order"]
    if order == 0 and not kinds:
        return {"materials": [], "materialStatus": "not_applicable"}
    if (path.get("materialSource") == "sionna_scene_object" and isinstance(values, list)
            and isinstance(kinds, list) and len(values) == len(kinds) == order
            and all(k in ("specular", "diffuse", "refraction") for k in kinds)
            and all(isinstance(v, str) and v in MATERIAL_MAP for v in values)):
        return {"materials": values, "materialStatus": "resolved"}
    return {"materials": [], "materialStatus": "unknown"}


def _paths(args: Paths, record: ArchivedCsiRun) -> dict:
    preview = record.preview(0, args.apId, args.ueId, all_paths=True, verify=True)
    paths = sorted(preview["paths"], key=lambda r: -r["receivedPowerDbm"])
    if len(paths) != preview["metrics"]["numPaths"]:
        raise ValueError("Incomplete archived path list")
    if args.offset > len(paths):
        raise AgentError("OUT_OF_RANGE", "Use a path offset no greater than numPaths.")
    stop = min(len(paths), args.offset + args.limit)
    return {"metrics": _metrics(preview["metrics"]), "offset": args.offset,
            "nextOffset": stop if stop < len(paths) else None, "delayReference": "absolute",
            "paths": [{"powerRank": i + 1, "pathId": r["id"], "type": r["type"], "order": r["order"],
                       "distanceM": r["distance"], "delayNs": r["delayNs"], "receivedPowerDbm": r["receivedPowerDbm"],
                       "interactions": r["interactionKinds"], **_materials(r), "pointsEnuM": r["points"]}
                      for i, r in enumerate(paths[args.offset:stop], args.offset)]}


def _spectrum(args: Spectrum, record: ArchivedCsiRun, summary: dict, files: dict) -> dict:
    _, _, nr, _, nt, count = summary["shape"]
    if args.txPort >= nt or args.rxPort >= nr or args.offset >= count:
        raise AgentError("OUT_OF_RANGE", f"Use zero-based indices. rxPort < {nr}, txPort < {nt}, offset < {count}.")
    path = BytesIO(record.verified_bytes("csi.npz", files))
    tx, rx = summary["txIds"].index(args.apId), summary["rxIds"].index(args.ueId)
    raw = summary["links"][rx * len(summary["txIds"]) + tx]
    if (raw["txId"], raw["rxId"]) != (args.apId, args.ueId):
        raise ValueError("Inconsistent link order")
    metrics = _metrics(raw["metrics"])
    stop = min(count, args.offset + args.limit)
    with np.load(path, allow_pickle=False) as archive:
        h = archive["h_freq"]
        if list(h.shape) != summary["shape"] or h.dtype != np.complex64:
            raise ValueError("CFR tensor mismatch")
        values = h[0, rx, args.rxPort, tx, args.txPort, args.offset:stop]
        offsets = archive["frequencies"][args.offset:stop]
        if offsets.tolist() != summary["frequenciesHz"][args.offset:stop] or not np.isfinite(values).all():
            raise ValueError("Invalid CFR values")
    return {"state": metrics["state"], "numPaths": metrics["numPaths"],
            "txPort": args.txPort, "rxPort": args.rxPort, "offset": args.offset,
            "nextOffset": stop if stop < count else None, "numSubcarriers": count,
            "delayReference": "first_arrival_per_link" if summary["normalizeDelays"] else "absolute",
            "frequencyOffsetsHz": offsets.tolist(), "hFreqRealImag": [[float(x.real), float(x.imag)] for x in values]}


def read_result(work: Workspace, args: Run) -> dict:
    row = work.db.execute("SELECT * FROM jobs WHERE project=? AND run=? AND state='succeeded'",
                          (args.projectId, args.runId)).fetchone()
    if row is None:
        raise not_found()
    try:
        record = work.runs.get(UUID(args.projectId), args.runId)
        if record is None:
            raise ValueError("Missing archived run")
        summary = record.verified_summary()
        origin = {"jobId": row["job"], "revision": row["revision"], "validationId": row["validation"]}
        if summary.get("agentSource") != origin or summary["mode"] != "static":
            raise ValueError("Archived provenance mismatch")
        files, _ = _verified_inputs(record, summary)
        result = {"projectId": args.projectId, "runId": args.runId, **origin, "sceneId": summary["sceneId"],
                  "carrierFrequencyGhz": summary["carrierFrequencyGhz"], "sampleIndex": 0}
        if isinstance(args, Link):
            if args.apId not in summary["txIds"] or args.ueId not in summary["rxIds"]:
                raise AgentError("LINK_NOT_FOUND", "Use AP and UE IDs from this run, not from a later project revision.")
            page = _paths(args, record) if isinstance(args, Paths) else _spectrum(args, record, summary, files)
            return {**result, "apId": args.apId, "ueId": args.ueId, **page}
        links = [{"apId": item["txId"], "ueId": item["rxId"], **_metrics(item["metrics"])}
                 for item in summary["links"]]
        return {**result, "mode": "static", "createdAtUtc": summary["createdAtUtc"], "runtime": summary["solverRuntime"],
                "cfrShape": summary["shape"], "cfrAxes": ["time", "ue", "rxPort", "ap", "txPort", "subcarrier"],
                "apIds": summary["txIds"], "ueIds": summary["rxIds"], "normalizeDelays": summary["normalizeDelays"],
                "subcarrierSpacingHz": summary["subcarrierSpacing"], "links": links}
    except _DATA_ERRORS as e:
        raise AgentError("ARCHIVE_INVALID", "The archived record is missing, inconsistent or damaged. No data returned.") from e
