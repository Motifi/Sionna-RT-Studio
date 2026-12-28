"""Read-only A3 comparison of a refinement with its own recorded parent."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
import math

import numpy as np

from .csi_runs import handover_rows
from .handover import ASSOCIATION_VERSION, replay_association
from .models import HandoverConfig, TxLinkMetrics
from .ticks import match_ticks

_TIME_EPS = 1e-9  # seconds, only for round-off when reconstructing full-route times
_POSITION_EPS = 1e-6  # metres in the common ENU frame


@dataclass(frozen=True)
class _Sample:
    index: int
    time: float
    origin: float
    links: list[TxLinkMetrics]

    @property
    def absolute(self) -> float:
        return self.origin + self.time


def _samples(run: dict, origin: float) -> list[_Sample]:
    if not 2 <= len(run["timeSeconds"]) <= 100:
        raise ValueError("Invalid recorded sample count")
    return [_Sample(i, run["timeSeconds"][i], origin, links)
            for i, links in enumerate(handover_rows(run))]


def _aligned_indices(parent: dict, local: dict, start: float, end: float) -> list[tuple[int, int]]:
    times = parent["timeSeconds"]
    grid = [start + t for t in local["timeSeconds"]]
    if (not 0 <= start < end <= times[-1] or abs(grid[-1] - end) > _TIME_EPS):
        raise ValueError("The refinement window is outside the recorded route")
    pairs = match_ticks(times, grid, _TIME_EPS)
    first, stop = bisect_left(times, start), bisect_right(times, end)
    meta = local["refinement"]
    center = meta["centerSampleIndex"], meta["localCenterIndex"]
    if ([i for i, _ in pairs] != list(range(first, stop))
            or not all(type(k) is int for k in center) or center not in pairs):
        raise ValueError("The refinement is missing a recorded sample or its center")

    # Only validate the saved polyline here. No interpolation of RSS or association.
    positions = np.asarray(parent["rxPositions"], dtype=float)
    refined = np.asarray(local["rxPositions"], dtype=float)
    if (positions.shape != (len(times), 1, 3) or refined.shape != (len(grid), 1, 3)
            or not np.isfinite(positions).all() or not np.isfinite(refined).all()):
        raise ValueError("Invalid recorded receiver coordinates")
    path = np.column_stack([np.interp(grid, times, axis) for axis in positions[:, 0, :].T])
    if (not np.allclose(refined[:, 0, :], path, atol=_POSITION_EPS, rtol=0)
            or any(math.dist(positions[i, 0], refined[j, 0]) > _POSITION_EPS for i, j in pairs)):
        raise ValueError("The two routes are not aligned in position")
    return pairs


def _replay(samples: list[_Sample], config: HandoverConfig, begin: int, stop: int, *, observed=False) -> dict:
    # Preserve the local clock's precision even far along a long parent route.
    durations = [0.0] + [b.time - a.time if a.origin == b.origin else b.absolute - a.absolute
                         for a, b in zip(samples, samples[1:])]
    result = replay_association([s.links for s in samples], durations, config)
    events = []
    for event in result["events"]:
        i = event["stepIndex"]
        if not begin <= i < stop:
            continue
        sample = samples[i]
        first = event["firstQualifiedStep"]
        elapsed = event["elapsedS"]
        events.append({
            "from": sample.links[event["fromIdx"]].txId, "to": sample.links[event["toIdx"]].txId,
            "stepIndex": sample.index, "timeS": sample.absolute, "pingPong": event["pingPong"],
            "firstQualifiedS": samples[first].absolute, "creditedFromS": samples[first].absolute,
            "previousMs": max(0.0, elapsed - durations[i]) * 1000, "elapsedMs": elapsed * 1000,
        })
    serving = result["servingIdx"]
    initial = serving[begin]
    view = {"count": stop - begin, "events": events,
            "firstTxId": samples[begin].links[initial].txId if initial >= 0 else None}
    if observed:
        # Keep the AP identity during a TTT even when that AP no longer has a
        # path. A full outage releases the AP. Both remain in the denominator.
        view["serving"] = [
            {"txId": s.links[k].txId if k >= 0 else None,
             "dbm": s.links[k].receivedPowerDbm if k >= 0 and s.links[k].numPaths else None}
            for k, s in zip(serving, samples)
        ]
    return view


def compare_window(parent: dict, local: dict, config: HandoverConfig) -> dict:
    """Replay one policy. Use only local measurements inside each control window."""
    meta = local.get("refinement")
    if (not isinstance(meta, dict) or parent.get("refinement") or not parent.get("runId")
            or meta.get("parentRunId") != parent["runId"] or parent["runId"] == local.get("runId")
            or len(parent["rxIds"]) != 1 or any(parent[key] != local[key] for key in
                ("projectId", "sceneId", "rxIds", "txIds", "txPositions", "carrierFrequencyGhz"))):
        raise ValueError("Requires a local refinement and its matching full trajectory")
    start, end = meta["startTimeS"], meta["endTimeS"]
    if not all(type(x) in (float, int) and math.isfinite(x) for x in (start, end)):
        raise ValueError("Invalid comparison window")
    full, dense = _samples(parent, 0), _samples(local, start)
    pairs = _aligned_indices(parent, local, start, end)
    first, last = pairs[0][0], pairs[-1][0]
    prefix = full[:first]  # strictly before the window, including pending timers and ping-pong history
    keep = {j for _, j in pairs} | {0, len(dense) - 1}
    sparse = [s for s in dense if s.index in keep]

    def with_history(window: list[_Sample]) -> dict:
        return _replay(prefix + window, config, len(prefix), len(prefix) + len(window))

    return {
        "parentRunId": parent["runId"], "localRunId": local["runId"], "policy": config.model_dump(),
        "associationVersion": ASSOCIATION_VERSION,
        "startTimeS": start, "endTimeS": end, "prefixCount": len(prefix),
        "shared": [{"parentIndex": i, "localIndex": j, "timeS": full[i].time} for i, j in pairs],
        "full": _replay(full, config, first, last + 1, observed=True),
        "sparseHistory": with_history(sparse), "sparseReset": _replay(sparse, config, 0, len(sparse)),
        "denseHistory": with_history(dense), "local": _replay(dense, config, 0, len(dense), observed=True),
    }
