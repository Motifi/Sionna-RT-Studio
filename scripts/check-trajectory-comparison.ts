import assert from 'node:assert/strict';
import { test } from 'node:test';
import { analyzeTrajectory } from '../src/lib/trajectoryDiagnostics';
import { compareTrajectories, trajectoryComparisonCsv } from '../src/lib/trajectoryComparison';
import { comparisonCases, trajectoryRun } from './trajectory-fixtures';

const trace = (values: (number | null)[], runId: string) =>
  analyzeTrajectory({ ...trajectoryRun(values.map(value => [value])), runId })!;

for (const fixture of comparisonCases) {
  test('aligned deployments · ' + fixture.name, () => {
    const result = compareTrajectories(trace(fixture.a, 'a'), trace(fixture.b, 'b'), fixture.threshold);
    assert.ok(!('reason' in result));
    assert.equal(result.before.passed, fixture.passA);
    assert.equal(result.after.passed, fixture.passB);
    assert.equal(result.added, fixture.added);
    assert.equal(result.lost, fixture.lost);
    assert.deepEqual(result.rows.map(row => row.deltaDb), fixture.delta);
    assert.equal(result.worstDrop?.index ?? null, fixture.worstDropIndex);
  });
}

test('different AP layouts and output formats can share the same UE path', () => {
  const a = trace([-80, null, -95, null], 'a');
  const changed = trajectoryRun([[-86, -85], [-85, null], [null, null], [null, null]]);
  changed.trajectoryContext!.combineMode = 'best_server';
  const b = analyzeTrajectory({ ...changed, output: 'cir_cfr', runId: 'b' })!;
  const result = compareTrajectories(a, b, -90);
  assert.ok(!('reason' in result));
  assert.equal(result.passDeltaPoints, 25);
  assert.equal(result.common, 1);
  assert.equal(result.meanDeltaDb, -5);
  assert.deepEqual(result.rows.map(r => r.state), ['both', 'added', 'lost', 'neither']);
  const [header, ...lines] = trajectoryComparisonCsv(result).trimEnd().split('\r\n');
  assert.equal(lines.length, 4);
  const columns = header.split(',');
  const values = (key: string) => lines.map(l => l.split(',')[columns.indexOf(key)]);
  assert.deepEqual(values('delta_db'), ['-5', '', '', '']);
  assert.deepEqual(values('best_tx_id_b'), ['ap1', 'ap0', '', '']);
  assert.deepEqual(values('distance_m'), ['0', '5', '10', '15']);
  assert.deepEqual(values('threshold_dbm'), ['-90', '-90', '-90', '-90']);
});

test('no joint paths still reports connectivity and has no average dB difference', () => {
  const result = compareTrajectories(trace([-93, null], 'a'), trace([null, -80], 'b'), -90);
  assert.ok(!('reason' in result));
  assert.equal(result.meanDeltaDb, null);
  assert.equal(result.passDeltaPoints, 50);
});

test('incompatible frames, devices, scenes and radio settings explain why comparison is blocked', () => {
  const a = trace([-80, -81], 'a');
  const b = trace([-77, -78], 'b');
  const context = b.trajectoryContext!;
  const incompatible = [
    [a, 'same_run'], [{ ...b, projectId: 'other' }, 'project'], [{ ...b, rxId: 'ue2' }, 'ue'],
    [{ ...b, trajectoryContext: undefined }, 'context'],
    [{ ...b, trajectoryContext: { ...context, anchor: { latitude: 0, longitude: 90 } } }, 'anchor'],
    [{ ...b, carrierFrequencyGhz: 28 }, 'frequency'], [{ ...b, sceneId: 'other' }, 'scene'],
    [{ ...b, trajectoryContext: { ...context, rxArray: [2, 1] as [number, number] } }, 'array'],
    [{ ...b, trajectoryContext: { ...context, maxDepth: 3 } }, 'solver'],
    [{ ...b, trajectoryContext: { ...context, options: { ...context.options, pathSeed: 13 } } }, 'solver'],
    [trace([-70, -71, -72], 'b'), 'length'],
  ] as const;
  for (const [candidate, reason] of incompatible) {
    assert.deepEqual(compareTrajectories(a, candidate, -90), { reason });
  }
});

test('align by exact sample order with 1 mm 3D and 1 microsecond tolerance', () => {
  const a = trace([-80, -80, -80], 'a');
  const b = trace([-70, -70, -70], 'b');
  b.samples[1].timeS += 1e-6;
  b.samples[1].position[2] += 1e-3;
  assert.ok(!('reason' in compareTrajectories(a, b, -90)));
  b.samples[1].position[0] += 0.0004;
  b.samples[2].timeS += 0.001;
  assert.deepEqual(compareTrajectories(a, b, -90), { reason: 'position', index: 1 });
  b.samples[1].position[0] = 3;
  assert.deepEqual(compareTrajectories(a, b, -90), { reason: 'time', index: 2 });
});
