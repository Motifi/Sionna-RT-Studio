"""One set of strict input models for Python callers and MCP tool discovery."""
from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, ValidationError, model_validator

from ..models import BuildingSpec

API_VERSION = "1.0"
Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")]
Id = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Uuid = Annotated[str, Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$")]
Revision = Annotated[int, Field(ge=1, le=2_147_483_647)]
Horizontal = Annotated[FiniteFloat, Field(ge=-250, le=250)]
Array = Annotated[list[Annotated[int, Field(ge=1, le=4)]], Field(min_length=2, max_length=2)]
Pattern = Literal["iso", "dipole", "hw_dipole", "tr38901"]


class AgentError(Exception):
    def __init__(self, code: str, message: str, *, issues: list[dict] | None = None):
        super().__init__(message)
        self.code, self.issues = code, issues or []

    def as_dict(self) -> dict:
        return {"code": self.code, "message": str(self), "issues": self.issues}


def invalid(exc: ValidationError) -> AgentError:
    issues = [{"field": ("/" + "/".join(map(str, e["loc"])))[:160], "reason": e["msg"][:240]}
              for e in exc.errors(include_input=False, include_context=False, include_url=False)[:12]]
    return AgentError("INVALID_ARGUMENT", "Fix the listed fields using the tool schema. No change was made.",
                      issues=issues)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Block(Input):
    """Closed rectangular building, centered at eastM,northM, from z=0. Length east, width north."""
    id: Id
    eastM: Horizontal
    northM: Horizontal
    lengthM: FiniteFloat = Field(ge=0.25, le=150)
    widthM: FiniteFloat = Field(ge=0.25, le=150)
    heightM: FiniteFloat = Field(ge=1, le=120)
    material: Literal["itu_concrete", "itu_brick", "itu_glass", "itu_metal", "itu_wood", "itu_plasterboard"]

    @model_validator(mode="after")
    def footprint(self):
        if self.lengthM * self.widthM < .5:
            raise ValueError("A closed block needs a footprint of at least 0.5 m²")
        return self


class Template(BuildingSpec):
    """Studio floor plan. ENU center east/north and all lengths in m. 2.7–6 m per floor. Rotation CCW from east."""
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    id: Id
    east: Horizontal
    north: Horizontal
    baseZ: FiniteFloat = Field(default=0, ge=0, le=0)
    height: FiniteFloat = Field(ge=3, le=36)
    floors: int = Field(ge=1, le=6)
    rotationDeg: FiniteFloat = Field(default=0, ge=0, lt=360)


class Device(Input):
    """Phase center. upM is absolute ENU height above z=0, even on a roof."""
    id: Id
    eastM: Horizontal
    northM: Horizontal
    upM: FiniteFloat = Field(ge=.05, le=200)


class AccessPoint(Device):
    powerDbm: FiniteFloat = Field(ge=-60, le=60, description="Total conducted AP transmit power, dBm.")
    azimuthDeg: FiniteFloat = Field(default=0, ge=0, lt=360, description="Clockwise from north, 90 = east.")
    elevationDeg: FiniteFloat = Field(default=0, ge=-90, le=90, description="Positive above horizon.")


class Radio(Input):
    """CIR + CFR. Arrays are [horizontal,vertical], V polarization, uniform on each side."""
    carrierFrequencyGhz: FiniteFloat = Field(ge=1, le=100)
    maxDepth: int = Field(default=0, ge=0, le=3, description="0 LOS only. Positive depth also enables specular rays.")
    refraction: bool = False
    txArray: Array = Field(default=[1, 1])
    rxArray: Array = Field(default=[1, 1])
    txPattern: Pattern = "iso"
    rxPattern: Pattern = "iso"
    numSubcarriers: int = Field(default=64, ge=1, le=256)
    subcarrierSpacingKhz: FiniteFloat = Field(default=30, ge=1, le=1000)
    normalizeDelays: bool = Field(default=False, description="Shift CIR/CFR delay origin to first path per link. Path delays stay absolute.")
    pathSamplesPerSource: int = Field(default=10_000, ge=10_000, le=200_000)
    pathSeed: int = Field(default=42, ge=0, le=2_147_483_647)
    systemBandwidthMhz: FiniteFloat = Field(default=100, ge=1, le=1000)
    noiseFigureDb: FiniteFloat = Field(default=7, ge=0, le=40)

    @model_validator(mode="after")
    def propagation(self):
        if self.refraction and self.maxDepth == 0:
            raise ValueError("refraction requires maxDepth >= 1")
        return self


class Scene(Input):
    """A complete local model. No filenames, scripts, remote URLs or active browser state."""
    name: Label
    coordinateFrame: Literal["ENU_m"]
    blocks: list[Block] = Field(default_factory=list, max_length=16)
    template: Template | None = None
    aps: list[AccessPoint] = Field(min_length=1, max_length=4)
    ues: list[Device] = Field(min_length=1, max_length=4)
    radio: Radio

    @model_validator(mode="after")
    def identities_and_positions(self):
        devices = [*self.aps, *self.ues]
        ids = [s.id for s in [*self.blocks, *devices]]
        if len(set(ids)) != len(ids):
            raise ValueError("Block, AP and UE IDs must all be unique")
        if self.template and any(i == self.template.id or i.startswith(self.template.id + "--") for i in ids):
            raise ValueError("The template ID and its component prefix are reserved")
        for i, d in enumerate(devices):
            if any(math.dist((d.eastM, d.northM, d.upM), (o.eastM, o.northM, o.upM)) < .01 for o in devices[:i]):
                raise ValueError("Device centers must be at least 0.01 m apart")
            for b in self.blocks:
                if (abs(d.eastM - b.eastM) <= b.lengthM / 2 + .001 and
                        abs(d.northM - b.northM) <= b.widthM / 2 + .001 and d.upM <= b.heightM + .001):
                    raise ValueError(f"Move {d.id} outside solid block {b.id} with at least 1 mm clearance")
        return self


class Create(Input):
    requestKey: Key = Field(description="New stable key per project creation. Repeat exactly to recover a prior reply.")
    model: Scene


class Project(Input):
    projectId: Uuid


class Update(Project):
    expectedRevision: Revision
    model: Scene


class Read(Project):
    revision: Revision | None = None


class Snapshot(Project):
    revision: Revision


class Start(Snapshot):
    validationId: str = Field(pattern="^[0-9a-f]{64}$", description="Receipt from studio_validate for this exact revision.")
    requestKey: Key = Field(description="Stable within this project. Reuse to poll the same job. New key for another solve.")


class Job(Project):
    jobId: Uuid


class Run(Project):
    runId: str = Field(pattern="^[0-9a-f]{32}$")


class Link(Run):
    apId: Id
    ueId: Id


class Paths(Link):
    offset: int = Field(default=0, ge=0, le=1_000_000)
    limit: int = Field(default=5, ge=1, le=20)


class Spectrum(Link):
    txPort: int = Field(default=0, ge=0, le=15)
    rxPort: int = Field(default=0, ge=0, le=15)
    offset: int = Field(default=0, ge=0, le=255)
    limit: int = Field(default=16, ge=1, le=64)


class Page(Input):
    offset: int = Field(default=0, ge=0, le=2_147_483_647)
    limit: int = Field(default=20, ge=1, le=50)
