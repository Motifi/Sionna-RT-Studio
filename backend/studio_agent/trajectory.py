"""Explicit ENU sample plans and discrete A3 over verified Studio measurements."""
from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
from typing import Literal

from pydantic import ConfigDict, Field, FiniteFloat, ValidationError, model_validator

from ..csi_runs import CsiRunRequest, handover_rows
from ..handover import ASSOCIATION_VERSION, analyze_handover
from ..models import HandoverConfig
from . import contract as c
from .model import canonical, compile_request, validate_model
from .workspace import not_found


class Sample(c.Input):
    x: c.Horizontal
    y: c.Horizontal
    z: FiniteFloat = Field(ge=.05, le=200, description="Absolute antenna centre ENU z in metres.")
    timeS: FiniteFloat = Field(ge=0, le=3600)


class Policy(HandoverConfig):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Plan(c.Input):
    coordinateFrame: Literal["ENU_m"]
    ueId: c.Id
    samples: list[Sample] = Field(min_length=2, max_length=100)
    handover: Policy

    @model_validator(mode="after")
    def check_axis(self):
        if self.samples[0].timeS != 0:
            raise ValueError("Start at zero seconds")
        for a, b in zip(self.samples, self.samples[1:]):
            # Compare the shortest round-tripping decimal seconds, without a tolerance band.
            if Decimal(str(b.timeS)) - Decimal(str(a.timeS)) < Decimal("0.000001"):
                raise ValueError("Increase sample times by at least 1 microsecond")
        return self


class Check(c.Snapshot):
    plan: Plan

    def input_hash(self):
        # Same calculation for original requests and delayed retries, without a GPU.
        return sha256(canonical(self.model_dump(mode="json", include={"projectId", "revision", "plan"})).encode()).hexdigest()


class Start(Check):
    validationId: str = Field(pattern=r"^[0-9a-f]{64}\.[0-9a-f]{64}$")
    requestKey: c.Key


class Page(c.Run):
    offset: int = Field(default=0, ge=0, le=99)
    limit: int = Field(default=10, ge=1, le=20)


class Trial(Page):
    timeToTriggerMs: FiniteFloat = Field(ge=0, le=5120)


def compile_plan(p: Check, spec: c.Scene):
    plan = p.plan
    if spec.template or len(spec.ues) != 1 or spec.ues[0].id != plan.ueId or len(spec.aps) < 2:
        raise c.AgentError("INVALID_SCENE", "Use 2–4 APs, exactly the selected UE and solid blocks only.")
    # Apply the model's AP clearance and closed block checks at every actual sample.
    raw = spec.model_dump()
    for i, s in enumerate(plan.samples):
        raw["ues"] = [dict(id=plan.ueId, eastM=s.x, northM=s.y, upM=s.z)]
        try:
            c.Scene.model_validate(raw)
        except ValidationError as exc:
            raise c.AgentError("INVALID_SCENE", "Move this sample.",
                               issues=[{"field": f"/plan/samples/{i}", "reason": exc.errors()[0]["msg"]}]) from exc
    req = compile_request(p.projectId, spec)
    return CsiRunRequest.model_validate({
        **req.model_dump(), "mode": "trajectory", "waypointFrame": plan.coordinateFrame,
        "waypoints": [s.model_dump(exclude={"timeS"}) for s in plan.samples],
        "timeSeconds": [s.timeS for s in plan.samples], "deriveTimeFromSpeed": False,
        "handover": plan.handover.model_dump(),
    })


def receipt(p, req, scene_id, runtime, version):
    # validate_model signature plus the association policy version.
    binding = dict(request=req.model_dump(mode="json"), revision=p.revision,
                   sceneId=scene_id, runtime=runtime, associationVersion=version)
    return p.input_hash() + "." + sha256(canonical(binding).encode()).hexdigest()


def validate_plan(p, spec):
    req = compile_plan(p, spec)
    check = validate_model(req, p.revision, spec)
    times = req.timeSeconds
    gaps = [1000 * (b - a) for a, b in zip(times, times[1:])]
    for key in ("links", "cfrBytes", "cirBytesPerPathSlot"):
        check[key] *= len(times)
    positions = check.pop("resolvedPositionsM")
    check.update(validationId=receipt(p, req, check["sceneId"], check["runtime"], ASSOCIATION_VERSION),
                 associationVersion=ASSOCIATION_VERSION, plan=p.plan.model_dump(mode="json"),
                 apPositionsM={tx.id: positions[tx.id] for tx in req.txs},
                 sampleCount=len(times), maxGapMs=max(gaps), minGapMs=min(gaps),
                 intervalsLongerThanPositiveTtt=sum(
                     g > req.handover.timeToTriggerMs + 1e-9 for g in gaps if req.handover.timeToTriggerMs > 0))
    return req, check


def verify_plan(work, summary, saved):
    req = CsiRunRequest.model_validate(saved)
    pid = summary["projectId"]
    origin = summary["agentSource"]
    points = [dict(x=v.x, y=v.y, z=v.z, timeS=t) for v, t in zip(req.waypoints, req.timeSeconds)]
    plan = Plan(coordinateFrame=req.waypointFrame, ueId=req.rxs[0].id, samples=points,
                handover=req.handover.model_dump())
    p = Check(projectId=pid, revision=origin["revision"], plan=plan)
    spec = c.Scene.model_validate_json(work.read(pid, p.revision)["model"])
    expected = compile_plan(p, spec)
    position = [[[v.x, v.y, v.z]] for v in req.waypoints]
    if (summary["shape"] != [len(points), 1, spec.radio.rxArray[0] * spec.radio.rxArray[1],
                             len(spec.aps), spec.radio.txArray[0] * spec.radio.txArray[1], req.numSubcarriers]
            or saved != expected.model_dump(mode="json")
            or summary["rxPositions"] != position or summary["timeSeconds"] != req.timeSeconds
            or summary["txIds"] != [d.id for d in req.txs] or summary["rxIds"] != [plan.ueId]
            or origin["validationId"] != receipt(p, req, summary["sceneId"], summary["solverRuntime"],
                                                  ASSOCIATION_VERSION)):
        raise ValueError("Inconsistent archived inputs")
    if not isinstance(summary["execution"], dict) or summary["execution"].get("pairCount") != len(points) * len(spec.aps):
        raise ValueError("Missing execution metadata")
    rows = handover_rows(summary)
    analysis, observations = timeline(rows, req.timeSeconds, req.handover)
    if summary["handover"] != analysis:
        raise ValueError("Recorded A3 differs from the supported policy")
    return req, rows, analysis, observations


def timeline(rows, times, config):
    observations = []
    durations = [0., *(b - a for a, b in zip(times, times[1:]))]
    analysis = analyze_handover(rows, durations, config, observations=observations)
    return analysis.model_dump(mode="json"), observations


def read_page(work, args):
    from .results import verify_run, ARCHIVE_ERRORS

    row = work.db.execute("SELECT * FROM jobs WHERE project=? AND run=? AND state='succeeded'",
                          (args.projectId, args.runId)).fetchone()
    if row is None:
        raise not_found()
    origin = dict(jobId=row["job"], revision=row["revision"], validationId=row["validation"])
    try:
        summary, (req, rows, analysis, observations) = verify_run(
            work, args.projectId, args.runId, origin, "trajectory")
        times = req.timeSeconds
        config = req.handover
        trial = isinstance(args, Trial)
        if trial:
            config = config.model_copy(update={"timeToTriggerMs": args.timeToTriggerMs})
            analysis, observations = timeline(rows, times, config)
    except ARCHIVE_ERRORS as exc:
        raise c.AgentError("ARCHIVE_INVALID", "Cannot verify original trajectory and recorded A3.") from exc

    ids = summary["txIds"]
    if args.offset >= len(times):
        raise c.AgentError("OUT_OF_RANGE", "Offset must identify a sample in this run.")
    stop = min(len(times), args.offset + args.limit)
    events = {e["stepIndex"]: e for e in analysis["events"]}
    samples = []
    for i in range(args.offset, stop):
        obs = observations[i]
        candidates = [{"apId": ids[t["index"]], "firstQualifiedStep": t["firstQualifiedStep"],
                       "firstQualifiedS": times[t["firstQualifiedStep"]], "elapsedMs": t["elapsedMs"],
                       "ready": t["ready"]} for t in obs["candidates"]]
        samples.append({
            "index": i, "timeS": times[i], "positionM": summary["rxPositions"][i][0],
            "links": [{"apId": link.txId, "numPaths": link.numPaths,
                       "rssDbm": link.receivedPowerDbm if link.numPaths else None} for link in rows[i]],
            "bestApId": ids[obs["best"]] if obs["best"] >= 0 else None,
            "priorServingApId": ids[obs["prior"]] if obs["prior"] >= 0 else None,
            "servingApId": analysis["servingTxIds"][i], "candidates": candidates, "event": events.get(i),
        })
    latest = work.latest(args.projectId)["revision"]
    return {**summary["agentSource"], "projectId": args.projectId, "runId": args.runId,
            "latestRevision": latest, "isCurrentRevision": latest == summary["agentSource"]["revision"],
            "coordinateFrame": "ENU_m", "apIds": ids, "ueId": req.rxs[0].id,
            "sceneId": summary["sceneId"], "runtime": summary["solverRuntime"], "cfrShape": summary["shape"],
            "carrierFrequencyGhz": req.freqGhz, "execution": summary["execution"],
            "source": "archiveReplay" if trial else "recorded", "associationVersion": analysis["associationVersion"],
            "recordedConfig": req.handover.model_dump(), "config": config.model_dump(),
            "handoverCount": analysis["handoverCount"], "sampleCount": len(times),
            "offset": args.offset, "nextOffset": stop if stop < len(times) else None, "samples": samples}
