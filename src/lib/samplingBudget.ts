/** Theoretical bounds for uniform spacing, including the start and end points. */
export function intervalAdvice(durationMs: number, requestedMs: number, thresholdMs: number, maxPoints: number) {
  if (!Number.isFinite(durationMs) || durationMs < 0 || !Number.isFinite(requestedMs) || requestedMs <= 0
      || !Number.isFinite(thresholdMs) || thresholdMs < 0 || !Number.isSafeInteger(maxPoints) || maxPoints < 2) {
    throw new RangeError('Invalid sampling budget');
  }

  const summarize = (intervalMs: number) => {
    const intervals = durationMs / intervalMs;
    // Near exact multiples, absorb the rounding noise from distance and time arithmetic.
    const nearest = Math.round(intervals);
    const tolerance = Math.min(1e-8, 32 * Number.EPSILON * intervals);
    const steps = Math.abs(intervals - nearest) <= tolerance ? nearest : Math.ceil(intervals);
    const points = durationMs === 0 ? 1 : 1 + Math.max(1, steps);
    const spanMs = (maxPoints - 1) * intervalMs;
    if (!Number.isSafeInteger(points) || !Number.isFinite(spanMs)) throw new RangeError('Budget out of range');
    return { points, spanMs };
  };
  return {
    requested: summarize(requestedMs),
    threshold: thresholdMs === 0 ? null : summarize(thresholdMs),
    bestMeanMs: durationMs / (maxPoints - 1),
  };
}

/** Split a clipped timeline in seconds. Preserve recorded knots bit for bit. */
export function splitTimeline(times: readonly number[], center: number, radius: number, step: number, limit: number) {
  if (times.length < 2 || times.some((t, i) => !Number.isFinite(t) || (i > 0 && t <= times[i - 1]))
      || !Number.isInteger(center) || center < 0 || center >= times.length
      || !Number.isFinite(radius) || radius <= 0 || !Number.isFinite(step) || step <= 0
      || !Number.isSafeInteger(limit) || limit < 0) throw new RangeError('Invalid time window');

  // Snap only floating-point noise at clipped edges, never real intermediate vertices.
  const snap = (edge: number) => {
    const closest = times.reduce((a, b) => Math.abs(b - edge) < Math.abs(a - edge) ? b : a);
    return Math.abs(closest - edge) <= 16 * Number.EPSILON * Math.max(1, Math.abs(edge)) ? closest : edge;
  };
  const start = snap(Math.max(times[0], times[center] - radius));
  const end = snap(Math.min(times.at(-1)!, times[center] + radius));
  if (end <= start) throw new RangeError('The time window is below numerical resolution');
  const knots = [start, ...times.filter(t => t > start && t < end), end];
  const parts = knots.slice(1).map((t, i) => Math.max(1, Math.ceil((t - knots[i]) / step - 1e-9)));
  const count = parts.reduce((sum, n) => sum + n, 1);
  const maxGap = Math.max(...parts.map((n, i) => (knots[i + 1] - knots[i]) / n));
  // Count first. Even a very fine request can only allocate the permitted grid.
  const sourceTimes: number[] = [];
  if (count <= limit) {
    sourceTimes.push(start);
    for (const [i, n] of parts.entries()) {
      for (let j = 1; j < n; j++) sourceTimes.push(knots[i] + (knots[i + 1] - knots[i]) * (j / n));
      sourceTimes.push(knots[i + 1]);
    }
  }
  return { start, end, count, maxGap, sourceTimes };
}
