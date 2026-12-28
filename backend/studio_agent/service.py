"""Local Python API. One host thread owns a workspace; the solver runs on the Studio FIFO."""
from __future__ import annotations

from pathlib import Path
import sqlite3

from pydantic import ValidationError

from . import contract as c
from .catalog import TOOLS
from .jobs import Jobs
from .model import compile_request, engine_info, project_document
from .results import read_result
from .workspace import Workspace
from .trajectory import read_page


def capabilities():
    try:
        engine = {"ready": True, **engine_info()}
    except c.AgentError as exc:
        engine = {"ready": False, "error": exc.as_dict()}
    return {
        "apiVersion": c.API_VERSION, "engine": engine,
        "scope": "Dedicated local workspace. No browser autosave, external project, URL or arbitrary file access.",
        "storage": {"root": "Host only. Dedicated physical local path, except stock /tmp and /var on macOS.",
                    "recovery": "Retain all staging and uncertain data. Check studio_get_project.unpublished."},
        "ui": {"historyRelativePath": "runs", "projectSchema": 5, "includesHistory": False,
               "review": "Export inputs, then open the exact runId in Studio with this workspace's runs directory."},
        "trajectory": {"workflow": ["studio_validate_trajectory", "studio_start_trajectory", "studio_job_status",
                                    "studio_get_trajectory", "studio_replay_a3"],
                       "plan": "2–4 AP, 1 UE, no template. 2–100 absolute ENU_m positions, start at 0 s, "
                               "gap >=1 us, end <=3600 s. No interpolation. Discrete best-server A3.",
                       "retry": "Reuse the exact plan, revision, validationId and requestKey."},
        "mode": "static", "output": "cir_cfr", "projectSchema": 5, "coordinateFrame": "ENU_m",
        "units": {"eastM": "+x m", "northM": "+y m", "upM": "absolute z m above z=0, not roof height",
                  "angles": "degrees, azimuth clockwise from north, elevation positive above horizon",
                  "power": "dBm", "carrier": "GHz", "spacingInput": "kHz", "frequencyOffsets": "Hz",
                  "delay": "ns; paths and metrics always absolute. normalizeDelays affects only CIR/CFR."},
        "limits": {"blocks": 16, "templates": 1, "templateFloors": 6, "aps": 4, "ues": 4,
                   "array": "[horizontal, vertical], 1..4 each, vertical polarization",
                   "maxDepth": 3, "subcarriers": 256, "pathSamplesPerSource": [10000, 200000]},
        "semantics": {"geometry": "Flat concrete ground, axis-aligned solid blocks and optional Studio floor plan.",
                      "radio": "LOS always on. Depth > 0 adds specular reflection. Optional refraction. No diffraction or diffuse rays.",
                      "links": "Separate AP-UE pairs. NO_PATH has null power and delays. No aggregate or serving AP.",
                      "paths": "Power-ranked propagation paths, not raw per-port CIR taps. CIR stays in csi.npz.",
                      "materials": "Resolved Studio IDs in interaction order only with complete native object mappings. "
                                   "Empty when unknown or not_applicable. Check materialStatus.",
                      "cfr": "Unprecoded per-port complex voltage gain. Port and bin indices are zero-based."},
        "workflow": ["studio_create_project", "studio_get_project", "studio_validate", "studio_start_csi",
                     "studio_job_status", "studio_get_result", "studio_get_link", "studio_get_cfr", "studio_export_project"],
    }


class Studio:
    def __init__(self, workspace: Path):
        try:
            self.work = Workspace(workspace)
        except (OSError, sqlite3.Error) as exc:
            raise c.AgentError("STORAGE_ERROR", "Cannot open the workspace. Check the directory and free space.") from exc
        self.closed = False
        try:
            self.jobs = Jobs(self.work)
        except BaseException:
            self.work.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.jobs.queue.join()
            self.jobs.collect()
        finally:
            self.work.close()

    def call(self, name: str, arguments: dict) -> dict:
        if self.closed:
            raise c.AgentError("CLOSED", "This Studio host has closed.")
        if not isinstance(name, str) or name not in TOOLS:
            raise c.AgentError("UNKNOWN_TOOL", "Choose a tool from tools/list.")
        try:
            p = TOOLS[name].model.model_validate(arguments)
        except ValidationError as exc:
            raise c.invalid(exc) from exc
        try:
            self.work.check_storage()
            self.jobs.collect()
            result = self._dispatch(name, p)
            self.work.check_storage()
            return result
        except (OSError, sqlite3.Error) as e:
            raise c.AgentError("STORAGE_ERROR", "Check this workspace and free disk space before retrying.") from e

    def _dispatch(self, name: str, p) -> dict:
        if name == "studio_capabilities":
            return capabilities()
        if name == "studio_list_projects":
            return self.work.projects(p)
        if name in ("studio_create_project", "studio_update_project"):
            pid, version = self.work.insert(p)
            return {"projectId": pid, "revision": version, "name": p.model.name}
        if name == "studio_get_project":
            row = self.work.read(p.projectId, p.revision)
            jobs = self.work.db.execute(
                "SELECT job AS jobId, request_key AS requestKey, started AS submittedAtUtc, run AS runId "
                "FROM jobs WHERE project=? AND revision=? ORDER BY started DESC LIMIT 10",
                (p.projectId, row["revision"]))
            return {"projectId": p.projectId, "revision": row["revision"], "savedAtUtc": row["saved"],
                    "latestRevision": self.work.latest(p.projectId)["revision"],
                    "model": c.Scene.model_validate_json(row["model"]).model_dump(mode="json"),
                    "recentJobs": [dict(j) for j in jobs], "unpublished": self.work.inventory(p.projectId)}
        if name == "studio_export_project":
            row = self.work.read(p.projectId, p.revision)
            spec = c.Scene.model_validate_json(row["model"])
            return self.work.export(row, project_document(spec, compile_request(p.projectId, spec), row["saved"]))
        if name in ("studio_validate", "studio_validate_trajectory"):
            return self.jobs.validate(p)
        if name in ("studio_start_csi", "studio_start_trajectory"):
            return self.jobs.start(p)
        if name in ("studio_job_status", "studio_cancel_job"):
            return self.jobs.status(p, cancel=name == "studio_cancel_job")
        if name in ("studio_get_result", "studio_get_link", "studio_get_cfr"):
            return read_result(self.work, p)
        if name in ("studio_get_trajectory", "studio_replay_a3"):
            return read_page(self.work, p)
        raise AssertionError("Unbound tool")
