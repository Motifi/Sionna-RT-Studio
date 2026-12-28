import { Vector3, type Camera } from 'three';
import { linkStatus, type TrajectoryTrace } from './trajectoryDiagnostics';

export type FollowMode = 'fixed' | 'best' | 'a3';

export function followTxId(trace: TrajectoryTrace, mode: FollowMode, index: number, currentId: string) {
  // An unassociated sample still needs a valid AP ID for inspecting the empty
  // link. Keep the previous one until a new signal becomes available.
  if (mode === 'best') return trace.samples[index].best?.txId ?? currentId;
  if (mode === 'a3') return trace.handover?.servingTxIds[index] ?? currentId;
  return currentId;
}

export function markerSamples(trace: TrajectoryTrace, threshold: number) {
  const switches = new Set(trace.handover?.events.map(e => e.stepIndex));
  return trace.samples.map(({ index, position: [east, north, up], best }) => ({
    index, point: new Vector3(east, up, -north), status: linkStatus(best, threshold), handover: switches.has(index),
  }));
}

export type TrajectoryMarker = ReturnType<typeof markerSamples>[number];

// Markers have a fixed visual size. Use the same projection and CSS pixel
// radius at every zoom level, including when the renderer uses a low DPR.
export function pickTrajectorySample(
  markers: TrajectoryMarker[], camera: Camera, width: number, height: number,
  x: number, y: number, current: number,
) {
  const ndc = new Vector3();
  let found: number | null = null;
  let distance = Infinity;
  for (const { point, index, handover } of markers) {
    ndc.copy(point).project(camera);
    if (Math.abs(ndc.x) > 1 || Math.abs(ndc.y) > 1 || Math.abs(ndc.z) > 1) continue;
    const d = Math.hypot((ndc.x + 1) * 0.5 * width - x, (1 - ndc.y) * 0.5 * height - y);
    if (d > (handover ? 10 : 7)) continue;
    if (d < distance || (d === distance && found !== null && Math.abs(index - current) < Math.abs(found - current))) {
      found = index;
      distance = d;
    }
  }
  return found;
}
