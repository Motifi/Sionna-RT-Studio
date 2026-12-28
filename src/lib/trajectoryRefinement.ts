import type { CsiRefinementRequest, CsiRun } from '../api';
import { estimateCsiSize, CIR_SIZE_LIMIT, FULL_CSI_SIZE_LIMIT } from './csiSize';
import { splitTimeline } from './samplingBudget';
import { MAX_LINK_SNAPSHOTS, MAX_TRAJECTORY_SAMPLES } from './trajectory';

/** The server reconstructs ENU positions from these times and the parent archive. */
export function planRefinement(run: CsiRun, center: number, radius: number, targetIntervalMs: number) {
  const { projectId, runId, timeSeconds: times, shape, txIds, numSubcarriers } = run;
  if (!projectId || run.mode !== 'trajectory' || run.refinement || !run.trajectoryContext
      || shape.length !== 6 || shape.some(n => !Number.isSafeInteger(n) || n <= 0)
      || shape[0] !== times.length || shape[1] !== 1 || shape[3] !== txIds.length || shape[5] !== numSubcarriers
      || !(radius > 0) || !(targetIntervalMs > 0)) return null;

  const perPoint = estimateCsiSize([1, 1, shape[2], txIds.length, shape[4], numSubcarriers]);
  const byteLimit = run.output === 'cir_cfr' ? FULL_CSI_SIZE_LIMIT : CIR_SIZE_LIMIT;
  const cfr = run.output === 'cir_cfr' ? perPoint.cfrBytes : 0;
  // CFR is fixed by the grid. The CIR path axis can change in a fresh trace,
  // so use its previous width only to recommend a window, never as a hard cap.
  const cir = perPoint.cirBytesPerPath * run.pathCount;
  const limit = Math.min(MAX_TRAJECTORY_SAMPLES, Math.floor(MAX_LINK_SNAPSHOTS / txIds.length),
    cfr ? Math.floor(byteLimit / cfr) : Infinity);
  const estimatedLimit = Math.min(limit, Math.floor(byteLimit / (cfr + cir)));
  const grid = (r: number) => splitTimeline(times, center, r, targetIntervalMs / 1000, limit);
  try {
    const { start, end, count, sourceTimes, maxGap } = grid(radius);
    const retained = times.filter(t => t >= start && t <= end).length;
    const request: CsiRefinementRequest | null = count > retained && count <= limit
      ? { projectId, parentRunId: runId, centerSampleIndex: center, targetIntervalMs, sourceTimes } : null;
    // Increasing a window can only add intervals. Find a usable radius in whole ms.
    let fitRadius: number | null = null;
    if (count > estimatedLimit) {
      let low = 0, high = Math.ceil(Math.min(radius, times.at(-1)!, estimatedLimit * targetIntervalMs / 1000) * 1000);
      if (!Number.isSafeInteger(high)) return null;
      while (low < high) {
        const mid = Math.ceil((low + high) / 2);
        if (grid(mid / 1000).count <= estimatedLimit) low = mid;
        else high = mid - 1;
      }
      if (low) fitRadius = low / 1000;
    }
    return { request, start, end, count, retained, fitRadius, limit, maxIntervalMs: maxGap * 1000,
      links: count * txIds.length, cfrBytes: cfr * count, estimatedCirBytes: cir * count,
      estimatedBytes: (cfr + cir) * count, estimatedLimit, byteLimit };
  } catch (error) {
    if (error instanceof RangeError) return null;
    throw error;
  }
}
