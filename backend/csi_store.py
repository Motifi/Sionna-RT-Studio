"""Immutable, project-scoped CSI history backed by the user's data directory."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import errno
from functools import cached_property
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sys
from typing import BinaryIO
from uuid import UUID
import zipfile

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from .archive_fs import Directory, Stage, UnsafeStorage, rename_exclusive, same
from .csi_appearance import Appearance, SceneVisual
from .csi_runs import (
    EXTRA_PATHS_FILE, CsiRun, CsiRunRequest, _json_bytes, _preview_indices, _sha256, _with_additional_paths,
    _write_export, trajectory_context,
)


_RUN_ID = re.compile(r"[a-f0-9]{32}")
_RECORD_VERSION = 1
_LIST_FIELDS = (
    "runId", "projectId", "createdAtUtc", "mode", "output", "sceneId",
    "uncompressedBytes", "archiveBytes", "refinement",
)


class CsiCaptureRequest(CsiRunRequest):
    """The API accepts a local model alongside the unchanged replay request."""
    sceneVisual: SceneVisual | None = None


class CsiArchiveMismatch(ValueError):
    """The staged result cannot be safely published under the requested project."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class CsiRefinementRequest(BaseModel):
    """Only a time grid crosses the wire. The archived inputs own the physics."""
    model_config = ConfigDict(extra="forbid")
    projectId: UUID
    parentRunId: str = Field(pattern=r"^[a-f0-9]{32}$")
    centerSampleIndex: int = Field(ge=0, lt=100)
    targetIntervalMs: FiniteFloat = Field(gt=0)
    sourceTimes: list[FiniteFloat] = Field(min_length=2, max_length=100)


def csi_runs_dir() -> Path:
    if configured := os.environ.get("SRTS_RUNS_DIR"):
        return Path(configured).expanduser()
    if sys.platform == "win32":
        data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        data = Path.home() / "Library" / "Application Support"
    else:
        data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return data / "SionnaRTStudio" / "csi-runs"


def _read_json(file: Path) -> dict:
    return json.loads(file.read_bytes())


def verify_tree(directory: Directory, files: dict[str, str], *, bindings=None) -> dict:
    """Hash a declared tree once, then recheck its exact inode bindings across publication."""
    expected = {}
    for path, digest in files.items():
        parts = path.split("/")
        if (not all(parts) or not isinstance(digest, str)
                or any(p in (".", "..") for p in parts)):
            raise UnsafeStorage("Invalid replay entry")
        node = expected
        for name in parts[:-1]:
            node = node.setdefault(name, {})
            if not isinstance(node, dict):
                raise UnsafeStorage("Conflicting replay entries")
        if parts[-1] in node:
            raise UnsafeStorage("Conflicting replay entries")
        node[parts[-1]] = digest

    def stamp(entry):
        return entry.st_dev, entry.st_ino, entry.st_size, entry.st_ctime_ns, entry.st_mtime_ns

    observed = {}

    def visit(parent, tree, prefix):
        if set(parent.names()) != set(tree):
            raise UnsafeStorage("Unexpected or missing archive entry")
        for name, child in tree.items():
            key = prefix + name
            if isinstance(child, dict):
                visit(parent.child(name), child, key + "/")
            else:
                file = parent / name
                original = stamp(file.stat())
                if bindings is None and _sha256(file) != child:
                    raise UnsafeStorage("Archive content changed")
                if original != stamp(file.stat()) or (bindings is not None and original != bindings.get(key)):
                    raise UnsafeStorage("Archive file changed at publication")
                observed[key] = original
        parent.check()

    visit(directory, expected, "")
    return observed


def _preview_member(sample_index: int, rx_index: int, tx_index: int) -> str:
    return f"{sample_index}/{rx_index}/{tx_index}.json"


@dataclass
class ArchivedCsiRun:
    directory: Path
    index: dict
    _anchor: Directory | None = field(default=None, repr=False)

    @cached_property
    def storage(self) -> Directory:
        return self._anchor or Directory.open(self.directory)

    @cached_property
    def summary(self) -> dict:
        return self.verified_summary()

    def verified_bytes(self, name: str, files=None) -> bytes:
        hashes = self.index.get("files") if files is None else files
        if not isinstance(hashes, dict) or name not in hashes:
            raise ValueError("Missing CSI archive checksum")
        raw = self.storage.member(name).read_bytes()
        self.storage.check()
        if sha256(raw).hexdigest() != hashes[name]:
            raise ValueError("CSI archive checksum or identity mismatch")
        return raw

    def verified_summary(self) -> dict:
        """Check precisely the measurement bytes being paired, without loading a model or CSI tensor."""
        raw = self.verified_bytes("summary.json")
        data = json.loads(raw)
        if not isinstance(data, dict) or any(data.get(k) != self.index[k] for k in ("projectId", "runId")):
            raise ValueError("CSI summary identity mismatch")
        for key in ("txIds", "rxIds", "timeSeconds", "mode", "sceneId"):
            if key in self.index and self.index[key] != data.get(key):
                raise ValueError("CSI index and summary disagree")
        return data

    def read_appearance(self, object_ids: set[str]) -> Appearance:
        return Appearance.read(self.storage, self.index, object_ids)

    def refinement(self, plan: CsiRefinementRequest) -> tuple[CsiRunRequest, dict]:
        """Sample only positions, never RSS or channel coefficients, from a saved route."""
        try:
            summary = self.verified_summary()
            manifest = json.loads(self.verified_bytes("manifest.json"))
            raw = json.loads(self.verified_bytes("request.json", manifest["files"]))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise ValueError("CSI archive integrity check failed") from exc
        if (summary.get("mode") != "trajectory" or "refinement" in summary
                or summary.get("projectId") != str(plan.projectId) or summary.get("runId") != plan.parentRunId
                or raw.get("projectId") != str(plan.projectId) or raw.get("mode") != "trajectory"
                or not CsiRunRequest.model_fields.keys() <= raw.keys()):
            raise ValueError("A full trajectory with complete original inputs in this project is required")
        times = np.asarray(summary.get("timeSeconds"), dtype=float)
        positions = np.asarray(summary.get("rxPositions"), dtype=float)
        if (times.ndim != 1 or not 2 <= len(times) <= 100 or times[0] != 0 or not np.isfinite(times).all()
                or not (np.diff(times) > 0).all() or positions.shape != (len(times), 1, 3)
                or not np.isfinite(positions).all() or plan.centerSampleIndex >= len(times)):
            raise ValueError("Invalid source trajectory")
        grid = plan.sourceTimes
        start, end = grid[0], grid[-1]
        gaps = np.diff(grid)
        if (start < times[0] or end > times[-1] or (gaps <= 0).any()
                or gaps.max() * 1000 > plan.targetIntervalMs + 1e-6):
            raise ValueError("Invalid time window or target interval")
        center = times[plan.centerSampleIndex]
        anchors = times[(times >= start) & (times <= end)]
        if center not in grid or not set(anchors).issubset(grid) or len(grid) == len(anchors):
            raise ValueError("Keep the selected sample and all intervening vertices and add finer samples")

        xyz = positions[:, 0, :]
        coordinates = np.column_stack([np.interp(grid, times, axis) for axis in xyz.T])
        distance = np.cumsum([0, *np.linalg.norm(np.diff(xyz, axis=0), axis=1)])
        request = CsiRunRequest.model_validate({
            **raw, "waypointFrame": "ENU_m", "deriveTimeFromSpeed": False,
            "waypoints": [dict(zip("xyz", point)) for point in coordinates],
            "timeSeconds": [time - start for time in grid],
        })
        return request, {
            "parentRunId": plan.parentRunId, "centerSampleIndex": plan.centerSampleIndex,
            "localCenterIndex": grid.index(center), "startTimeS": start, "endTimeS": end,
            "startDistanceM": float(np.interp(start, times, distance)), "targetIntervalMs": plan.targetIntervalMs,
        }

    def verified_manifest(self) -> dict:
        data = json.loads(self.verified_bytes("manifest.json"))
        if (not isinstance(data, dict) or not isinstance(data.get("files"), dict)
                or any(data.get(k) != self.index.get(k) for k in ("projectId", "runId"))
                or not {"request.json", "csi.npz"} <= data["files"].keys()):
            raise ValueError("Incomplete CSI manifest or identity mismatch")
        return data

    def detail(self) -> dict:
        summary = self.verified_summary()
        manifest = self.verified_manifest()
        request = json.loads(self.verified_bytes("request.json", manifest["files"]))
        if not isinstance(request, dict) or ("projectId" in request and request["projectId"] != self.index.get("projectId")):
            raise ValueError("CSI request identity mismatch")
        if summary["mode"] == "trajectory" and "trajectoryContext" not in summary:
            # Enrich the view only. Keep legacy results and their checksums intact.
            if all(k in request for k in ("maxDepth", "options", "combineMode")) and request.get("rxs") and (
                "antennaArraySize" in request["rxs"][0]
            ):
                summary = {**summary, "trajectoryContext": trajectory_context(request)}
        snapshot = {key: request[key] for key in ("buildings", "anchor", "txs", "rxs", "materials")}
        appearance = self.read_appearance({obj["id"] for obj in request["buildings"]})
        snapshot["appearance"] = appearance.mode
        if appearance.visual is not None:
            snapshot["visual"] = appearance.visual.model_dump(mode="json")
        return {
            "run": summary, "snapshot": snapshot,
            "fronthaulMbpsByTxId": self.index["fronthaulMbpsByTxId"],
        }

    def preview(self, sample_index: int, tx_id: str, rx_id: str, *, all_paths: bool = False, verify=False) -> dict:
        rx_index, tx_index = _preview_indices(self.index, sample_index, tx_id, rx_id)
        stream = BytesIO(self.verified_bytes("preview.zip"))
        with stream, zipfile.ZipFile(stream) as previews:
            preview = json.loads(previews.read(_preview_member(sample_index, rx_index, tx_index)))
        if not all_paths:
            return preview
        row_index = sample_index * len(self.index["rxIds"]) + rx_index
        checked = self.verified_bytes(EXTRA_PATHS_FILE) if preview.get("morePathsAvailable") else None
        return _with_additional_paths(self.storage, preview, row_index, tx_index, checked=checked)

    def write_export(self, destination: Path | BinaryIO, fronthaul: dict[str, float | None] | None) -> None:
        _ = self.summary
        _write_export(self.storage, destination, self.verified_manifest(), fronthaul)


class CsiRunStore:
    def __init__(self, root: Path | Directory):
        # A web deployment can explicitly configure an alias or a relative root.
        # The agent always passes a previously verified, pinned directory.
        self._anchor = root if isinstance(root, Directory) else None
        self.root = root.path if self._anchor else root.resolve()

    def project(self, project_id: UUID, *, create=False) -> Directory:
        if not isinstance(project_id, UUID):
            raise UnsafeStorage("Expected a project UUID")
        root = self._anchor or Directory.open(self.root, create=create)
        root.check()
        return root.child(str(project_id), create=create)

    def prepare(self, project_id: UUID) -> Path:
        """Legacy host entry point. In-process solvers use project() to retain the handle."""
        try:
            return self.project(project_id, create=True).path
        except UnsafeStorage as exc:
            raise CsiArchiveMismatch("CSI_ARCHIVE_LOCATION", "CSI project directory is redirected") from exc

    def publish(self, project_id: UUID, run: CsiRun, *, appearance: Appearance = Appearance("geometry"),
                checkpoint: Callable[[], None] | None = None,
                before_publish: Callable[[], None] | None = None) -> None:
        # Transfer ownership of a legacy TemporaryDirectory before examining any names.
        # A finalizer must never recursively delete whatever later occupies that path.
        if not isinstance(run.directory, Stage):
            run.directory._finalizer.detach()
        location = Path(run.directory.name)
        summary = run.summary
        run_id = summary.get("runId")
        project = self.root / str(project_id)
        try:
            if checkpoint is not None:
                checkpoint()
            if location.parent != project or not location.name.startswith(".stage-"):
                raise UnsafeStorage()
            parent = self.project(project_id)
            directory = parent.child(location.name)
            if isinstance(run.directory, Stage):
                same(directory.fd, run.directory.storage.fd)
            else:
                run.directory = Stage.adopt(directory)
            directory.check()
            # New runs also persist the request twice for offline replay. Reject
            # conflicting copies before committing, without rewriting older runs.
            request = (directory / "request.json").read_bytes()
            identities = (summary, run.manifest, run.manifest.get("settings"), json.loads(request))
            if (not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id)
                    or run.manifest.get("runId") != run_id
                    or any(not isinstance(row, dict) or row.get("projectId") != str(project_id) for row in identities)):
                raise CsiArchiveMismatch("CSI_ARCHIVE_IDENTITY", "CSI run does not belong to this project")
            if run.manifest["files"].get("request.json") != sha256(request).hexdigest():
                raise UnsafeStorage("Unbound solver request")
            packed_summary = _json_bytes(summary)
            packed_manifest = _json_bytes(run.manifest)
            (directory / "summary.json").write_bytes(packed_summary)
            (directory / "manifest.json").write_bytes(packed_manifest)
            with (directory / "preview.zip").open("xb") as file, zipfile.ZipFile(
                    file, "w", zipfile.ZIP_DEFLATED) as previews:
                for sample_index in range(len(summary["timeSeconds"])):
                    for rx_index in range(len(summary["rxIds"])):
                        if checkpoint is not None:
                            checkpoint()
                        for tx_index in range(len(summary["txIds"])):
                            previews.writestr(
                                _preview_member(sample_index, rx_index, tx_index),
                                _json_bytes(run.preview_at(sample_index, rx_index, tx_index)),
                            )
            files = ["preview.zip"]
            if (directory / EXTRA_PATHS_FILE).is_file():
                files.append(EXTRA_PATHS_FILE)
            hashes = {name: _sha256(directory / name) for name in files}
            hashes["summary.json"] = sha256(packed_summary).hexdigest()
            hashes["manifest.json"] = sha256(packed_manifest).hexdigest()
            appearance.save(directory, hashes)
            index_bytes = _json_bytes({
                "schemaVersion": _RECORD_VERSION,
                **{key: summary[key] for key in (*_LIST_FIELDS, "txIds", "rxIds", "timeSeconds")
                   if key in summary},
                "fronthaulMbpsByTxId": run.manifest["fronthaulMbpsByTxId"],
                "appearance": appearance.mode, "files": hashes,
            })
            (directory / "index.json").write_bytes(index_bytes)
            inventory = {"request.json": sha256(request).hexdigest(), **run.manifest["files"],
                         **hashes, "index.json": sha256(index_bytes).hexdigest()}
            # The source and target share one parent and filesystem. Until
            # this rename succeeds the staging directory is invisible to readers.
            if before_publish is not None:
                before_publish()
            bindings = verify_tree(directory, inventory)
            try:
                rename_exclusive(parent, directory, run_id)
            except OSError as exc:
                # A late collision may leave the original inode at the private claim.
                run.directory.name = str(directory.path)
                if exc.errno in (errno.EEXIST, errno.ENOTEMPTY, errno.EISDIR, errno.ENOTDIR, errno.ELOOP):
                    raise CsiArchiveMismatch("CSI_ARCHIVE_CONFLICT", "CSI archive name is occupied. Both entries retained.") from exc
                raise
            try:
                committed = parent.child(run_id)
                same(directory.fd, committed.fd)
                verify_tree(committed, inventory, bindings=bindings)
            except OSError as exc:
                raise CsiArchiveMismatch("CSI_ARCHIVE_UNCONFIRMED",
                                         "Publication identity is uncertain. Preserve all entries.") from exc
        except (UnsafeStorage, FileNotFoundError) as exc:
            raise CsiArchiveMismatch("CSI_ARCHIVE_LOCATION", "Cannot confirm the CSI storage location. Inspect retained data.") from exc
        finally:
            if isinstance(run.directory, Stage):
                run.directory.cleanup()  # closes the descriptor only

    def get(self, project_id: UUID, run_id: str) -> ArchivedCsiRun | None:
        if not _RUN_ID.fullmatch(run_id):
            return None
        try:
            directory = self.project(project_id).child(run_id)
            index = _read_json(directory / "index.json")
            directory.check()
        except (FileNotFoundError, UnsafeStorage):
            return None
        if (not isinstance(index, dict) or index.get("schemaVersion") != _RECORD_VERSION
                or index.get("projectId") != str(project_id) or index.get("runId") != run_id):
            return None
        return ArchivedCsiRun(directory.path, index, directory)

    def list(self, project_id: UUID) -> list[dict]:
        try:
            project = self.project(project_id)
        except (FileNotFoundError, UnsafeStorage):
            return []
        rows = []
        for name in project.names():
            if not _RUN_ID.fullmatch(name):
                continue
            try:
                record = self.get(project_id, name)
                if record is not None:
                    data = record.verified_summary()
                    rows.append({key: data[key] for key in _LIST_FIELDS if key in data})
            except (OSError, ValueError, TypeError, KeyError):
                # An unreadable sibling cannot establish a history entry.
                continue
        project.check()
        return sorted(rows, key=lambda row: (row["createdAtUtc"], row["runId"]), reverse=True)
