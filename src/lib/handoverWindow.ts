import type { HandoverAnalysis, HandoverConfig, HandoverWindow, ServingReading, WindowSwitch } from '../api';
import { indexChanges } from './indexChanges';
import { servingLink, type TrajectoryTrace } from './trajectoryDiagnostics';

export const CURRENT_A3_VERSION = 3;

const sameClock = (a: number, b: number) => Number.isFinite(a) && Math.abs(a - b) <= 1e-9;

/** Reject mismatched or pre-v3 trial replies before presenting them or enabling CSV.
 * Stored results keep their original version and are displayed separately. */
export function matchesTrial(trace: TrajectoryTrace, policy: HandoverConfig, result: HandoverAnalysis) {
  const { samples, txIds } = trace;
  const ttt = policy.timeToTriggerMs;
  return result?.associationVersion === CURRENT_A3_VERSION && result.timeToTriggerMs === ttt
    && result.hysteresisDb === policy.hysteresisDb && result.pingPongWindowS === (policy.pingPongWindowS ?? 1)
    && Array.isArray(result.servingTxIds) && result.servingTxIds.length === samples.length
    && result.servingTxIds.every(id => id === null || txIds.includes(id))
    && Array.isArray(result.events) && result.events.length === result.handoverCount
    && result.servingTxIds.every((id, i, ids) => !id || !ids[i - 1] || id === ids[i - 1]
      || result.events.some(event => event?.stepIndex === i))
    && result.events.every((event, k) => {
      if (!event) return false;
      const { firstQualifiedStep: start, firstQualifiedS: first, elapsedMs: elapsed, stepIndex: end } = event;
      if (start == null || first == null || elapsed == null || !Number.isFinite(elapsed)
          || !Number.isInteger(start) || !Number.isInteger(end) || start > end || end >= samples.length
          || start <= (result.events[k - 1]?.stepIndex ?? 0)
          || event.fromTxId === event.toTxId || !txIds.includes(event.fromTxId) || !txIds.includes(event.toTxId)
          || result.servingTxIds[end - 1] !== event.fromTxId || result.servingTxIds[end] !== event.toTxId
          || !sameClock(first, samples[start].timeS) || !sameClock(event.timeS, samples[end].timeS)
          || Math.abs((event.timeS - first) * 1000 - elapsed) > 1e-5) return false;
      return ttt === 0 ? start === end && elapsed === 0
        : start < end && elapsed > 0 && elapsed + 1e-9 >= ttt && (samples[end - 1].timeS - first) * 1000 < ttt;
    });
}

/** A response is usable only for this refinement and the displayed version of its A3 replay. */
export function verifyWindow(data: HandoverWindow, trace: TrajectoryTrace, analysis: HandoverAnalysis) {
  const meta = trace.refinement;
  const { policy, full, local, shared, prefixCount, sparseHistory, sparseReset, denseHistory } = data;
  const validId = (id: string | null) => id === null || trace.txIds.includes(id);
  if (!meta || data.parentRunId !== meta.parentRunId || data.localRunId !== trace.runId
      || data.startTimeS !== meta.startTimeS || data.endTimeS !== meta.endTimeS
      || data.associationVersion !== CURRENT_A3_VERSION || !matchesTrial(trace, policy, analysis)) {
    throw new Error('Mismatched A3 comparison');
  }
  const times = trace.samples.map(s => meta.startTimeS + s.timeS);
  const sparse = new Set([0, times.length - 1, ...shared.map(pair => pair.localIndex)]);
  if (!shared.length || shared.length !== full.count || !Number.isInteger(prefixCount) || prefixCount < 0
      || full.serving.length < prefixCount + full.count || full.serving.length > 100
      || !shared.some(p => p.parentIndex === meta.centerSampleIndex && p.localIndex === meta.localCenterIndex)
      || shared.some(({ parentIndex, localIndex, timeS }, i) => parentIndex !== prefixCount + i
        || !Number.isInteger(localIndex) || localIndex <= (shared[i - 1]?.localIndex ?? -1)
        || !sameClock(timeS, times[localIndex]))
      || local.count !== times.length || local.serving.length !== times.length || denseHistory.count !== times.length
      || sparseHistory.count !== sparse.size || sparseReset.count !== sparse.size
      || full.serving.some(r => !validId(r.txId) || (r.dbm !== null && (!r.txId || !Number.isFinite(r.dbm))))
      || local.serving.some((r, i) => r.txId !== analysis.servingTxIds[i]
        || r.dbm !== (servingLink(trace.samples[i], analysis)?.receivedPowerDbm ?? null))) {
    throw new Error('Mismatched comparison samples');
  }
  for (const run of [full, local, sparseHistory, denseHistory, sparseReset]) {
    const isSparse = run === sparseReset || run === sparseHistory;
    if (!validId(run.firstTxId) || !Array.isArray(run.events) || run.events.some((e, i) => {
      const clock = run === full ? shared[e.stepIndex - prefixCount]?.timeS : times[e.stepIndex];
      return !trace.txIds.includes(e.from) || !trace.txIds.includes(e.to) || e.from === e.to
        || !Number.isInteger(e.stepIndex) || e.stepIndex <= (run.events[i - 1]?.stepIndex ?? -1)
        || !sameClock(e.timeS, clock) || (isSparse && !sparse.has(e.stepIndex))
        || ![e.creditedFromS, e.firstQualifiedS, e.previousMs, e.elapsedMs].every(Number.isFinite)
        || !sameClock(e.creditedFromS, e.firstQualifiedS) || e.firstQualifiedS < 0 || e.firstQualifiedS > e.timeS
        || e.previousMs < 0 || e.previousMs > e.elapsedMs
        || Math.abs((e.timeS - e.firstQualifiedS) * 1000 - e.elapsedMs) > 1e-5
        || (policy.timeToTriggerMs === 0 ? e.elapsedMs !== 0
          : e.previousMs >= policy.timeToTriggerMs || e.elapsedMs + 1e-9 < policy.timeToTriggerMs);
    })) throw new Error('Mismatched comparison events');
  }
  if (local.events.length !== analysis.events.length || local.events.some((e, i) => {
    const a = analysis.events[i];
    return e.stepIndex !== a.stepIndex || e.from !== a.fromTxId || e.to !== a.toTxId
      || a.firstQualifiedS == null || a.firstQualifiedStep == null || a.elapsedMs == null
      || !sameClock(e.firstQualifiedS, meta.startTimeS + a.firstQualifiedS)
      || !sameClock(e.firstQualifiedS, times[a.firstQualifiedStep])
      || !sameClock(e.timeS, meta.startTimeS + a.timeS) || !sameClock(e.elapsedMs / 1000, a.elapsedMs / 1000);
  })) throw new Error('Mismatched local trial');
}

export function servingPass(reading: ServingReading, threshold: number) {
  return reading.txId !== null && reading.dbm !== null && Number.isFinite(reading.dbm) && reading.dbm >= threshold;
}

export function pairedQuality(data: HandoverWindow, threshold: number) {
  const { full, local, shared } = data;
  if (!shared.length || !Number.isFinite(threshold)) throw new Error('No valid paired sample set');
  const passes = (reading: ServingReading) => servingPass(reading, threshold);
  let parentPassed = 0, localPassed = 0, sameAp = 0, bothUnassociated = 0;
  for (const { parentIndex, localIndex } of shared) {
    const a = full.serving[parentIndex], b = local.serving[localIndex];
    if (!a || !b) throw new Error('Missing paired observation');
    if (passes(a)) parentPassed++;
    if (passes(b)) localPassed++;
    if (a.txId === b.txId) {
      if (a.txId === null) bothUnassociated++;
      else sameAp++;
    }
  }
  return { total: shared.length, sameAp, bothUnassociated, parentPassed, localPassed,
    parentOverall: full.serving.filter(passes).length, localOverall: local.serving.filter(passes).length };
}

type ChangeCell = { count: number; single: WindowSwitch | null };

function delta(later: ChangeCell, base: ChangeCell) {
  return later.single && base.single ? (later.single.timeS - base.single.timeS) * 1000 : null;
}

// This tolerance is smaller than the displayed microsecond. Do not classify
// differences using rounded timestamps or force effects to sum after rounding.
export const negligibleMs = (value: number) => Math.abs(value) < 1e-6;

function classify(grid: number | null, initial: number | null, interaction: number | null, residual: number | null) {
  if (grid === null || initial === null || interaction === null || residual === null) return 'unpaired';
  if (!negligibleMs(interaction)) return 'mixed';
  if (!negligibleMs(residual)) return 'residual';
  if (negligibleMs(initial)) return negligibleMs(grid) ? 'equal' : 'grid';
  return negligibleMs(grid) ? 'initial' : 'both';
}

export function windowChanges(data: HandoverWindow) {
  // The observed local replay is also the dense, reset corner of the 2 × 2 design.
  const groups = [data.full, data.local, data.sparseHistory, data.denseHistory, data.sparseReset];
  return indexChanges(groups.map(group => group.events)).map(({ from, to, cells }) => {
    const [full, local, sparseHistory, denseHistory, sparseReset] = cells;
    const gridHistory = delta(denseHistory, sparseHistory);
    const gridReset = delta(local, sparseReset);
    const initSparse = delta(sparseReset, sparseHistory);
    const initDense = delta(local, denseHistory);
    const interaction = gridReset !== null && gridHistory !== null ? gridReset - gridHistory : null;
    // The coarse control uses the local RSS and includes both window ends.
    // Either can make it differ from the original parent even without a grid effect.
    const residual = delta(sparseHistory, full);
    const a = full.single, b = local.single;
    const timing = data.policy.timeToTriggerMs > 0 && a && b;
    return {
      from, to, full, local, sparseHistory, denseHistory, sparseReset,
      observed: delta(local, full), gridHistory, gridReset, initSparse, initDense, interaction, residual,
      creditedShift: timing ? (b.creditedFromS - a.creditedFromS) * 1000 : null,
      overrunShift: timing ? b.elapsedMs - a.elapsedMs : null,
      kind: classify(gridHistory, initDense, interaction, residual),
    };
  });
}

export type WindowChange = ReturnType<typeof windowChanges>[number];
