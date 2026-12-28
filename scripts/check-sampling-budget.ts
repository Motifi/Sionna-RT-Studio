import assert from 'node:assert/strict';
import { test } from 'node:test';
import { intervalAdvice, splitTimeline } from '../src/lib/samplingBudget';
import { planRefinement } from '../src/lib/trajectoryRefinement';
import { trajectoryRun } from './trajectory-fixtures';
import { sampleTrajectory } from '../src/lib/trajectory';
import { urbanDeployment } from '../src/urbanDemo';

test('endpoint-inclusive bounds for exact, fractional and zero-duration inputs', () => {
  for (const [duration, requested, threshold, points, requestedCount, thresholdCount] of [
    [1000, 100, 250, 11, 11, 5], [5, 5, 0, 2, 2, null], [0, 200, 50, 7, 1, 1],
    [Number.MIN_VALUE, 1, 0, 2, 2, null], [1001, 250, 100, 5, 6, 12], [12, 5, 12, 3, 4, 2],
    [6, 10, 2, 4, 2, 4], [0.3, 0.1, 0, 4, 4, null], [0.1 + 0.2, 0.1, 0.05, 4, 4, 7],
    [0.7, 0.2, 0.3, 5, 5, 4], [1.000001, 1, 0, 3, 3, null],
  ] as const) {
    const result = intervalAdvice(duration, requested, threshold, points);
    assert.equal(result.requested.points, requestedCount);
    assert.equal(result.threshold?.points ?? null, thresholdCount);
    assert.equal(result.requested.spanMs, requested * (points - 1));
    assert.equal(result.bestMeanMs, duration / (points - 1));
  }
});

test('more time cannot require fewer points, and a larger budget improves mean spacing', () => {
  for (const requested of [0.1, 0.3, 1, 3]) {
    for (const threshold of [0, 0.2, 1.5]) {
      let previous = intervalAdvice(0, requested, threshold, 5);
      for (const duration of [0.1, 0.25, 0.5, 1, 2, 10, 10.000001, 100]) {
        const value = intervalAdvice(duration, requested, threshold, 5);
        const more = intervalAdvice(duration, requested, threshold, 10);
        assert.ok(value.requested.points >= previous.requested.points);
        assert.ok((value.threshold?.points ?? 0) >= (previous.threshold?.points ?? 0));
        assert.equal(more.requested.points, value.requested.points);
        assert.ok(more.requested.spanMs >= value.requested.spanMs && more.bestMeanMs < value.bestMeanMs);
        assert.ok(intervalAdvice(duration, requested * 2, threshold, 5).requested.points <= value.requested.points);
        previous = value;
      }
    }
  }
});

test('invalid sample budgets and nonfinite inputs are rejected', () => {
  for (const [d, s, t, n] of [[-1, 1, 0, 2], [100, 0, 0, 3], [100, 10, -1, 3], [100, 10, 0, 1],
    [100, 10, 0, 2.5], [100, NaN, 0, 3], [100, 10, Infinity, 3], [100, 10, 0, 2 ** 53]] as const) {
    assert.throws(() => intervalAdvice(d, s, t, n), RangeError);
  }
});

test('clipped windows retain exact internal anchors, including turns and decimal boundaries', () => {
  for (const [times, center, radius, step, expected] of [
    [[0, 1, 3, 6, 10], 2, 2.5, 1.25, [0.5, 1, 2, 3, 4.25, 5.5]],
    [[0, 0.5, 2, 2.25, 5], 2, 100, .75, [0, .5, 1.25, 2, 2.25, 2.9375, 3.625, 4.3125, 5]],
    [[0, 1, 2, 3], 0, .5, .25, [0, .25, .5]],
    [[0, 1, 2, 3], 3, .5, .25, [2.5, 2.75, 3]],
    [[0, .25, 1], 2, 10, 10, [0, .25, 1]],
    [[0, .1 + .2], 0, 10, .1, [0, .1, .2, .1 + .2]],
    [[0, 1, 2, 3], 2, 1 - 2 * Number.EPSILON, 2, [1, 2, 3]],
    [[.1, .2, .3], 2, .1, .05, [.2, .25, .3]],
  ] as const) {
    const { count, sourceTimes } = splitTimeline(times, center, radius, step, expected.length);
    assert.equal(count, expected.length);
    assert.equal(sourceTimes.length, count);
    expected.forEach((t, i) => assert.ok(Math.abs(t - sourceTimes[i]) < 1e-12));
    for (const time of times) if (time >= expected[0] && time <= expected.at(-1)!) assert.ok(sourceTimes.includes(time));
    const over = splitTimeline(times, center, radius, step, expected.length - 1);
    assert.equal(over.count, count);
    assert.deepEqual(over.sourceTimes, []);
  }
});

test('grid generation guards degenerate inputs and never allocates an oversized result', () => {
  const huge = splitTimeline([0, 1000], 0, 1000, 1e-6, 100);
  assert.equal(huge.count, 1_000_000_001);
  assert.deepEqual(huge.sourceTimes, []);
  for (const input of [[], [1], [0, NaN], [0, Infinity], [1, 1], [1, 0]]) {
    assert.throws(() => splitTimeline(input, 0, 1, 1, 100), RangeError);
  }
  for (const [i, r, s, n] of [[-1, 1, 1, 10], [2, 1, 1, 10], [.5, 1, 1, 1], [0, 0, 1, 1],
    [0, 1, 0, 1], [0, 1, NaN, 1], [0, Infinity, 1, 1], [0, 1, 1, -1], [0, 1, 1, .5]]) {
    assert.throws(() => splitTimeline([0, 1], i, r, s, n), RangeError);
  }
});

test('street to lobby sample 87 supports a wider or finer window without changing the full run', () => {
  const { route } = urbanDeployment({ latitude: 0, longitude: 0 });
  const { timeSeconds } = sampleTrajectory(route, 500, 5, false);
  const run = trajectoryRun(timeSeconds.map(() => [-70, -80]), timeSeconds);
  const before = structuredClone(run);
  // A flat 720 ms segment divides exactly into nine 80 ms gaps. Even a
  // shallow grade can require ten if all original vertices are retained.
  for (const [radius, step, required] of [[6, 160, 85], [3, 80, 77]]) {
    const plan = planRefinement(run, 86, radius, step)!;
    assert.equal(plan.count, required);
    assert.equal(plan.links, required * 2);
    assert.ok(plan.maxIntervalMs <= step + 1e-9);
    assert.equal(plan.start, timeSeconds[86] - radius);
    assert.equal(plan.end, timeSeconds[86] + radius);
    assert.ok(plan.request?.sourceTimes.includes(timeSeconds[86]));
    assert.equal(plan.request?.sourceTimes.includes(timeSeconds[79]), radius === 6);
    assert.equal(plan.request?.parentRunId, run.runId);
    assert.equal(plan.request?.targetIntervalMs, step);
  }
  const graded = { ...run, timeSeconds: timeSeconds.map(t => t * Math.hypot(1, .01)) };
  assert.equal(planRefinement(graded, 86, 3, 80)?.count, 85);
  const excessive = planRefinement(run, 86, 6, 80)!;
  assert.equal(excessive.request, null);
  assert.ok(excessive.count > 100 && excessive.fitRadius! < 6);
  assert.ok(planRefinement(run, 86, excessive.fitRadius!, 80)?.request);
  assert.deepEqual(run, before);
});

test('refinement plan enforces link, output and history limits before submission', () => {
  const run = trajectoryRun([[-70], [-68], [-62]]);
  assert.equal(planRefinement(run, 1, 1, 1000)?.request, null);
  assert.equal(planRefinement({ ...run, projectId: undefined }, 1, 1, 50), null);
  assert.equal(planRefinement({ ...run, mode: 'static' }, 1, 1, 50), null);
  assert.equal(planRefinement(run, 1, 0, 50), null);
  assert.equal(planRefinement(run, 1, 1, 0), null);
  const many = trajectoryRun(Array.from({ length: 3 }, () => Array(64).fill(-57)));
  const plan = planRefinement(many, 1, 1, 25)!;
  assert.equal(plan.limit, 64);
  assert.equal(plan.request, null);
  const large = { ...run, numSubcarriers: 4096, shape: [3, 1, 16, 1, 16, 4096] };
  const full = { ...large, output: 'cir_cfr' as const };
  assert.equal(planRefinement(full, 1, 1, 50)?.limit, 32);
  // 32 CFR samples fill the entire limit before a single valid path is added.
  const atLimit = planRefinement(full, 0, 1.55, 50)!;
  assert.equal(atLimit.count, 32);
  assert.equal(atLimit.estimatedLimit, 31);
  assert.ok(atLimit.estimatedBytes > atLimit.byteLimit);
  assert.ok(atLimit.fitRadius && atLimit.fitRadius < 1.55);
  assert.equal(planRefinement(full, 0, atLimit.fitRadius!, 50)?.count, 31);
  assert.ok(planRefinement(large, 1, 1, 50)?.request);
});
