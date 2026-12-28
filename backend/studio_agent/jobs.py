"""Project-scoped queue receipts. Only the host thread accesses SQLite."""
from __future__ import annotations

from uuid import uuid4

from ..csi_service import capture_archived_csi
from ..simulation_jobs import SOLVER_LOCK, SimulationJobQueue, SimulationQueueFull
from .contract import AgentError, Job, Scene, Snapshot, Start
from .model import compile_request, validate_model
from .results import committed_runs
from .trajectory import Check, Start as TrajectoryStart, validate_plan
from .workspace import Workspace, not_found, now

_TERMINAL = {"succeeded", "cancelled", "failed", "interrupted"}


class Jobs:
    def __init__(self, work: Workspace):
        self.work = work
        self.queue = SimulationJobQueue(SOLVER_LOCK, max_pending=4)
        self._recover()

    def _recover(self):
        # A prior process may have died after rename and before the final poll.
        # Reconcile only our pending jobs and only against their checksummed, exact origin.
        rows = self.work.db.execute("SELECT * FROM jobs WHERE state='pending'").fetchall()
        for row in rows:
            origin = {"jobId": row["job"], "revision": row["revision"], "validationId": row["validation"]}
            matches = committed_runs(self.work, row["project"], origin)
            if len(matches) == 1:
                self._finish(row["job"], "succeeded", matches[0])
            else:
                self._finish(row["job"], "interrupted", error="STATUS_UNCONFIRMED")

    def _finish(self, job, state, run=None, error=None):
        with self.work.transaction():
            self.work.db.execute("UPDATE jobs SET state=?,run=?,error=? WHERE job=? AND state='pending'",
                                 (state, run, error, job))

    def collect(self):
        # At most one running + four waiting. Reap before each tool call so
        # finished receipts survive eviction from the bounded in-memory queue.
        for row in self.work.db.execute("SELECT job FROM jobs WHERE state='pending'").fetchall():
            self._sync(row["job"])

    def _sync(self, job_id):
        snapshot = self.queue.get(job_id)
        if snapshot and snapshot["status"] in _TERMINAL:
            run = snapshot["result"]["runId"] if snapshot["status"] == "succeeded" else None
            code = snapshot.get("errorCode", "SOLVE_FAILED") if snapshot["status"] == "failed" else None
            if code == "CSI_ARCHIVE_UNCONFIRMED":
                snapshot = {**snapshot, "status": "interrupted"}
                code = "STATUS_UNCONFIRMED"
            self._finish(job_id, snapshot["status"], run, code)
        return snapshot

    def _preflight(self, p: Snapshot | Check):
        latest = self.work.latest(p.projectId)
        if latest["revision"] != p.revision:
            raise AgentError("STALE_REVISION", "Read the current revision and validate it before tracing.")
        spec = Scene.model_validate_json(latest["model"])
        if isinstance(p, Check):
            return validate_plan(p, spec)
        req = compile_request(p.projectId, spec)
        return req, validate_model(req, p.revision, spec)

    def validate(self, p: Snapshot | Check):
        return self._preflight(p)[1]

    def start(self, p: Start | TrajectoryStart):
        # Check the idempotency key before checking the current revision: a
        # delayed acknowledgement may be retried after the model was edited.
        prior = self.work.db.execute("SELECT * FROM jobs WHERE project=? AND request_key=?",
                                     (p.projectId, p.requestKey)).fetchone()
        if isinstance(p, TrajectoryStart) and p.validationId.split(".")[0] != p.input_hash():
            raise AgentError("REQUEST_CONFLICT" if prior else "VALIDATION_MISMATCH",
                             "The receipt and supplied trajectory or revision differ.")
        if prior:
            if (prior["revision"], prior["validation"]) != (p.revision, p.validationId):
                raise AgentError("REQUEST_CONFLICT", "A different run already uses this key in the project.")
            return self.status(Job(projectId=p.projectId, jobId=prior["job"]))
        req, checked = self._preflight(p)
        if checked["validationId"] != p.validationId:
            raise AgentError("VALIDATION_MISMATCH", "Validate this exact project revision and use its validationId.")
        ident = uuid4()
        origin = {"jobId": str(ident), "revision": p.revision, "validationId": p.validationId}

        def run(context):
            self.work.check_storage()
            summary = capture_archived_csi(self.work.runs, req, context, origin=origin)
            return {"runId": summary["runId"]}

        with self.work.transaction():
            self.work.db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,'pending',NULL,NULL)",
                                 (str(ident), p.projectId, p.revision, p.validationId, p.requestKey, now()))
        try:
            self.queue.submit("csi", run, job_id=ident, fingerprint=p.validationId)
        except SimulationQueueFull:
            self._finish(str(ident), "failed", error="QUEUE_FULL")
        return self.status(Job(projectId=p.projectId, jobId=str(ident)))

    def status(self, p: Job, *, cancel=False):
        query = "SELECT * FROM jobs WHERE project=? AND job=?"
        scope = (p.projectId, p.jobId)
        row = self.work.db.execute(query, scope).fetchone()
        if not row:
            raise not_found()
        snapshot = None
        if row["state"] == "pending":
            if cancel:
                self.queue.cancel(p.jobId)
            snapshot = self._sync(p.jobId)
            if snapshot is None:
                raise AgentError("STATUS_UNCONFIRMED", "Reopen this workspace to reconcile the missing job.")
            row = self.work.db.execute(query, scope).fetchone()
        result = {"jobId": p.jobId, "projectId": p.projectId, "revision": row["revision"],
                  "validationId": row["validation"], "requestKey": row["request_key"], "submittedAtUtc": row["started"],
                  "status": snapshot["status"] if snapshot else row["state"],
                  "stage": snapshot["stage"] if snapshot else "finished",
                  "queuePosition": snapshot["queuePosition"] if snapshot else None,
                  "canCancel": bool(snapshot and snapshot["canCancel"]), "runId": row["run"], "errorCode": row["error"]}
        if result["errorCode"]:
            result["recovery"] = {
                "QUEUE_FULL": "Wait for another job to finish. Start a new request with a fresh key.",
                "CSI_ARCHIVE_CONFLICT": "An archive name is occupied. Preserve both entries and inspect locally.",
                "CSI_ARCHIVE_UNSUPPORTED": "Use a local filesystem with native exclusive rename. Preserve staged data.",
                "CSI_ARCHIVE_IO": "Check storage and free space before a new request.",
                "CSI_ARCHIVE_IDENTITY": "Check the workspace and the requested project. Do not move run folders.",
                "CSI_ARCHIVE_LOCATION": "Check the archive root. Do not move run folders.",
                "STATUS_UNCONFIRMED": "No unique committed result confirmed. Keep all evidence. Inspect studio_get_project.unpublished. No automatic retry.",
            }.get(result["errorCode"], "Check local solver diagnostics on stderr. Correct inputs and revalidate.")
        return result
