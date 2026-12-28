import type { ENUVector, Receiver, TrajectoryPoint } from '../types';
import { intervalAdvice } from './samplingBudget';

export const MAX_TRAJECTORY_SAMPLES = 100;
export const MAX_LINK_SNAPSHOTS = 4096;

type RouteProblem = { kind: 'too_many_controls' } | { kind: 'terrain'; point: ENUVector } | { kind: 'timing' };
interface SampledRoute {
  waypoints: ENUVector[];
  timeSeconds: number[];
  problem?: RouteProblem;
}

const empty = (problem?: RouteProblem): SampledRoute => ({ waypoints: [], timeSeconds: [], problem });
const distance = (a: ENUVector, b: ENUVector) => Math.hypot(b.x - a.x, b.y - a.y, b.z - a.z);

// Reserve one interval for each leg. Splitting the longest remaining interval
// minimizes the maximum spacing while keeping the entire route within budget.
function allocateIntervals(lengths: number[], spacing: number) {
  const counts = lengths.map(() => 1);
  for (let n = counts.length; n < MAX_TRAJECTORY_SAMPLES - 1; n++) {
    let longest = -1;
    let width = spacing * (1 + 1e-12);
    for (let i = 0; i < counts.length; i++) {
      const candidate = lengths[i] / counts[i];
      if (candidate > width) {
        longest = i;
        width = candidate;
      }
    }
    if (longest < 0) break;
    counts[longest]++;
  }
  return counts;
}

export function sampleTrajectory(
  points: TrajectoryPoint[], intervalMs: number, speedKmh: number, absolute: boolean,
  resolvePosition?: (point: ENUVector) => ENUVector | undefined,
): SampledRoute {
  const speed = speedKmh / 3.6;
  const spacing = speed * intervalMs / 1000;
  if (!Number.isFinite(spacing) || spacing <= 0 || speed <= 0) return empty({ kind: 'timing' });
  const resolve = resolvePosition ?? ((p: ENUVector) => absolute ? p : { ...p, z: 0 });
  const controls: { input: ENUVector; resolved: ENUVector }[] = [];
  for (const { enu } of points) {
    const resolved = resolve(enu);
    if (!resolved) return empty({ kind: 'terrain', point: enu });
    const last = controls.at(-1);
    // Only adjacent coincident controls are redundant. A later return to the
    // same location has a different arrival time and direction of travel.
    if (last && distance(last.resolved, resolved) < 1e-6) controls.pop();
    controls.push({ input: enu, resolved });
    if (controls.length > MAX_TRAJECTORY_SAMPLES) return empty({ kind: 'too_many_controls' });
  }
  if (controls.length < 2) return empty();

  const lengths = controls.slice(1).map((p, i) => distance(controls[i].resolved, p.resolved));
  const emit = (counts: number[]): SampledRoute => {
    const waypoints = [controls[0].input];
    const timeSeconds = [0];
    let previous = controls[0].resolved;
    for (const [i, count] of counts.entries()) {
      const a = controls[i].input, b = controls[i + 1].input;
      const start = timeSeconds.at(-1)!;
      for (let j = 1; j <= count; j++) {
        const f = j / count;
        const point = j === count ? b : {
          x: a.x + (b.x - a.x) * f, y: a.y + (b.y - a.y) * f, z: a.z + (b.z - a.z) * f,
        };
        const current = j === count ? controls[i + 1].resolved : resolve(point);
        if (!current) return empty({ kind: 'terrain', point });
        const arrival = timeSeconds.at(-1)! + distance(previous, current) / speed;
        if (!Number.isFinite(arrival) || arrival <= timeSeconds.at(-1)!) return empty({ kind: 'timing' });
        // Keep input coordinates for the solver. Preview timing uses the same
        // distances between resolved 3D samples as the speed-derived backend.
        waypoints.push(point);
        timeSeconds.push(arrival);
        previous = current;
      }
      lengths[i] = (timeSeconds.at(-1)! - start) * speed;
    }
    return { waypoints, timeSeconds };
  };

  const counts = allocateIntervals(lengths, spacing);
  const route = emit(counts);
  if (!resolvePosition || route.problem) return route;
  // Intermediate terrain elevations can lengthen a leg beyond its chord.
  // Reallocate once using the measured 3D lengths, keeping every control.
  const adjusted = allocateIntervals(lengths, spacing);
  return adjusted.some((n, i) => n !== counts[i]) ? emit(adjusted) : route;
}

export function deviceAtRunPosition<T extends Pick<Receiver, 'height' | 'heightReference' | 'enu'>>(
  device: T, position: number[] | undefined,
): T {
  if (!position) return device;
  const [x, y, z] = position;
  return { ...device, heightReference: 'enu', height: z, enu: { x, y, z } };
}

export function trajectorySampling(
  timeSeconds: readonly number[], requestedMs: number,
  { speedKmh, tttMs = 0, txCount = 1 }: { speedKmh?: number; tttMs?: number; txCount?: number } = {},
) {
  if (timeSeconds.length < 2) return null;
  const intervals = timeSeconds.slice(1).map((time, i) => 1000 * (time - timeSeconds[i]));
  if (intervals.some(ms => !Number.isFinite(ms) || ms <= 0)) return null;
  const durationSeconds = timeSeconds[timeSeconds.length - 1] - timeSeconds[0];
  const intervalMs = 1000 * durationSeconds / intervals.length;
  const maxIntervalMs = Math.max(...intervals);
  const linkSnapshots = timeSeconds.length * txCount;
  const overTarget = maxIntervalMs > requestedMs + 1e-9;
  const maxSamplesByLinks = Math.min(MAX_TRAJECTORY_SAMPLES, Math.floor(MAX_LINK_SNAPSHOTS / txCount));
  let advice = null;
  try {
    advice = intervalAdvice(durationSeconds * 1000, requestedMs, txCount > 1 ? tttMs : 0, maxSamplesByLinks);
  } catch (error) {
    // Invalid or extreme inputs must not hide the actual measured intervals.
    if (!(error instanceof RangeError)) throw error;
  }
  return {
    sampleCount: timeSeconds.length, durationSeconds, intervalMs, maxIntervalMs, overTarget, requestedMs, advice,
    distanceM: speedKmh === undefined ? null : durationSeconds * speedKmh / 3.6,
    capped: timeSeconds.length === MAX_TRAJECTORY_SAMPLES && overTarget,
    tttMs, overTtt: txCount > 1 && tttMs > 0 ? intervals.filter(ms => ms > tttMs + 1e-9).length : 0,
    linkSnapshots, exceedsLinkLimit: linkSnapshots > MAX_LINK_SNAPSHOTS,
    maxSamplesByLinks,
  };
}
