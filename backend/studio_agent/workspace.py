"""Persistent agent-owned metadata. Never consult Studio's user history or browser autosave."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from contextlib import ExitStack, contextmanager
import stat
from threading import RLock
from uuid import UUID, uuid4

from ..archive_fs import Directory, UnsafeStorage, agent_root
from ..csi_store import CsiRunStore
from .metadata import DB, Metadata, lock, reader, require_serialization, unconfirmed
from .contract import AgentError, Create, Page, Update
from .model import canonical

_MARKER = b"SionnaRTStudio isolated agent workspace v1\n"
_TABLES = """
CREATE TABLE IF NOT EXISTS revisions (
    project TEXT NOT NULL, revision INTEGER NOT NULL, saved TEXT NOT NULL,
    name TEXT NOT NULL, model TEXT NOT NULL, creation_key TEXT UNIQUE,
    PRIMARY KEY(project,revision));
CREATE TABLE IF NOT EXISTS jobs (
    job TEXT PRIMARY KEY, project TEXT NOT NULL, revision INTEGER NOT NULL,
    validation TEXT NOT NULL, request_key TEXT NOT NULL, started TEXT NOT NULL,
    state TEXT NOT NULL, run TEXT UNIQUE, error TEXT,
    UNIQUE(project,request_key), FOREIGN KEY(project,revision) REFERENCES revisions(project,revision));
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def not_found() -> AgentError:
    return AgentError("NOT_FOUND", "Check the project, revision, job or run ID in this agent workspace.")


def invalid_storage():
    return AgentError("WORKSPACE_INVALID", "Use a dedicated absolute directory without links or '..'. "
                      "Storage names or identities may have changed. Keep all existing entries.")


def review_row(root: Directory, pid: str, rid: str) -> sqlite3.Row:
    """Read only. No ownership, initialization, cleanup or receipt recovery."""
    if (root / ".studio-agent-v1").read_bytes() != _MARKER:
        raise invalid_storage()
    with reader(root) as db:
        row = db.execute(
            "SELECT j.job, j.revision, j.validation, r.model, r.saved "
            "FROM jobs j JOIN revisions r ON r.project=j.project AND r.revision=j.revision "
            "WHERE j.project=? AND j.run=? AND j.state='succeeded'", (pid, rid)).fetchone()
    if row is None:
        raise not_found()
    return row


def unpublished(folder: Directory | None, *, details=False) -> dict:
    """Inventory names and entry types only. A stage is not proof of a job or a failed run."""
    items = []
    if folder is not None:
        for name in sorted(folder.names()):
            if not name.startswith(".stage-"):
                continue
            try:
                kind = "directory" if stat.S_ISDIR(folder.entry(name).st_mode) else "uncertain"
            except OSError:
                kind = "uncertain"
            items.append({"name": name, "kind": kind})
        folder.check()
    count = sum(row["kind"] == "directory" for row in items)
    result = {"directories": count, "uncertain": len(items) - count,
              "note": "Read-only project inventory. Staging can be active or interrupted. "
                      "No job attribution, automatic retry, publication, move or deletion."}
    if details:
        result["entries"] = items
    return result


def inspect_workspace(path: Path) -> dict:
    """Host diagnostics, deliberately independent of the writable Studio constructor."""
    root = Directory.open(agent_root(path))
    identity = os.fstat(root.fd)
    report = {"actualRoot": str(root.path), "readOnly": True, "projects": [], "metadata": "unconfirmed",
              "rootIdentity": {"device": str(identity.st_dev), "inode": str(identity.st_ino)},
              "scope": "Read-only observation, not an integrity audit. A live writer may still publish. "
                       "An unmatched entry lacks a successful receipt here. Preserve it; do not move or delete it."}
    successful = {}
    if (root / ".studio-agent-v1").read_bytes() != _MARKER:
        raise invalid_storage()
    try:
        with reader(root) as db:
            report["receipts"] = {r[0]: r[1] for r in db.execute("SELECT state,count(*) FROM jobs GROUP BY state")}
            report["unconfirmedReceipts"] = [dict(row) for row in db.execute(
                "SELECT job AS jobId, project AS projectId, state, error AS errorCode FROM jobs "
                "WHERE state IN ('pending', 'interrupted') ORDER BY started,job")]
            for row in db.execute("SELECT project,run FROM jobs WHERE state='succeeded' AND run IS NOT NULL"):
                successful.setdefault(row["project"], set()).add(row["run"])
            report["metadata"] = "readable"
    except (AgentError, sqlite3.Error, OSError):
        report["warning"] = "Metadata unavailable, in use or uncertain. Preserve all files for inspection."
    history = root.child("runs")
    on_disk = set(history.names())
    for name in sorted(on_disk | set(successful)):
        entry = {"name": name}
        try:
            if str(UUID(name)) != name:
                raise ValueError()
            folder = history.child(name)
            entry["unpublished"] = unpublished(folder, details=True)
            if report["metadata"] == "readable":
                others = {n for n in folder.names() if not n.startswith(".stage-")}
                known = successful.get(name, set())
                entry["unmatchedEntries"] = sorted(others - known)
                entry["missingRunDirectories"] = sorted(
                    n for n in known if n not in others or not stat.S_ISDIR(folder.entry(n).st_mode))
            folder.check()
        except (ValueError, OSError):
            entry["note"] = "Missing, redirected or uncertain entry. No repair attempted."
        report["projects"].append(entry)
    history.check()
    root.check()
    return report


class Workspace:
    """One owner, including while the original marker is renamed, until the directory is closed."""
    def __init__(self, path: Path):
        require_serialization()
        self._stack = ExitStack()
        self._mutex = RLock()
        try:
            self._open(agent_root(path))
        except BaseException as exc:
            self.close()
            if isinstance(exc, (UnsafeStorage, FileNotFoundError, FileExistsError)):
                raise invalid_storage() from exc
            raise

    def _open(self, path):
        self.root = path
        self._root = root = Directory.open(path, create=True)
        self._stack.callback(root.close)
        lock(root.fd)
        root.check()
        marker = root / ".studio-agent-v1"
        fresh = not root.exists(marker.name)
        if fresh and root.names():
            raise invalid_storage()
        self.owner = self._stack.enter_context(marker.open("x+b" if fresh else "r+b"))
        lock(self.owner.fileno())
        if fresh:
            self.owner.write(_MARKER)
            self.owner.flush()
            os.fsync(self.owner.fileno())
        self._check_marker()
        if not fresh and not root.exists(DB):
            raise unconfirmed()
        self.exports = root.child("exports", exclusive=fresh)
        self._stack.callback(self.exports.close)
        self.history = root.child("runs", exclusive=fresh)
        self._stack.callback(self.history.close)
        self.runs = CsiRunStore(self.history)
        self._metadata = Metadata(root, self._stack, fresh=fresh, schema=_TABLES)
        self.db = self._metadata.db
        self.check_storage()

    def _check_marker(self):
        fd = self.owner.fileno()
        (self._root / ".studio-agent-v1").check(fd)
        if os.pread(fd, len(_MARKER) + 1, 0) != _MARKER:
            raise invalid_storage()

    def check_storage(self):
        with self._mutex:
            try:
                self._root.check()
                self._check_marker()
                self.exports.check()
                self.history.check()
                self._metadata.check()
            except OSError as exc:
                raise invalid_storage() from exc

    @contextmanager
    def transaction(self):
        with self._mutex:
            self.check_storage()
            with self._metadata.transaction():
                yield
                self.check_storage()

    def inventory(self, pid):
        try:
            folder = self.runs.project(UUID(pid))
        except FileNotFoundError:
            folder = None
        return unpublished(folder)

    def close(self):
        self._stack.close()

    def latest(self, pid: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM revisions WHERE project=? ORDER BY revision DESC LIMIT 1", (pid,)).fetchone()
        if row is None:
            raise not_found()
        return row

    def read(self, pid: str, revision: int | None = None) -> sqlite3.Row:
        if revision is None:
            return self.latest(pid)
        row = self.db.execute("SELECT * FROM revisions WHERE project=? AND revision=?", (pid, revision)).fetchone()
        if row is None:
            raise not_found()
        return row

    def projects(self, p: Page) -> dict:
        rows = self.db.execute(
            "SELECT project AS projectId, MAX(revision) AS revision, name, saved AS savedAtUtc "
            "FROM revisions GROUP BY project ORDER BY saved DESC, project LIMIT ? OFFSET ?", (p.limit + 1, p.offset)
        ).fetchall()
        return {"projects": [dict(row) for row in rows[:p.limit]],
                "nextOffset": p.offset + p.limit if len(rows) > p.limit else None}

    def insert(self, args: Create | Update) -> tuple[str, int]:
        encoded = canonical(args.model.model_dump(mode="json"))
        with self.transaction():
            if isinstance(args, Create):
                key = args.requestKey
                prior = self.db.execute("SELECT * FROM revisions WHERE creation_key=?", (key,)).fetchone()
                if prior is not None:
                    if prior["model"] != encoded:
                        raise AgentError("REQUEST_CONFLICT", "A different create request used this key. Use a fresh key.")
                    return prior["project"], 1
                pid, revision = str(uuid4()), 1
            else:
                pid, key = args.projectId, None
                if args.expectedRevision != self.latest(pid)["revision"]:
                    raise AgentError("STALE_REVISION", "Read the latest model and reconcile edits before updating.")
                revision = args.expectedRevision + 1
            self.db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?)",
                            (pid, revision, now(), args.model.name, encoded, key))
        return pid, revision

    def export(self, row: sqlite3.Row, document: dict) -> dict:
        pid, version = row["project"], row["revision"]
        target = self.exports / f"{pid}-r{version}.json"
        content = (canonical(document) + "\n").encode()
        try:
            try:
                target.write_bytes(content)
            except FileExistsError:
                if target.read_bytes() != content:
                    raise UnsafeStorage()
            self.check_storage()
        except (UnsafeStorage, FileNotFoundError) as exc:
            raise AgentError("EXPORT_CONFLICT", "An existing export differs or is unsafe. Existing entries retained.") from exc
        runs = self.db.execute(
            "SELECT run FROM jobs WHERE project=? AND revision=? AND state='succeeded' ORDER BY started DESC LIMIT 10",
            (pid, version))
        return {"projectId": pid, "revision": version, "schemaVersion": 5, "includesHistory": False,
                "historyRelativePath": "runs", "recentRunIds": [r["run"] for r in runs],
                "review": "Use the same isolated history root and select the exact runId. Other revisions share this project ID.",
                "relativePath": "exports/" + target.name, "sha256": sha256(content).hexdigest(),
                "bytes": len(content)}
