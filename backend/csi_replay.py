"""Replay one archived CSI calculation without the Studio service."""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import sys
import shutil
import xml.etree.ElementTree as ET
from tempfile import TemporaryDirectory


def _verify_files(folder, files: dict[str, str], snapshot: Path | None = None) -> None:
    """Only a private, verified snapshot may be passed to native path consumers."""
    from backend.archive_fs import Directory

    source = folder if isinstance(folder, Directory) else Directory.open(folder)
    if snapshot is not None:
        if not {"request.json", "scene.xml", "csi.npz"} <= files.keys():
            raise ValueError("Incomplete replay bundle")
        (snapshot / "meshes").mkdir()
    for name, digest in files.items():
        member = source.member(name)
        if snapshot is not None and (name in {"request.json", "scene.xml"} or name.startswith("meshes/")):
            data = member.read_bytes()
            checksum = hashlib.sha256(data)
            (snapshot / name).write_bytes(data)
        else:
            checksum = hashlib.sha256()
            with member.open("rb") as file:
                for chunk in iter(lambda: file.read(1024 * 1024), b""):
                    checksum.update(chunk)
        if checksum.hexdigest() != digest:
            raise ValueError(f"Replay file checksum differs: {name}")
    source.check()
    if snapshot is not None:
        check_meshes((snapshot / "scene.xml").read_bytes(), files)


def check_meshes(xml: bytes, files: dict) -> None:
    try:
        scene = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError("Invalid archived scene") from exc
    meshes = {k for k in files if k.startswith("meshes/")}
    refs = {node.get("value") for node in scene.iter() if node.get("name") == "filename"}
    if (scene.tag != "scene" or not meshes or meshes != refs
            or any(node.tag in ("include", "path") for node in scene.iter())
            or any(k.count("/") != 1 or not k.endswith(".ply") for k in meshes)):
        raise ValueError("Invalid archived mesh references")


def _configure_variant(original: str | None) -> None:
    from backend.runtime_env import configure_drjit_llvm_path
    from backend.solver_runtime import BACKENDS

    configure_drjit_llvm_path()
    import mitsuba as mi

    requested = os.environ.get("SRTS_MITSUBA_VARIANT")
    if requested and requested not in BACKENDS:
        raise ValueError(f"Unsupported SRTS_MITSUBA_VARIANT: {requested}")
    variants = [requested] if requested else dict.fromkeys(
        variant for variant in (original, *BACKENDS) if variant in BACKENDS
    )
    failures = []
    for variant in variants:
        if variant not in mi.variants():
            failures.append(f"{variant}: not compiled into this Mitsuba build")
            continue
        try:
            mi.set_variant(variant)
            return
        except (ImportError, RuntimeError) as exc:
            reason = str(exc).strip().splitlines()
            failures.append(f"{variant}: {reason[0] if reason else type(exc).__name__}")
    raise RuntimeError("No usable Mitsuba variant. " + " ".join(failures))


def replay(folder: Path) -> None:
    from backend.archive_fs import Directory, agent_root
    from backend.csi_runs import CsiRunRequest, _calculate_csi, _json_bytes, resolve_inputs
    from backend.scene_build import load_scene_file
    from backend.solver_runtime import solver_runtime

    root = Directory.open(agent_root(folder.absolute()))
    manifest = json.loads((root / "manifest.json").read_bytes())
    with TemporaryDirectory(prefix="srts-replay-") as tmp:
        temporary = Path(tmp)
        _verify_files(root, manifest["files"], temporary)
        request = json.loads((temporary / "request.json").read_bytes())
        saved = request.pop("resolved")
        req = CsiRunRequest.model_validate(request)
        resolved = resolve_inputs(req)
        if (saved != json.loads(_json_bytes(asdict(resolved)))
                or manifest["settings"] != req.model_dump(mode="json", exclude={"buildings"})):
            raise ValueError("Inconsistent replay inputs")
        _configure_variant(manifest["solverRuntime"]["variant"])
        scene = load_scene_file(temporary / "scene.xml", req.freqGhz, req.materials)
        _calculate_csi(temporary, req, scene, resolved)
        output = root / "csi-replay.npz"
        with (temporary / "csi.npz").open("rb") as src, output.open("xb") as dest:
            shutil.copyfileobj(src, dest)
            dest.flush()
            output.check(dest.fileno())
        root.check()
    print(f"Replayed {manifest['runId']} ({manifest['sceneId']}) as csi-replay.npz")
    print(json.dumps(solver_runtime()))


if __name__ == "__main__":
    # Never put the supplied bundle on sys.path. Running *any* script from
    # an unknown archive already grants it code execution before this check.
    entry = Path(__file__).resolve()
    if not sys.flags.isolated or entry.name != "csi_replay.py" or len(sys.argv) != 2:
        sys.exit("Use python -I -B /trusted/backend/csi_replay.py /path/to/trusted/extraction")
    sys.path.insert(0, str(entry.parents[1]))
    try:
        replay(Path(sys.argv[1]))
    except (OSError, ValueError, RuntimeError, ImportError, KeyError, TypeError) as exc:
        sys.exit(f"CSI replay failed: {exc}")
