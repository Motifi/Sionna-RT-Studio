import assert from 'node:assert/strict';
import { test } from 'node:test';
import { sampleTrajectory, trajectorySampling } from '../src/lib/trajectory';
import { urbanDeployment } from '../src/urbanDemo';

const points = (...locations: number[][]) => locations.map(([x, y = 0, z = 0]) => ({ lat: 0, lon: 0, enu: { x, y, z } }));

for (const [name, last] of [['corner', [1, 1]], ['return', [0, 0]], ['lift', [1, 0, 1]]] as const) {
  test('keeps every control point at a ' + name + ' even below one requested interval', () => {
    const controls = points([0], [1], [...last]);
    const route = sampleTrajectory(controls, 500, 18, true);
    assert.deepEqual(route.waypoints, controls.map(p => p.enu));
    assert.deepEqual(route.timeSeconds, [0, 0.2, 0.4]);
  });
}

test('nonuniform edge lengths choose the smallest number of intervals that meet the request', () => {
  const controls = points([0], [0.7], [0.7, 1.2]);
  const route = sampleTrajectory(controls, 500, 3.6, true);
  assert.equal(route.waypoints.length, 6);
  assert.deepEqual(route.waypoints[2], controls[1].enu);
  const summary = trajectorySampling(route.timeSeconds, 500, { speedKmh: 3.6, tttMs: 370, txCount: 2 })!;
  assert.ok(Math.abs(summary.distanceM! - 1.9) < 1e-9);
  assert.ok(Math.abs(summary.intervalMs - 380) < 1e-9);
  assert.ok(Math.abs(summary.maxIntervalMs - 400) < 1e-9);
  assert.equal(summary.overTtt, 3);
  assert.equal(summary.capped, false);
  assert.equal(summary.linkSnapshots, 12);
});

test('consecutive duplicates do not create zero-time samples or erase return trips', () => {
  const controls = points([0], [0], [1], [1], [0], [0]);
  const route = sampleTrajectory(controls, 500, 18, true);
  assert.deepEqual(route.timeSeconds, [0, 0.2, 0.4]);
  assert.deepEqual(route.waypoints, [controls[0].enu, controls[2].enu, controls[4].enu]);
  assert.equal(sampleTrajectory(points([0], [0]), 10, 1, true).waypoints.length, 0);
});

test('slow short routes support millimetre spacing and only coarsen at the sample budget', () => {
  const route = sampleTrajectory(points([0], [0.05]), 25, 0.36, true);
  assert.equal(route.timeSeconds.length, 21);
  assert.ok(Math.abs(route.timeSeconds.at(-1)! - 0.5) < 1e-9);
  const capped = sampleTrajectory(points([0], [1]), 25, 0.36, true);
  const summary = trajectorySampling(capped.timeSeconds, 25)!;
  assert.equal(summary.sampleCount, 100);
  assert.equal(summary.capped, true);
  assert.ok(Math.abs(summary.maxIntervalMs - 10000 / 99) < 1e-9);
});

test('above the point budget retain all turns, balance edge spacing and protect link limits', () => {
  const { route } = urbanDeployment({ latitude: 0, longitude: 0 });
  const sampled = sampleTrajectory(route, 500, 5, false);
  assert.equal(sampled.waypoints.length, 100);
  for (const { enu } of route) assert.ok(sampled.waypoints.some(p => p.x === enu.x && p.y === enu.y));
  const summary = trajectorySampling(sampled.timeSeconds, 500, { speedKmh: 5, tttMs: 160, txCount: 64 })!;
  assert.equal(summary.overTtt, 99);
  assert.ok(Math.abs(summary.distanceM! - 104.5) < 1e-8);
  assert.ok(summary.maxIntervalMs < 830);
  assert.equal(summary.linkSnapshots, 6400);
  assert.equal(summary.maxSamplesByLinks, 64);
  assert.equal(summary.exceedsLinkLimit, true);
  assert.equal(summary.advice?.requested.spanMs, 31500);
  assert.equal(summary.advice?.threshold?.spanMs, 10080);
  const demo = trajectorySampling(sampled.timeSeconds, 500, { speedKmh: 5, tttMs: 160, txCount: 2 })!;
  assert.deepEqual(demo.advice?.requested, { points: 152, spanMs: 49500 });
  assert.deepEqual(demo.advice?.threshold, { points: 472, spanMs: 15840 });
  assert.ok(Math.abs(demo.advice!.bestMeanMs - demo.intervalMs) < 1e-9);
  assert.equal(trajectorySampling(sampled.timeSeconds, 500, { tttMs: 160, txCount: 1 })!.advice?.threshold, null);
  const valid = trajectorySampling(sampled.timeSeconds.slice(0, 64), 500, { txCount: 64, tttMs: 0 })!;
  assert.equal(valid.exceedsLinkLimit, false);
  assert.equal(valid.overTtt, 0);
});

test('an isolated long interval is reported even when the mean is on target', () => {
  const summary = trajectorySampling([0, 0.02, 0.18, 0.37, 0.4], 120, { tttMs: 160, txCount: 2 })!;
  assert.equal(summary.overTtt, 1);
  assert.equal(summary.capped, false);
  assert.ok(summary.maxIntervalMs > 180);
  assert.equal(trajectorySampling([0, 0, 1], 200), null);
  assert.equal(trajectorySampling([0, NaN, 1], 200), null);
});

test('too many control points, terrain gaps and invalid timing inputs cannot be submitted', () => {
  const tooMany = sampleTrajectory(points(...Array.from({ length: 101 }, (_, x) => [x])), 500, 36, true);
  assert.equal(tooMany.problem?.kind, 'too_many_controls');
  assert.equal(tooMany.waypoints.length, 0);
  const gap = sampleTrajectory(points([0], [1]), 500, 3.6, false, p => p.x === 0.5 ? undefined : p);
  assert.equal(gap.problem?.kind, 'terrain');
  assert.equal(gap.waypoints.length, 0);
  for (const value of [NaN, 0, Infinity, -1]) {
    assert.equal(sampleTrajectory(points([0], [1]), value, 3.6, true).waypoints.length, 0);
    assert.equal(sampleTrajectory(points([0], [1]), 500, value, true).waypoints.length, 0);
  }
});
