"""FastAPI app exposing exactly what the React frontend calls.

Core endpoints (camelCase JSON, matching src/types.ts):
  GET  /api/health
  POST /api/solve     {tx, rx, buildings, freqGhz} -> {paths, metrics}
  POST /api/radiomap  {tx, buildings, freqGhz, gridSize, gridHeight} -> RadioMapGrid
  POST /api/mobility  {txs, rx, buildings, waypoints, ...} -> {steps, execution}
  POST /api/csi-runs  static or trajectory inputs -> immutable CSI run summary
  POST /api/simulation-jobs/{csi|coverage}  -> queued simulation job
  POST /api/simulation-jobs/csi/refine -> new solve on part of an archived trajectory
  GET/DELETE /api/simulation-jobs/{jobId}  -> job status or cancellation
  GET  /api/csi-runs/{runId}/preview -> cached link paths and frequency response
  POST /api/csi-runs/{runId}/handover -> A3 trial using recorded per-AP measurements
  POST /api/csi-runs/{runId}/export  -> saved CSI + current fronthaul metadata
  POST /api/cir       link + OFDM grid -> CIR/CFR file
  POST /api/linkkpi   link + OFDM grid -> Shannon-capacity link KPIs
  POST /api/phyber    link + PUSCH config -> BER/BLER sweep job (optional PHY pkg)
  GET  /api/phyber/{jobId}  poll a running sweep -> progress/result
  POST /api/channel-grid  tx + receiver cells + OFDM grid -> ray-traced CFR file
  POST /api/scene-export  buildings + devices -> standalone Sionna RT scene ZIP
  POST /api/building-generate  building recipe -> editable floor-tagged meshes

Sionna RT runs on CUDA, Metal, or LLVM. Solves are serialized with a lock
because the Sionna/Mitsuba runtime is not re-entrant.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from tempfile import TemporaryFile
import threading
import time
import traceback
from typing import Literal
from uuid import UUID
import zipfile

import numpy as np

from .rt_bootstrap import GPU_VARIANTS as _GPU_VARIANTS, failures as _failures, mi

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic_core import to_json
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from .building_generator import GeneratedBuilding, generate_building
from .csi_runs import CsiExportRequest, CsiRun, CsiRunRequest, replay_handover, solve_csi_run
from .csi_appearance import Appearance
from .csi_store import ArchivedCsiRun, CsiCaptureRequest, CsiRefinementRequest, CsiRunStore, csi_runs_dir
from .csi_service import capture_archived_csi
from .csi_window import compare_window
from .linklevel import compute_link_kpis
from .linkphy import phy_available, run_pusch_ber_sweep
from .models import (
    BuildingFootprint,
    BuildingSpec,
    CIRRequest,
    CoveragePreflight,
    ChannelGridRequest,
    HandoverAnalysis,
    HandoverConfig,
    LinkKpiRequest,
    LinkKpiResponse,
    MobilityRequest,
    MobilityResponse,
    PhyBerJobStatus,
    PhyBerRequest,
    PhyBerResult,
    RadioMapGrid,
    RadioMapRequest,
    SceneExportRequest,
    SceneInspectionRequest,
    SolveRequest,
    SolveResponse,
)
from .scene_build import inspect_roofs, inspect_scene
from .scene_export import scene_export_zip
from .scene_import import MAX_UPLOAD, import_meshes
from .scene_package import read_scene_package
from .simulation_jobs import (
    JobKind, SimulationCancelled, SimulationJobConflict, SimulationJobContext, SimulationJobQueue,
    SimulationQueueFull, SOLVER_LOCK as _solve_lock,
)
from .solver_runtime import package_version, solver_runtime
from .version import APP_VERSION
from .solver import (
    _notebook_tau_shape,
    preflight_radiomap,
    solve_channel_grid,
    solve_cir,
    solve_link,
    solve_mobility,
    solve_radiomap,
)

app = FastAPI(title="SionnaRTStudio Backend", version=APP_VERSION)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_simulation_jobs = SimulationJobQueue(_solve_lock)
_last_solve: dict | None = None
_active_solve: dict | None = None


@contextmanager
def _track_solve(operation: str):
    """Record the operation while the caller owns the solver lock."""
    global _last_solve, _active_solve
    started = time.perf_counter()
    _active_solve = {"operation": operation, "status": "running",
                     "startedAt": datetime.now(timezone.utc).isoformat()}
    status, error = "succeeded", None
    try:
        yield
    except SimulationCancelled:
        status = "cancelled"
        raise
    except Exception as exc:
        status, error = "failed", str(exc)
        raise
    finally:
        _last_solve = {**_active_solve, "status": status, "error": error,
                       "finishedAt": datetime.now(timezone.utc).isoformat(),
                       "durationMs": (time.perf_counter() - started) * 1000}
        _active_solve = None


@contextmanager
def _solve_operation(operation: str):
    with _solve_lock, _track_solve(operation):
        yield


def _solve_error(exc: Exception, label: str) -> HTTPException:
    """Map a solver failure to an HTTP error.

    ValueError means the request itself was invalid (bad geometry, mismatched
    arrays, cell cap exceeded) → 400. Anything else is a server-side fault
    (GPU/Mitsuba/Sionna runtime) → 500.
    """
    traceback.print_exc()
    status = 400 if isinstance(exc, ValueError) else 500
    return HTTPException(status_code=status, detail=f"{label}: {exc}")


@app.get("/api/health")
def health() -> dict:
    phy = phy_available()
    return {
        "ok": True,
        "app": "SionnaRTStudio",
        "appVersion": app.version,
        "desktop": getattr(app.state, "desktop", False),
        "solver": "real ray tracing",
        **solver_runtime(),
        "gpu": mi.variant() in _GPU_VARIANTS,
        "fallbackReasons": _failures,
        "activeSolve": _active_solve,
        "lastSolve": _last_solve,
        "phy": phy,
        "sionnaPhyVersion": package_version("sionna") if phy else None,
    }


@app.post("/api/scene-inspection")
def api_scene_inspection(req: SceneInspectionRequest) -> dict:
    return inspect_scene(req.buildings, req.freqGhz, req.materials)


@app.post("/api/scene-roofs")
def api_scene_roofs(buildings: list[BuildingFootprint]) -> list[dict]:
    return inspect_roofs(buildings)


@app.post("/api/building-generate", response_model_exclude_none=True)
def api_generate_building(spec: BuildingSpec) -> GeneratedBuilding:
    return generate_building(spec)


@app.post("/api/mesh-import")
async def api_mesh_import(request: Request, filename: str = Query(max_length=255),
                          axes: Literal["enu", "y-up"] = "enu",
                          scale: float = Query(default=1.0, ge=0.000001, le=1_000_000),
                          material: str = "itu_concrete") -> dict:
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > MAX_UPLOAD:
            raise HTTPException(status_code=413, detail="Mesh upload exceeds 32 MiB.")
        payload.extend(chunk)
    try:
        return await run_in_threadpool(import_meshes, bytes(payload), filename, axes, scale, material)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/scene-package")
async def api_scene_package(request: Request) -> dict:
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > MAX_UPLOAD:
            raise HTTPException(status_code=413, detail="Scene package exceeds 32 MiB.")
        payload.extend(chunk)
    try:
        return await run_in_threadpool(read_scene_package, bytes(payload))
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/solve", response_model=SolveResponse)
def api_solve(req: SolveRequest) -> SolveResponse:
    try:
        with _solve_operation("link"):
            paths, metrics = solve_link(req)
        return SolveResponse(paths=paths, metrics=metrics)
    except Exception as exc:  # surface a clean error to the UI
        raise _solve_error(exc, "Link solve failed") from exc


@app.post("/api/radiomap/preflight", response_model=CoveragePreflight)
def api_radiomap_preflight(req: RadioMapRequest) -> CoveragePreflight:
    try:
        return preflight_radiomap(req)
    except Exception as exc:
        raise _solve_error(exc, "Coverage preflight failed") from exc


@app.post("/api/radiomap", response_model=RadioMapGrid)
def api_radiomap(req: RadioMapRequest) -> RadioMapGrid:
    try:
        with _solve_operation("coverage"):
            return solve_radiomap(req)
    except Exception as exc:
        raise _solve_error(exc, "Radio map failed") from exc


@app.post("/api/mobility", response_model=MobilityResponse)
def api_mobility(req: MobilityRequest) -> MobilityResponse:
    try:
        with _solve_operation("mobility"):
            started = time.perf_counter()
            steps, execution, handover = solve_mobility(req)
            execution["solveTimeMs"] = (time.perf_counter() - started) * 1000.0
        return MobilityResponse(steps=steps, execution=execution, handover=handover)
    except Exception as exc:
        raise _solve_error(exc, "Mobility solve failed") from exc


# Requests without a project ID retain the small process-local cache.
_csi_runs: dict[str, CsiRun] = {}
_csi_runs_lock = threading.Lock()
_MAX_CACHED_CSI_RUNS = 2
_csi_store = CsiRunStore(csi_runs_dir())


def _get_archived_run(project_id: UUID, run_id: str) -> ArchivedCsiRun:
    try:
        run = _csi_store.get(project_id, run_id)
    except (OSError, ValueError) as exc:
        raise _solve_error(RuntimeError(str(exc)), "CSI history could not be read") from exc
    if run is None:
        raise HTTPException(status_code=404, detail="CSI run was not found in this project's local history")
    return run


def _get_csi_run(run_id: str, project_id: UUID | None) -> CsiRun | ArchivedCsiRun:
    if project_id is not None:
        return _get_archived_run(project_id, run_id)
    with _csi_runs_lock:
        run = _csi_runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="This CSI run has expired. Compute it again in Simulation")
    return run


def _create_csi_run(req: CsiRunRequest, context: SimulationJobContext | None = None,
                    *, refinement: dict | None = None, appearance: Appearance = Appearance("geometry")) -> dict:
    checkpoint = context.checkpoint if context else None
    if isinstance(req, CsiCaptureRequest):
        if req.projectId is not None:
            appearance = Appearance.capture(req.sceneVisual, {obj.id for obj in req.buildings})
        # An explicit base model keeps GLB bytes out of request.json and replay metadata.
        req = CsiRunRequest(**{key: getattr(req, key) for key in CsiRunRequest.model_fields})
    if req.projectId is not None:
        return capture_archived_csi(_csi_store, req, context, refinement=refinement, appearance=appearance)
    else:
        run = solve_csi_run(req, checkpoint=checkpoint)
        try:
            if context is not None:
                context.commit()
        except SimulationCancelled:
            run.directory.cleanup()
            raise
        with _csi_runs_lock:
            _csi_runs[run.summary["runId"]] = run
            if len(_csi_runs) > _MAX_CACHED_CSI_RUNS:
                _csi_runs.pop(next(iter(_csi_runs)))
    return run.summary


@app.post("/api/csi-runs")
def api_csi_run(req: CsiCaptureRequest) -> dict:
    try:
        with _solve_operation("csi"):
            return _create_csi_run(req)
    except Exception as exc:
        raise _solve_error(exc, "CSI calculation failed") from exc


def _submit_simulation_job(kind: JobKind, req: CsiRunRequest | CsiRefinementRequest | RadioMapRequest, job_id: UUID | None,
                           calculate: Callable[[SimulationJobContext], object]) -> dict:
    def run(context: SimulationJobContext) -> object:
        with _track_solve(kind):
            return calculate(context)

    fingerprint = sha256(req.model_dump_json().encode()).hexdigest() if job_id else None
    try:
        return _simulation_jobs.submit(kind, run, job_id=job_id, fingerprint=fingerprint)
    except SimulationQueueFull as exc:
        raise HTTPException(status_code=429, detail="Simulation queue is full. Wait for a job to finish or cancel a queued job.") from exc
    except SimulationJobConflict as exc:
        raise HTTPException(status_code=409, detail="This job ID already belongs to a different simulation request.") from exc


_JOB_RESPONSE_HEADERS = {"Cache-Control": "no-store"}


def _encode_simulation_job(job: dict, status_code: int = 200) -> Response:
    return Response(content=to_json(job), status_code=status_code, media_type="application/json",
                    headers=_JOB_RESPONSE_HEADERS)


@app.post("/api/simulation-jobs/csi", status_code=202)
def api_start_csi_job(req: CsiCaptureRequest, jobId: UUID | None = None) -> Response:
    job = _submit_simulation_job("csi", req, jobId, lambda context: _create_csi_run(req, context))
    return _encode_simulation_job(job, status_code=202)


@app.post("/api/simulation-jobs/csi/refine", status_code=202)
def api_start_csi_refinement(plan: CsiRefinementRequest, jobId: UUID | None = None) -> Response:
    source = _get_archived_run(plan.projectId, plan.parentRunId)
    try:
        request, metadata = source.refinement(plan)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OSError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=409, detail="The saved trajectory inputs are incomplete or unreadable.") from exc
    def calculate(context: SimulationJobContext) -> dict:
        appearance = source.read_appearance({obj.id for obj in request.buildings})
        return _create_csi_run(request, context, refinement=metadata, appearance=appearance)

    job = _submit_simulation_job("csi", plan, jobId, calculate)
    return _encode_simulation_job(job, status_code=202)


@app.post("/api/simulation-jobs/coverage", status_code=202)
def api_start_coverage_job(req: RadioMapRequest, jobId: UUID | None = None) -> Response:
    def calculate(context: SimulationJobContext) -> RadioMapGrid:
        result = solve_radiomap(req, checkpoint=context.checkpoint)
        context.commit()
        return result

    job = _submit_simulation_job("coverage", req, jobId, calculate)
    return _encode_simulation_job(job, status_code=202)


async def _simulation_job_response(job: dict | None) -> Response:
    if job is None:
        raise HTTPException(status_code=404, detail="Simulation job was not found or has expired.",
                            headers=_JOB_RESPONSE_HEADERS)
    if job["result"] is None:
        return _encode_simulation_job(job)
    # A completed coverage grid may contain 250,000 cells. Encode the entire
    # body off the event loop so other polls and cancellation remain responsive.
    return await run_in_threadpool(_encode_simulation_job, job)


@app.get("/api/simulation-jobs/{job_id}")
async def api_simulation_job_status(job_id: UUID) -> Response:
    return await _simulation_job_response(_simulation_jobs.get(str(job_id)))


@app.delete("/api/simulation-jobs/{job_id}")
async def api_simulation_job_cancel(job_id: UUID) -> Response:
    return await _simulation_job_response(_simulation_jobs.cancel(str(job_id)))


@app.get("/api/projects/{project_id}/csi-runs")
def api_csi_history(project_id: UUID) -> list[dict]:
    try:
        return _csi_store.list(project_id)
    except (OSError, ValueError) as exc:
        raise _solve_error(RuntimeError(str(exc)), "CSI history could not be read") from exc


@app.get("/api/projects/{project_id}/csi-runs/{run_id}")
def api_csi_history_detail(project_id: UUID, run_id: str) -> dict:
    run = _get_archived_run(project_id, run_id)
    try:
        return run.detail()
    except (OSError, ValueError) as exc:
        raise _solve_error(RuntimeError(str(exc)), "CSI run snapshot could not be read") from exc


@app.get("/api/csi-runs/{run_id}/preview")
def api_csi_preview(run_id: str, txId: str, rxId: str, sampleIndex: int = 0,
                    projectId: UUID | None = None, allPaths: bool = False) -> dict:
    run = _get_csi_run(run_id, projectId)
    try:
        return run.preview(sampleIndex, txId, rxId, all_paths=allPaths)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (OSError, zipfile.BadZipFile, KeyError) as exc:
        raise _solve_error(exc, "CSI run preview could not be read") from exc


@app.post("/api/csi-runs/{run_id}/handover", response_model=HandoverAnalysis)
def api_csi_handover(run_id: str, config: HandoverConfig, projectId: UUID | None = None) -> HandoverAnalysis:
    run = _get_csi_run(run_id, projectId)
    try:
        return replay_handover(run.summary, config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise _solve_error(exc, "CSI run summary could not be read") from exc


@app.post("/api/projects/{project_id}/csi-runs/{run_id}/handover-window")
def api_csi_handover_window(project_id: UUID, run_id: str, config: HandoverConfig) -> dict:
    """Resolve the source from the saved child, never from a caller-supplied second run."""
    try:
        local = _get_archived_run(project_id, run_id).verified_summary()
        meta = local.get("refinement")
        if not isinstance(meta, dict) or not isinstance(meta.get("parentRunId"), str):
            raise HTTPException(status_code=400, detail="Select a saved local trajectory refinement")
        parent = _get_archived_run(project_id, meta["parentRunId"]).verified_summary()
        return compare_window(parent, local, config)
    except (OSError, ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
        raise HTTPException(status_code=409, detail="Recorded trajectories are incomplete or cannot be aligned") from exc


@app.post("/api/csi-runs/{run_id}/export")
def api_csi_export(run_id: str, req: CsiExportRequest, projectId: UUID | None = None) -> StreamingResponse:
    run = _get_csi_run(run_id, projectId)
    archive = TemporaryFile()
    try:
        fronthaul = req.fronthaulMbpsByTxId if "fronthaulMbpsByTxId" in req.model_fields_set else None
        run.write_export(archive, fronthaul)
        length = archive.tell()
        archive.seek(0)
        filename = f"sionna_rt_csi_{run.summary['mode']}_{run_id[:8]}.zip"
    except Exception as exc:
        archive.close()
        raise _solve_error(exc, "CSI export failed") from exc

    return StreamingResponse(iter(lambda: archive.read(1024 * 1024), b""), media_type="application/zip",
                             background=BackgroundTask(archive.close),
                             headers={"Cache-Control": "no-store", "Content-Length": str(length),
                                      "Content-Disposition": f'attachment; filename="{filename}"'})


# ── PHY BER/BLER background job (Tier 2) ────────────────────────────────────
# One job at a time: the sweep is CPU-bound for minutes and the UI polls it.
_phy_jobs: dict[str, dict] = {}
_phy_jobs_lock = threading.Lock()


def _phy_job_worker(job_id: str, req: PhyBerRequest) -> None:
    job = _phy_jobs[job_id]

    def set_progress(fraction: float, message: str) -> None:
        job["progress"] = float(fraction)
        job["message"] = message

    try:
        set_progress(0.0, "Ray tracing the link (GPU)")
        with _solve_operation("phy-channel"):  # RT solve only; the CPU sweep runs unlocked
            cir = solve_cir(req)
        snr_points: list[float] = []
        snr = req.snrMinDb
        while snr <= req.snrMaxDb + 1e-9:
            snr_points.append(round(snr, 6))
            snr += req.snrStepDb
        result = run_pusch_ber_sweep(
            cir,
            mcs_index=req.mcsIndex, num_prb=req.numPrb,
            snr_points_db=snr_points, slots_per_point=req.slotsPerPoint,
            seed=req.seed, progress=set_progress,
        )
        job["result"] = result
        job["status"] = "done"
    except Exception as exc:
        traceback.print_exc()
        job["status"] = "error"
        job["message"] = f"PHY sweep failed: {exc}"


@app.post("/api/phyber", response_model=PhyBerJobStatus)
def api_phyber_start(req: PhyBerRequest) -> PhyBerJobStatus:
    """Start a BER/BLER-vs-Eb/N0 sweep of the active link (background job)."""
    if not phy_available():
        raise HTTPException(
            status_code=400,
            detail="Sionna PHY is not installed — "
                   "pip install -r backend/requirements-phy.txt",
        )
    with _phy_jobs_lock:
        if any(j["status"] == "running" for j in _phy_jobs.values()):
            raise HTTPException(status_code=409, detail="A PHY sweep is already running")
        job_id = f"phy_{int(time.time() * 1000)}"
        _phy_jobs[job_id] = {"status": "running", "progress": 0.0,
                             "message": "Queued", "result": None}
    threading.Thread(target=_phy_job_worker, args=(job_id, req), daemon=True).start()
    return PhyBerJobStatus(jobId=job_id, status="running", progress=0.0, message="Queued")


@app.get("/api/phyber/{job_id}", response_model=PhyBerJobStatus)
def api_phyber_status(job_id: str) -> PhyBerJobStatus:
    job = _phy_jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Unknown PHY job {job_id}")
    result = PhyBerResult(**job["result"]) if job["result"] else None
    return PhyBerJobStatus(jobId=job_id, status=job["status"],
                           progress=job["progress"], message=job["message"],
                           result=result)


@app.post("/api/linkkpi", response_model=LinkKpiResponse)
def api_linkkpi(req: LinkKpiRequest) -> LinkKpiResponse:
    """Shannon-capacity KPIs for one link from its ray-traced CFR (Tier 1 —
    pure NumPy on the solve_cir output, no PHY package)."""
    try:
        with _solve_operation("link-kpi"):
            data = solve_cir(req)
        # KPI reduction is plain NumPy — no GPU/Mitsuba, so run outside the lock.
        kpis = compute_link_kpis(
            data["h"], data["frequencies"], data["num_tx_ant"],
            tx_power_dbm=req.tx.powerDbm,
            subcarrier_spacing=req.subcarrierSpacing,
            num_subcarriers=data["num_subcarriers"],
            noise_figure_db=req.noiseFigureDb,
            snr_override_db=req.snrOverrideDb,
        )
        return LinkKpiResponse(**kpis)
    except Exception as exc:
        raise _solve_error(exc, "Link KPI solve failed") from exc


def _cir_npz_metadata(d: dict) -> dict:
    """Device/array metadata shared by raw-CIR and combined CIR/CFR files."""
    return {
        "carrier_frequency": np.asarray(d["carrier_frequency"]),
        "tx_array": d["tx_array"],                 # [horizontal, vertical]
        "rx_array": d["rx_array"],                 # [horizontal, vertical]
        "num_tx": np.asarray(d["num_tx"]),
        "num_rx": np.asarray(d["num_rx"]),
        "num_tx_ant": np.asarray(d["num_tx_ant"]), # polarization-aware port count
        "num_rx_ant": np.asarray(d["num_rx_ant"]),
        "tx_ids": d["tx_ids"],                     # tensor axis index -> device
        "rx_ids": d["rx_ids"],
        "tx_names": d["tx_names"],
        "rx_names": d["rx_names"],
        "tx_positions": d["tx_positions"],         # ENU [m], effective height
        "rx_positions": d["rx_positions"],
        "synthetic_array": np.asarray(True),
        "manifest_json": np.asarray(json.dumps(d.get("manifest", {}), ensure_ascii=False)),
    }


def _cir_npz(d: dict) -> bytes:
    """Pack full-fidelity CIR/CFR arrays into NumPy ``.npz``."""
    buf = io.BytesIO()
    np.savez_compressed(
        buf,
        a=d["a"],                              # complex CIR coefficients
        tau=_notebook_tau_shape(d["a"], d["tau"]), # tutorial-compatible delays
        tau_geometric=d["tau"],                # native synthetic-array delays
        h_freq=d["h"],                         # complex CFR
        frequencies=d["frequencies"],          # baseband subcarrier offsets [Hz]
        subcarrier_spacing=np.asarray(d["subcarrier_spacing"]),
        **_cir_npz_metadata(d),
    )
    return buf.getvalue()


def _raw_cir_npz(d: dict) -> bytes:
    """Pack exactly ``a, tau = paths.cir(...)`` plus device-axis metadata."""
    buf = io.BytesIO()
    np.savez_compressed(
        buf,
        a=d["a"],
        tau=_notebook_tau_shape(d["a"], d["tau"]),
        tau_geometric=d["tau"],
        **_cir_npz_metadata(d),
    )
    return buf.getvalue()


def _safe_bundle_name(value: str) -> str:
    """Filesystem-safe device label for a ZIP member name."""
    cleaned = "".join(
        character if character.isalnum() or character in "-_" else "_"
        for character in value
    ).strip("_")
    return cleaned or "device"


def _cir_bundle_zip(req: CIRRequest) -> bytes:
    """Retrace heterogeneous Tx×Rx pairs and package native CIR NPZ files."""
    txs = req.transmitters()
    rxs = req.receivers()
    manifest = {
        "format": "SionnaRTStudio heterogeneous CIR bundle",
        "schemaVersion": 1,
        "generatedAtUtc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "carrierFrequencyGhz": req.freqGhz,
        "maxDepth": req.maxDepth,
        "normalizeDelays": req.normalizeDelays,
        "solverRuntime": solver_runtime(),
        "scene": inspect_scene(req.buildings, req.freqGhz, req.materials, include_meshes=False),
        "solverOptions": req.options.model_dump(),
        "materials": [material.model_dump() for material in req.materials],
        "tensorLayout": {
            "a": ["num_rx=1", "num_rx_ant", "num_tx=1", "num_tx_ant",
                  "num_paths", "num_time_steps=1"],
            "tau": ["num_rx=1", "num_rx_ant", "num_tx=1", "num_tx_ant",
                    "num_paths"],
        },
        "transmitterCount": len(txs),
        "receiverCount": len(rxs),
        "pairCount": len(txs) * len(rxs),
        "pairs": [],
    }

    output = io.BytesIO()
    with zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_STORED) as archive:
        for rx_index, rx in enumerate(rxs):
            for tx_index, tx in enumerate(txs):
                pair_req = req.model_copy(update={
                    "tx": tx,
                    "rx": rx,
                    "txs": None,
                    "rxs": None,
                    "format": "cir_npz",
                })
                data = solve_cir(pair_req)
                member = (
                    f"cir/rx_{rx_index:03d}_{_safe_bundle_name(rx.id)}"
                    f"__tx_{tx_index:03d}_{_safe_bundle_name(tx.id)}.npz"
                )
                archive.writestr(member, _raw_cir_npz(data))
                manifest["pairs"].append({
                    "file": member,
                    "rxIndex": rx_index,
                    "rxId": rx.id,
                    "rxName": rx.name,
                    "rxArray": list(rx.antennaArraySize),
                    "numRxAnt": data["num_rx_ant"],
                    "rxPosition": data["rx_positions"][0].tolist(),
                    "txIndex": tx_index,
                    "txId": tx.id,
                    "txName": tx.name,
                    "txArray": list(tx.antennaArraySize),
                    "numTxAnt": data["num_tx_ant"],
                    "txPosition": data["tx_positions"][0].tolist(),
                    "numPaths": data["num_paths"],
                    "aShape": list(data["a"].shape),
                    "tauShape": list(_notebook_tau_shape(
                        data["a"], data["tau"]
                    ).shape),
                })
        archive.writestr(
            "manifest.json",
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        )
    return output.getvalue()


def _cir_csv(d: dict) -> bytes:
    """Per-path CIR table (first antenna pair / first time step)."""
    a = d["a"]
    num_paths = int(d["num_paths"])
    # a shape: [num_rx, num_rx_ant, num_tx, num_tx_ant, num_paths, num_time_steps]
    a0 = a[..., 0] if a.ndim >= 6 else a            # drop the time axis
    flat = a0.reshape(-1, num_paths) if num_paths else a0.reshape(1, 0)
    rep = flat[0] if flat.shape[0] else np.zeros(num_paths, dtype=complex)
    power = (np.abs(flat) ** 2).sum(axis=0)          # combined over antenna pairs
    tau = np.asarray(d["tau"]).reshape(-1, num_paths)[0] if num_paths else np.zeros(0)

    lines = [
        "# Channel impulse response (CIR) — paths.cir(); first antenna pair shown,",
        "# Magnitude/Magnitude_dB combine power over all antenna pairs.",
        f"# carrier_frequency_hz={d['carrier_frequency']:.6e}",
        "Path_Index,Delay_ns,a_real,a_imag,Magnitude,Magnitude_dB,Phase_rad",
    ]
    for i in range(num_paths):
        mag = float(np.sqrt(power[i]))
        mdb = 20.0 * np.log10(mag) if mag > 0 else -np.inf
        lines.append(
            f"{i},{tau[i] * 1e9:.6f},{rep[i].real:.6e},{rep[i].imag:.6e},"
            f"{mag:.6e},{mdb:.3f},{np.angle(rep[i]):.6f}"
        )
    return ("\n".join(lines) + "\n").encode()


def _cfr_csv(d: dict) -> bytes:
    """CFR magnitude/phase per subcarrier (first antenna pair / first time step)."""
    h = d["h"]
    freqs = np.asarray(d["frequencies"]).reshape(-1)
    nf = h.shape[-1]
    h0 = h.reshape(-1, nf)[0] if h.size else np.zeros(nf, dtype=complex)
    carrier = float(d["carrier_frequency"])

    lines = [
        "# Channel frequency response (CFR) — paths.cfr(); first antenna pair shown.",
        f"# carrier_frequency_hz={carrier:.6e}",
        "Subcarrier_Index,Frequency_Offset_Hz,Absolute_Frequency_Hz,h_real,h_imag,Magnitude,Magnitude_dB,Phase_rad",
    ]
    for k in range(nf):
        val = h0[k]
        mag = float(np.abs(val))
        mdb = 20.0 * np.log10(mag) if mag > 0 else -np.inf
        f_off = float(freqs[k]) if k < freqs.size else 0.0
        lines.append(
            f"{k},{f_off:.3f},{carrier + f_off:.3f},{val.real:.6e},{val.imag:.6e},"
            f"{mag:.6e},{mdb:.3f},{np.angle(val):.6f}"
        )
    return ("\n".join(lines) + "\n").encode()


def _channel_grid_npz(d: dict) -> bytes:
    """Pack the per-cell ray-traced channel grid into a NumPy ``.npz``.

    Load with ``np.load(path)``; the channel is ``d['h']`` with layout
    ``[n_cells, n_rx_ant, n_tx_ant, n_subcarrier]``. ``synthetic=False`` marks it
    as a real ray-traced channel (vs the frontend's synthetic JSON export).
    """
    buf = io.BytesIO()
    np.savez_compressed(
        buf,
        h=d["h"],                                  # complex per-cell MIMO CFR
        coordinates=d["coordinates"],              # ENU cell centers
        los=d["los"],                              # ray-traced LOS flag
        received_power_dbm=d["received_power_dbm"],
        frequencies=d["frequencies"],              # baseband subcarrier offsets [Hz]
        carrier_frequency=np.asarray(d["carrier_frequency"]),
        subcarrier_spacing=np.asarray(d["subcarrier_spacing"]),
        tx_power_dbm=np.asarray(d["tx_power_dbm"]),
        tx_array=d["tx_array"],                    # [horizontal, vertical]
        rx_array=d["rx_array"],                    # [horizontal, vertical]
        num_tx_ant=np.asarray(d["num_tx_ant"]),
        num_rx_ant=np.asarray(d["num_rx_ant"]),
        h_layout=np.asarray("[n_cells, n_rx_ant, n_tx_ant, n_subcarrier]"),
        synthetic=np.asarray(False),
    )
    return buf.getvalue()


@app.post("/api/channel-grid")
def api_channel_grid(req: ChannelGridRequest) -> Response:
    """Per-cell ray-traced CFR export with physical Tx and Rx array axes."""
    try:
        with _solve_operation("channel-grid"):
            data = solve_channel_grid(req)
    except Exception as exc:
        raise _solve_error(exc, "Channel-grid export failed") from exc
    return Response(
        content=_channel_grid_npz(data),
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="sionna_rt_studio_channel_grid.npz"'},
    )


@app.post("/api/cir")
def api_cir(req: CIRRequest) -> Response:
    """Export native Sionna CIR/CFR tensors for one link or the whole scene."""
    try:
        req.validate_format_scope()
        with _solve_operation("cir"):
            data = solve_cir(req)
    except Exception as exc:
        raise _solve_error(exc, "CIR/CFR export failed") from exc

    if req.format == "cir_npz":
        return Response(
            content=_raw_cir_npz(data),
            media_type="application/octet-stream",
            headers={"Content-Disposition": 'attachment; filename="sionna_rt_studio_cir.npz"'},
        )
    if req.format == "cir_csv":
        return Response(
            content=_cir_csv(data),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="sionna_rt_studio_cir.csv"'},
        )
    if req.format == "cfr_csv":
        return Response(
            content=_cfr_csv(data),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="sionna_rt_studio_cfr.csv"'},
        )
    return Response(
        content=_cir_npz(data),
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="sionna_rt_studio_cir_cfr.npz"'},
    )


@app.post("/api/cir-bundle")
def api_cir_bundle(req: CIRRequest) -> Response:
    """Export heterogeneous arrays as one ZIP of exact per-pair CIR tensors."""
    try:
        # Hold the lock for the complete bundle so another request cannot
        # interleave with this deterministic sequence of Sionna solves.
        with _solve_operation("cir-bundle"):
            content = _cir_bundle_zip(req)
    except Exception as exc:
        raise _solve_error(exc, "CIR bundle export failed") from exc
    return Response(
        content=content,
        media_type="application/zip",
        headers={
            "Content-Disposition":
                'attachment; filename="sionna_rt_studio_cir_all_pairs.zip"'
        },
    )


@app.post("/api/scene-export")
def api_scene_export(req: SceneExportRequest) -> Response:
    """Export the traced scene as a standalone Sionna RT project (ZIP)."""
    try:
        # The scene directory is owned by the build cache, so hold the solver
        # lock while copying it out: that is what stops a concurrent solve from
        # evicting the entry (and deleting the meshes) mid-read.
        with _solve_lock:
            content = scene_export_zip(req)
    except Exception as exc:
        raise _solve_error(exc, "Scene export failed") from exc
    return Response(
        content=content,
        media_type="application/zip",
        headers={
            "Content-Disposition":
                'attachment; filename="sionna_rt_studio_scene.zip"'
        },
    )
