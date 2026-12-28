"""Sampled A3-style association over per-AP received powers.

The first observed qualifying point starts a timer at zero. Only a pair of
consecutive qualifying samples credits their time interval. Conditions
between observations are unknown. This simulation does not model the full
measurement, filtering, reporting and signaling procedures of a radio system.
"""
from __future__ import annotations

import math

from .models import HandoverAnalysis, HandoverConfig, HandoverEvent, TxLinkMetrics

# The API's finite no-path sentinel (see solver._empty_metrics).
NO_PATH_DBM = -200.0
ASSOCIATION_VERSION = 3


def step_durations(rx_positions: list[list[float]], speed_ms: float) -> list[float]:
    """Seconds elapsed arriving at each waypoint (index 0 -> 0.0)."""
    if speed_ms <= 0:
        return [0.0] * len(rx_positions)
    out = [0.0]
    for i in range(1, len(rx_positions)):
        out.append(math.dist(rx_positions[i - 1], rx_positions[i]) / speed_ms)
    return out


def a3_association(
    rss_dbm: list[list[float]],
    dt_s: list[float],
    hysteresis_db: float = 3.0,
    ttt_s: float = 0.16,
    ping_pong_window_s: float = 1.0,
    *,
    reachable: list[list[bool]] | None = None,
    observations: list[dict] | None = None,
) -> dict:
    """Run the A3 state machine over ``rss_dbm[step][tx]``.

    ``dt_s[i]`` is the time spent traveling into step ``i`` (0 for the first).
    Returns per-step serving indices (-1 = nothing reachable), handover events,
    and the instantaneous (hysteresis-free) switch count as the baseline.
    """
    num_steps = len(rss_dbm)
    if num_steps == 0:
        return {"servingIdx": [], "events": [], "instantaneousChanges": 0}
    num_tx = len(rss_dbm[0])
    if (not num_tx or len(dt_s) != num_steps or dt_s[0] != 0
            or any(not math.isfinite(d) or d < 0 for d in dt_s)
            or any(len(row) != num_tx for row in rss_dbm)):
        raise ValueError("A3 requires aligned RSS rows and finite, nonnegative intervals starting with zero")

    # Numeric-only callers historically supplied -200 dBm as a sentinel.
    # Solver results have explicit path counts, including valid weaker links.
    if reachable is None:
        reachable = [[power > NO_PATH_DBM for power in row] for row in rss_dbm]
    elif len(reachable) != num_steps or any(len(row) != num_tx for row in reachable):
        raise ValueError("A3 requires a reachability flag for each AP and sample")

    def best(step: int) -> int:
        return max((t for t in range(num_tx) if reachable[step][t]),
                   key=rss_dbm[step].__getitem__, default=-1)

    # Baseline: how often the instantaneous argmax flips (what the UI's
    # serving-cell readout does today).
    inst = [best(i) for i in range(num_steps)]
    instantaneous_changes = sum(
        1 for a, b in zip(inst, inst[1:]) if b != a and b != -1 and a != -1
    )

    serving = inst[0]
    # A live timer with zero elapsed time differs from an inactive one.
    first_qualified: list[int | None] = [None] * num_tx
    elapsed = [0.0] * num_tx
    clock = []
    serving_series: list[int] = []
    events: list[dict] = []
    now = 0.0
    last_ho_time: float | None = None
    last_ho_from = -1

    for i in range(num_steps):
        now += dt_s[i]
        clock.append(now)
        if observations is not None:
            candidates = []
            observations.append({"best": inst[i], "prior": serving, "candidates": candidates})
        if inst[i] == -1 or serving == -1:
            # An outage ends the association. Reacquisition is not a
            # handover, and no dwell or ping-pong history crosses a gap.
            serving = inst[i]
            first_qualified = [None] * num_tx
            last_ho_time = None
            last_ho_from = -1
            serving_series.append(serving)
            continue

        row = rss_dbm[i]
        ready = []
        for t in range(num_tx):
            qualifies = (t != serving and reachable[i][t]
                         and (not reachable[i][serving] or row[t] > row[serving] + hysteresis_db))
            if not qualifies:
                first_qualified[t] = None
                continue
            if first_qualified[t] is None:
                first_qualified[t] = i
                elapsed[t] = 0.0
            else:
                elapsed[t] += dt_s[i]
            # Account for sub-picosecond rounding at equality without
            # turning a positive TTT into an immediate one.
            if (elapsed[t] >= ttt_s or
                    math.isclose(elapsed[t], ttt_s, rel_tol=0, abs_tol=min(1e-12, ttt_s * 1e-9))):
                ready.append(t)

            if observations is not None:
                candidates.append({"index": t, "firstQualifiedStep": first_qualified[t],
                                   "elapsedMs": elapsed[t] * 1000, "ready": t in ready})

        # Hand over to the strongest neighbor whose condition still holds and
        # whose TTT has expired (with TTT=0 this is the bare hysteresis test).
        # ready follows input AP order. Equal power keeps its first entry,
        # even if another eligible timer started earlier within this sample gap.
        if ready:
            target = max(ready, key=lambda t: row[t])
            first = first_qualified[target]
            assert first is not None
            ping_pong = (
                target == last_ho_from
                and last_ho_time is not None
                and (now - last_ho_time) <= ping_pong_window_s + 1e-12
            )
            events.append({
                "stepIndex": i,
                "timeS": now,
                "fromIdx": serving,
                "toIdx": target,
                "pingPong": bool(ping_pong),
                "firstQualifiedStep": first,
                "firstQualifiedS": clock[first],
                "elapsedS": elapsed[target],
            })
            last_ho_time = now
            last_ho_from = serving
            serving = target
            first_qualified = [None] * num_tx
        serving_series.append(serving)

    return {
        "servingIdx": serving_series,
        "events": events,
        "instantaneousChanges": instantaneous_changes,
    }


def replay_association(rows: list[list[TxLinkMetrics]], durations: list[float], config: HandoverConfig,
                       *, observations: list[dict] | None = None) -> dict:
    """All A3 replays use the same path availability and dwell-time rules."""
    return a3_association(
        [[link.receivedPowerDbm for link in row] for row in rows], durations,
        hysteresis_db=config.hysteresisDb,
        ttt_s=config.timeToTriggerMs / 1000.0,
        ping_pong_window_s=config.pingPongWindowS,
        observations=observations,
        reachable=[[link.numPaths > 0 for link in row] for row in rows],
    )


def analyze_handover(rows: list[list[TxLinkMetrics]], durations: list[float],
                     config: HandoverConfig, *, observations: list[dict] | None = None) -> HandoverAnalysis | None:
    """Shared live/archived A3 policy. Rows must be in the run's AP order."""
    if not rows or len(rows[0]) < 2:
        return None
    aps = rows[0]
    result = replay_association(rows, durations, config, observations=observations)
    events = []
    for event in result["events"]:
        source, target = aps[event["fromIdx"]], aps[event["toIdx"]]
        events.append(HandoverEvent(
            stepIndex=event["stepIndex"], timeS=event["timeS"],
            firstQualifiedStep=event["firstQualifiedStep"], firstQualifiedS=event["firstQualifiedS"],
            elapsedMs=event["elapsedS"] * 1000,
            fromTxId=source.txId, fromTxName=source.txName,
            toTxId=target.txId, toTxName=target.txName, pingPong=event["pingPong"],
        ))
    return HandoverAnalysis(
        associationVersion=ASSOCIATION_VERSION,
        **config.model_dump(),
        servingTxIds=[aps[i].txId if i >= 0 else None for i in result["servingIdx"]],
        events=events, handoverCount=len(events),
        pingPongCount=sum(event.pingPong for event in events),
        instantaneousChangeCount=result["instantaneousChanges"],
    )
