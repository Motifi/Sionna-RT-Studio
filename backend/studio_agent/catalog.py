"""Small public surface shared by the Python API, MCP and offline contract export."""
from dataclasses import dataclass
from functools import lru_cache

from . import contract as c
from . import trajectory as t


@dataclass(frozen=True)
class Tool:
    model: type[c.Input]
    description: str
    writes: bool = False
    idempotent: bool = True


TOOLS = {
    "studio_capabilities": Tool(c.Input, "Discover Studio's local engine, units, constraints and the static and trajectory CSI workflows."),
    "studio_list_projects": Tool(c.Page, "List only projects of this isolated workspace, newest edits first."),
    "studio_create_project": Tool(c.Create, "Create a new isolated project with a complete ENU model. Use a fresh stable requestKey per project.", True),
    "studio_get_project": Tool(c.Read, "Read a model with all defaults at a revision (latest if omitted), recent job IDs for that revision and project-wide unpublished counts. Stages are never treated as results."),
    "studio_update_project": Tool(c.Update, "Append a complete model revision if expectedRevision is still current. Start with studio_get_project. Omitted optional fields reset to defaults.", True, False),
    "studio_validate": Tool(c.Snapshot, "Inspect the latest model's actual solver mesh, positions, materials and byte budget. Returns validationId; does not trace."),
    "studio_start_csi": Tool(c.Start, "Enqueue one real static Sionna RT CIR + CFR calculation after validation. Retry a lost reply with the identical requestKey. Poll studio_job_status.", True),
    "studio_validate_trajectory": Tool(t.Check, "Preflight a current revision and explicit absolute ENU samples. No tracing."),
    "studio_start_trajectory": Tool(t.Start, "Submit the validated plan. Retry unchanged with the same project requestKey.", True),
    "studio_get_trajectory": Tool(t.Page, "Original RSS and sampled A3. Null RSS means zero paths. Use nextOffset."),
    "studio_replay_a3": Tool(t.Trial, "Override TTT on the complete archived timeline, then page. No new solve."),
    "studio_job_status": Tool(c.Job, "Poll one project job. Only succeeded has a runId. Other terminal states: failed, cancelled, interrupted."),
    "studio_cancel_job": Tool(c.Job, "Cooperatively cancel this job before publication. Poll until terminal. Never erases a saved run.", True),
    "studio_get_result": Tool(c.Run, "Read archived per-AP/UE power in dBm, path count, absolute first delay and RMS spread in ns. NO_PATH has null metrics."),
    "studio_get_link": Tool(c.Paths, "Read absolute path delays and ENU ray points for one link by decreasing power. Offset is zero-based, powerRank starts at 1, pathId is run-local. materialStatus distinguishes resolved, unknown and not_applicable."),
    "studio_get_cfr": Tool(c.Spectrum, "Read raw complex channel coefficients [real,imag] by zero-based antenna ports and subcarrier offset. Frequencies are baseband offsets in Hz."),
    "studio_export_project": Tool(c.Snapshot, "Write a Studio v5 project under exports in this workspace. Contains inputs, not history. Does not edit an open browser.", True),
}


def _schema(cls):
    # Inline acyclic references for clients which copy individual tool parameter schemas.
    raw = cls.model_json_schema()
    defs = raw.pop("$defs", {})

    def expand(v):
        if isinstance(v, list):
            return [expand(x) for x in v]
        if not isinstance(v, dict):
            return v
        if "$ref" in v:
            return expand({**defs[v["$ref"].split("/")[-1]], **{k: x for k, x in v.items() if k != "$ref"}})
        return {k: expand(x) for k, x in v.items() if k != "title"}

    return expand(raw)


@lru_cache(maxsize=1)
def list_tools() -> list[dict]:
    return [{"name": name, "description": item.description, "inputSchema": _schema(item.model),
             "annotations": {"readOnlyHint": not item.writes, "destructiveHint": False,
                             "idempotentHint": item.idempotent, "openWorldHint": False}}
            for name, item in TOOLS.items()]
