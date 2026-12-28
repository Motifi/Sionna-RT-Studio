"""Optional display geometry, kept out of solver inputs and portable CSI bundles."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .models import ENUVector
from .record_codec import pack_record, unpack_record
from .scene_package import _MAX_GLTF, _visual_nodes

VISUAL_FILE = "appearance.json.gz"
_MAX_RECORD = 26 * 1024 * 1024  # 16 MiB GLB as base64 and up to 4096 escaped bindings.


class VisualBinding(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    origin: ENUVector


class SceneVisual(BaseModel):
    glb: str = Field(max_length=4 * ((_MAX_GLTF + 2) // 3))
    bindings: list[VisualBinding] = Field(max_length=4096)


@dataclass(frozen=True)
class Appearance:
    mode: Literal["model", "geometry", "legacy", "unavailable"]
    visual: SceneVisual | None = None

    @classmethod
    def capture(cls, visual: SceneVisual | None, object_ids: set[str]) -> Appearance:
        if visual is None:
            return cls("geometry")
        # Apply the same offline-resource and allocation checks as a scene package.
        try:
            roots = _visual_nodes(base64.b64decode(visual.glb, validate=True))
        except (ValueError, RecursionError):
            return cls("unavailable")
        ids = {binding.id for binding in visual.bindings}
        if not ids or len(ids) != len(visual.bindings) or not ids <= roots & object_ids:
            return cls("unavailable")
        return cls("model", visual)

    def save(self, directory: Path, files: dict[str, str]) -> None:
        if self.visual is None:
            return
        packed = pack_record(self.visual.model_dump(mode="json"), _MAX_RECORD)
        (directory / VISUAL_FILE).write_bytes(packed)
        files[VISUAL_FILE] = sha256(packed).hexdigest()

    @classmethod
    def read(cls, directory: Path, index: dict, object_ids: set[str]) -> Appearance:
        mode = index.get("appearance", "legacy")
        if mode in ("geometry", "legacy", "unavailable"):
            return cls(mode)
        if mode != "model":
            return cls("unavailable")
        try:
            with (directory / VISUAL_FILE).open("rb") as stream:
                packed = stream.read(_MAX_RECORD + 1)
            if len(packed) > _MAX_RECORD or sha256(packed).hexdigest() != index["files"][VISUAL_FILE]:
                return cls("unavailable")
            visual = SceneVisual.model_validate(unpack_record(packed, _MAX_RECORD))
            return cls.capture(visual, object_ids)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            # A missing or damaged appearance must not block playback or a new trace.
            return cls("unavailable")
