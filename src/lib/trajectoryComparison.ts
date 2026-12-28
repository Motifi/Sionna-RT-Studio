import { DEFAULT_SOLVER_OPTIONS, type GeoAnchor, type SolverOptions } from '../types';
import { csvRow } from './csv';
import { assessTrajectory, type TrajectoryTrace } from './trajectoryDiagnostics';

export interface TrajectoryMismatch {
  reason: 'same_run' | 'project' | 'ue' | 'context' | 'anchor' | 'frequency' | 'scene' | 'array'
    | 'solver' | 'length' | 'time' | 'position';
  index?: number;
}

function sameOrigin(a: GeoAnchor | null, b: GeoAnchor | null) {
  if (!a || !b) return a === null && b === null;
  return a.latitude === b.latitude && a.longitude === b.longitude
    && (a.elevation ?? null) === (b.elevation ?? null) && (a.verticalDatum ?? null) === (b.verticalDatum ?? null);
}

function mismatch(a: TrajectoryTrace, b: TrajectoryTrace): TrajectoryMismatch | null {
  if (a.projectId !== b.projectId) return { reason: 'project' };
  if (a.runId === b.runId) return { reason: 'same_run' };
  if (a.rxId !== b.rxId) return { reason: 'ue' };
  const ca = a.trajectoryContext, cb = b.trajectoryContext;
  if (!ca || !cb || !a.sceneId || !b.sceneId) return { reason: 'context' };
  if (!sameOrigin(ca.anchor, cb.anchor)) return { reason: 'anchor' };
  if (a.carrierFrequencyGhz !== b.carrierFrequencyGhz) return { reason: 'frequency' };
  if (a.sceneId !== b.sceneId) return { reason: 'scene' };
  if (ca.rxArray[0] !== cb.rxArray[0] || ca.rxArray[1] !== cb.rxArray[1]) return { reason: 'array' };
  const keys = Object.keys(DEFAULT_SOLVER_OPTIONS) as (keyof SolverOptions)[];
  if (ca.maxDepth !== cb.maxDepth || keys.some(k => ca.options[k] !== cb.options[k])) return { reason: 'solver' };
  if (a.samples.length !== b.samples.length) return { reason: 'length' };
  // No resampling, nearest-neighbour matching, or subtraction across floors.
  for (const { index, timeS, position } of a.samples) {
    const other = b.samples[index];
    if (Math.abs(timeS - other.timeS) > 1e-6 + 1e-12) return { reason: 'time', index };
    const distance = Math.hypot(...position.map((value, axis) => value - other.position[axis]));
    if (distance > 0.001 + 1e-12) return { reason: 'position', index };
  }
  return null;
}

function alignedComparison(a: TrajectoryTrace, b: TrajectoryTrace, threshold: number) {
  const before = assessTrajectory(a, threshold);
  const after = assessTrajectory(b, threshold);
  const rows = a.samples.map(({ index, best }) => {
    const current = b.samples[index].best;
    const state = best ? current ? 'both' : 'lost' : current ? 'added' : 'neither';
    const deltaDb = best && current ? current.receivedPowerDbm - best.receivedPowerDbm : null;
    return { index, state, deltaDb };
  });
  let worstDrop: typeof rows[number] | null = null;
  let common = 0, sum = 0;
  for (const row of rows) {
    if (row.deltaDb === null) continue;
    common++;
    sum += row.deltaDb;
    if (row.deltaDb < (worstDrop?.deltaDb ?? 0)) worstDrop = row;
  }
  return {
    a, b, threshold, before, after, rows, worstDrop, common, meanDeltaDb: common ? sum / common : null,
    passDeltaPoints: 100 * (after.passed - before.passed) / rows.length,
    added: rows.filter(row => row.state === 'added').length,
    lost: rows.filter(row => row.state === 'lost').length,
  };
}

export type TrajectoryComparison = ReturnType<typeof alignedComparison>;

export function compareTrajectories(a: TrajectoryTrace, b: TrajectoryTrace, threshold: number) {
  return mismatch(a, b) ?? alignedComparison(a, b, threshold);
}

export function trajectoryComparisonCsv({ a, b, rows, threshold }: TrajectoryComparison) {
  const lines = [csvRow([
    'run_id_a', 'run_id_b', 'rx_id', 'sample_index', 'time_s', 'distance_m', 'east_m', 'north_m', 'up_m',
    'best_tx_id_a', 'best_dbm_a', 'best_tx_id_b', 'best_dbm_b', 'delta_db', 'path_state',
    'threshold_dbm', 'passed_a', 'passed_b',
  ])];
  for (const { index, deltaDb, state } of rows) {
    const previous = a.samples[index].best;
    const { best, timeS, distanceM, position } = b.samples[index];
    lines.push(csvRow([
      a.runId, b.runId, b.rxId, index, timeS, distanceM, ...position,
      previous?.txId, previous?.receivedPowerDbm, best?.txId, best?.receivedPowerDbm, deltaDb, state,
      threshold, previous && previous.receivedPowerDbm >= threshold ? 1 : 0, best && best.receivedPowerDbm >= threshold ? 1 : 0,
    ]));
  }
  return lines.join('\r\n') + '\r\n';
}
