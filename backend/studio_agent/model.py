"""Compile a local model once for both the real CSI request and the v5 Studio document."""
from __future__ import annotations

from hashlib import sha256
import json
import math
from uuid import UUID

import numpy as np

from ..building_generator import generate_building
from ..csi_runs import CsiRunRequest
from ..models import BuildingFootprint, ENUVector, GeoAnchor, Receiver, SolverOptions, Transmitter
from ..scene_build import compile_scene
from ..solver import _device_positions
from ..solver_runtime import solver_runtime
from .contract import AgentError, Block, Device, Scene

# Synthetic local origin. The same projection as src/utils.ts, with latitude=longitude=0.
ANCHOR = GeoAnchor(latitude=0, longitude=0)


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _lat_lon(p: ENUVector) -> dict:
    return {"lat": p.y / 110574, "lon": p.x / 111320}


def _block(box: Block) -> BuildingFootprint:
    vertices = [ENUVector(x=box.eastM + x * box.lengthM / 2, y=box.northM + y * box.widthM / 2, z=0)
                for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
    return BuildingFootprint(id=box.id, name=box.id, enuPoints=vertices, points=list(map(_lat_lon, vertices)),
                             height=box.heightM, category="building", kind="building", source="manual",
                             material=box.material, rfRole="surface", type="building")


def _device(d: Device, array: list[int]) -> dict:
    center = ENUVector(x=d.eastM, y=d.northM, z=d.upM)
    pos = _lat_lon(center)
    return dict(id=d.id, name=d.id, enu=center, latitude=pos["lat"], longitude=pos["lon"],
                height=d.upM, heightReference="enu", antennaArraySize=tuple(array))


def compile_request(pid: str, spec: Scene) -> CsiRunRequest:
    r = spec.radio
    objects = [_block(b) for b in spec.blocks]
    if spec.template:
        for part in generate_building(spec.template).objects:
            part.points = list(map(_lat_lon, part.enuPoints))
            objects.append(part)
    options = SolverOptions(los=True, specularReflection=r.maxDepth > 0, refraction=r.refraction,
                            txPattern=r.txPattern, rxPattern=r.rxPattern, pathSeed=r.pathSeed,
                            pathSamplesPerSource=r.pathSamplesPerSource)
    return CsiRunRequest(
        projectId=UUID(pid), mode="static", output="cir_cfr", buildings=objects, anchor=ANCHOR,
        txs=[Transmitter(**_device(d, r.txArray), powerDbm=d.powerDbm,
                         beamsteeringAzimuth=d.azimuthDeg, beamsteeringElevation=d.elevationDeg) for d in spec.aps],
        rxs=[Receiver(**_device(d, r.rxArray)) for d in spec.ues], options=options,
        freqGhz=r.carrierFrequencyGhz, maxDepth=r.maxDepth, numSubcarriers=r.numSubcarriers,
        subcarrierSpacing=r.subcarrierSpacingKhz * 1000, normalizeDelays=r.normalizeDelays,
        systemBandwidthMhz=r.systemBandwidthMhz, noiseFigureDb=r.noiseFigureDb,
    )


def project_document(spec: Scene, req: CsiRunRequest, saved_at: str) -> dict:
    # Match the same projection and hidden defaults used on the browser import path.
    data = req.model_dump(mode="json", exclude_none=True)
    state = {
        "scene": {"coordinateFrame": "ENU_m", "anchor": data["anchor"], "name": spec.name,
                  "buildings": data["buildings"], "hiddenLayers": []},
        "devices": {"transmitters": data["txs"], "receivers": data["rxs"], "activeTxId": req.txs[0].id,
                    "activeRxId": req.rxs[0].id, "fronthaulMbpsByTxId": {}},
        "solver": {"carrierFrequencyGhz": req.freqGhz, "maxDepth": req.maxDepth,
                   "options": data["options"], "materialConfigs": {}},
        "csi": {"numSubcarriers": req.numSubcarriers, "subcarrierSpacingKhz": spec.radio.subcarrierSpacingKhz,
                "normalizeDelays": req.normalizeDelays},
        "coverage": {"metric": "power", "region": None, "floorId": None, "thresholdDb": None,
                     "bandwidthMhz": req.systemBandwidthMhz, "noiseFigureDb": req.noiseFigureDb,
                     "heightM": 1.5, "gridStepM": 5, "samplesPerTx": 100000, "seed": 42},
        "mobility": {"trajectoriesByRxId": {}, "waypointFrameByRxId": {}, "combineMode": "best_server",
                     "handover": {"hysteresisDb": 3, "timeToTriggerMs": 160}, "speedKmh": 30, "intervalMs": 100},
        "display": {"workspace": "preview", "activeMode": "link", "showOutlines": True,
                    "showRaysOnHeatmap": False, "radioMapColormap": "viridis",
                    "radioMapAutoRange": True, "radioMapVmin": -120, "radioMapVmax": -30},
    }
    return {"format": "SionnaRTStudio Project", "schemaVersion": 5, "projectId": data["projectId"],
            "savedAtUtc": saved_at, "state": state}


def engine_info() -> dict:
    try:
        from .. import rt_bootstrap  # noqa: F401  selects variant before the first Sionna import
        from sionna.rt import PathSolver  # noqa: F401  a Mitsuba-only environment cannot trace CSI
        return solver_runtime()
    except (ImportError, RuntimeError, ValueError, OSError) as e:
        raise AgentError("ENGINE_UNAVAILABLE", "Check the local Sionna RT environment and selected Mitsuba variant.") from e


def validation_id(request: dict, revision: int, scene_id: str, runtime: dict) -> str:
    """Bind a receipt to the exact preflight, including the runtime used at that time."""
    signature = {"request": request, "revision": revision, "sceneId": scene_id, "runtime": runtime}
    return sha256(canonical(signature).encode()).hexdigest()


def validate_model(req: CsiRunRequest, revision: int, spec: Scene) -> dict:
    runtime = engine_info()
    scene = compile_scene(req.buildings, req.freqGhz, req.materials)
    inspection = scene.inspect(req.buildings, include_meshes=False)
    issues = []
    objects = []
    block_index = {block.id: i for i, block in enumerate(spec.blocks)}
    for item in inspection["objects"]:
        if item["status"] == "visual":
            continue
        if item["status"] != "physical" or item["issues"]:
            field = "/model/template"
            if item["id"] in block_index:
                i = block_index[item["id"]]
                field = f"/model/blocks/{i}"
                if spec.blocks[i].material != item.get("material"):
                    field += "/material"
            issues.append({"field": field, "objectId": item["id"],
                           "reason": " ".join(item["issues"]) or "Geometry skipped"})
        objects.append({"id": item["id"], "material": item.get("material")})
    devices = [*req.txs, *req.rxs]
    positions = _device_positions(devices, req.buildings, compiled=scene)
    # Generated walls can have openings. Use the actual solver triangles rather than
    # rejecting all points inside an office footprint. Solid blocks were checked on input.
    if any(b.kind == "mesh" for b in req.buildings):
        from trimesh.triangles import closest_point
        for ident, _, mesh in scene.meshes:
            for i, (dev, point) in enumerate(zip(devices, positions)):
                if not (np.all(point >= mesh.bounds[0] - .001) and np.all(point <= mesh.bounds[1] + .001)):
                    continue
                nearest = closest_point(mesh.triangles, np.broadcast_to(point, (len(mesh.faces), 3)))
                if np.min(np.linalg.norm(nearest - point, axis=1)) <= .001:
                    field = f"/model/aps/{i}" if i < len(req.txs) else f"/model/ues/{i - len(req.txs)}"
                    issues.append({"field": field, "deviceId": dev.id, "objectId": ident,
                                   "reason": f"Move the phase center of {dev.id} more than 1 mm off surface {ident}."})
    if issues:
        raise AgentError("INVALID_SCENE", "Correct skipped geometry, material substitutions or device placement.",
                         issues=issues[:12])
    links = len(req.txs) * len(req.rxs)
    ports = math.prod(req.txs[0].antennaArraySize) * math.prod(req.rxs[0].antennaArraySize)
    return {
        "projectId": str(req.projectId), "revision": revision,
        "validationId": validation_id(req.model_dump(mode="json"), revision, scene.scene_id, runtime),
        "sceneId": scene.scene_id, "geometryId": scene.geometry_id, "runtime": runtime,
        "physicalObjects": objects, "visualOnlyCount": len(req.buildings) - len(objects),
        "ground": "flat concrete at ENU z=0 m", "coordinateFrame": "ENU_m",
        "resolvedPositionsM": {d.id: pos for d, pos in zip(devices, positions)},
        "links": links, "mode": req.mode, "carrierFrequencyGhz": req.freqGhz, "maxDepth": req.maxDepth,
        "solverOptions": req.options.model_dump(mode="json"), "subcarrierSpacingHz": req.subcarrierSpacing,
        "numSubcarriers": req.numSubcarriers, "normalizeDelays": req.normalizeDelays,
        "cfrBytes": 8 * links * ports * req.numSubcarriers, "cirBytesPerPathSlot": links * (8 * ports + 5),
    }
