import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { HandoverAnalysis } from '../src/api';
import {
  analyzeTrajectory, assessTrajectory, nearestSample, servingQuality, trajectoryCsv,
} from '../src/lib/trajectoryDiagnostics';
import { qualityCases, trajectoryRun } from './trajectory-fixtures';

const six = () => trajectoryRun(
  [[-70, -92], [-90, -91], [-96, -94], [null, null], [null, -85], [-82, -82]],
  [0, 0.1, 0.4, 1.2, 1.3, 1.9],
);
const association: HandoverAnalysis = {
  hysteresisDb: 3, timeToTriggerMs: 160, pingPongWindowS: 1, associationVersion: 2,
  servingTxIds: ['ap0', 'ap0', 'ap0', null, 'ap1', 'ap1'], handoverCount: 0,
  pingPongCount: 0, instantaneousChangeCount: 2, events: [],
};

for (const fixture of qualityCases) {
  test('recorded RSS · ' + fixture.name, () => {
    const run = trajectoryRun(fixture.rss, fixture.times);
    const before = structuredClone(run);
    const trace = analyzeTrajectory(run);
    assert.ok(trace);
    assert.deepEqual(trace.samples.map(s => s.best?.txId ?? null), fixture.best.map(n => n === null ? null : 'ap' + n));
    const stats = assessTrajectory(trace, fixture.threshold);
    assert.equal(stats.passed, fixture.passed);
    assert.equal(stats.weak, fixture.weak);
    assert.equal(stats.missing, fixture.missing);
    assert.equal(stats.worst?.index ?? null, fixture.worst);
    assert.deepEqual(stats.gaps.map(g => [g.start, g.end]), fixture.gaps);
    assert.deepEqual(run, before);
  });
}

test('uneven times, ENU arc length and threshold changes use the frozen samples', () => {
  const trace = analyzeTrajectory(six())!;
  assert.deepEqual(trace.samples.map(s => s.distanceM), [0, 5, 10, 15, 20, 25]);
  assert.equal(nearestSample(trace.samples, 0.62).index, 2);
  assert.equal(nearestSample(trace.samples, -1).index, 0);
  assert.equal(nearestSample(trace.samples, 3).index, 5);
  assert.ok(Math.abs(trace.maxIntervalMs - 800) < 1e-9);
  const result = assessTrajectory(trace, -90);
  assert.equal(result.passed, 4);
  assert.equal(result.worst?.best?.receivedPowerDbm, -94);
  assert.equal(result.weak, 1);
  assert.equal(result.missing, 1);
  assert.deepEqual(result.gaps.map(g => [g.start, g.end]), [[2, 3]]);
  assert.equal(assessTrajectory(trace, -94).passed, 5);
  assert.equal(servingQuality(trace, association, -94).passed, 4);
  assert.equal(servingQuality(trace, association, -94).belowBest, 1);
});

test('refinement CSV distinguishes local and parent time and distance', () => {
  const refinement = { parentRunId: 'full', startTimeS: 10, endTimeS: 11.9, startDistanceM: 12.5,
    centerSampleIndex: 14, localCenterIndex: 2, targetIntervalMs: 800 };
  const trace = analyzeTrajectory({ ...six(), refinement })!;
  const [header, ...lines] = trajectoryCsv(trace, -90).trimEnd().split('\r\n');
  const columns = header.split(',');
  const row = lines[4].split(',');
  assert.deepEqual(['parent_run_id', 'time_s', 'parent_time_s', 'distance_m', 'parent_distance_m']
    .map(key => row[columns.indexOf(key)]), ['full', '0.4', '10.4', '10', '22.5']);
});

test('never count incomplete runs as outage or use an unrelated A3 sequence', () => {
  const run = six();
  assert.equal(analyzeTrajectory({ ...run, mode: 'static' }), null);
  assert.equal(analyzeTrajectory({ ...run, steps: [] }), null);
  assert.equal(analyzeTrajectory({ ...run, rxPositions: [] }), null);
  assert.equal(analyzeTrajectory({ ...run, timeSeconds: [0, 1, 1, 2, 3, 4] }), null);
  assert.equal(analyzeTrajectory({ ...run, handover: { ...association, servingTxIds: ['ap3'] } })?.handover, null);
  assert.equal(analyzeTrajectory({ ...run, handover: { ...association, events: undefined } })?.handover, null);
  assert.equal(analyzeTrajectory({ ...run, handover: { ...association, servingTxIds: undefined } })?.handover, null);
  assert.equal(analyzeTrajectory({ ...run, steps: [...run.steps!].reverse() }), null);
  run.steps![1].perTx![0].txId = 'ap0';
  assert.equal(analyzeTrajectory(run), null);
});

test('resolved weak paths are not power sentinels and zero dBm is a valid best link', () => {
  const trace = analyzeTrajectory(trajectoryRun([[null, -250], [-200, null], [0, -20]]))!;
  assert.deepEqual(trace.samples.map(s => s.best?.receivedPowerDbm), [-250, -200, 0]);
  assert.equal(assessTrajectory(trace, -230).passed, 2);
});

test('CSV keeps one row per AP and sample, including gaps, original and trial policies', () => {
  const trace = analyzeTrajectory({ ...six(), handover: association })!;
  const trial = { ...association, associationVersion: 3, timeToTriggerMs: 0, hysteresisDb: 0, servingTxIds: ['ap0', 'ap0', 'ap1', null, 'ap1', 'ap1'],
    handoverCount: 1, events: [{ stepIndex: 2, timeS: 0.4, firstQualifiedStep: 2, firstQualifiedS: 0.4, elapsedMs: 0,
      fromTxId: 'ap0', fromTxName: 'AP0', toTxId: 'ap1', toTxName: 'AP1', pingPong: false }] };
  const [header, ...lines] = trajectoryCsv(trace, -90, trial).trimEnd().split('\r\n');
  const columns = header.split(',');
  assert.equal(lines.length, 12);
  const rows = lines.map(line => Object.fromEntries(line.split(',').map((value, i) => [columns[i], value])));
  assert.deepEqual(rows.map(row => row.tx_id), Array(6).fill(['ap0', 'ap1']).flat());
  assert.deepEqual(['time_s', 'distance_m', 'east_m', 'up_m', 'rss_dbm', 'rms_delay_ns', 'max_doppler_hz',
    'best_tx_id', 'a3_tx_id', 'trial_tx_id', 'trial_event', 'trial_ttt_ms', 'threshold_dbm', 'best_status'].map(key => rows[4][key]),
    ['0.4', '10', '6', '8', '-96', '24', '15', 'ap1', 'ap0', 'ap1', 'handover', '0', '-90', 'weak']);
  for (const field of ['rss_dbm', 'rms_delay_ns', 'max_doppler_hz', 'los', 'best_tx_id', 'sum_dbm', 'a3_tx_id']) {
    assert.equal(rows[6][field], '');
  }
  assert.ok(!columns.includes('status'));
  assert.deepEqual(rows.map(row => row.tx_status), ['pass', 'weak', 'pass', 'weak', 'weak', 'weak',
    'no_path', 'no_path', 'no_path', 'pass', 'pass', 'pass']);
  assert.deepEqual(rows.map(row => row.best_status), ['pass', 'pass', 'weak', 'no_path', 'pass', 'pass'].flatMap(s => [s, s]));
  assert.equal(rows[0].path_count, '2');
  assert.deepEqual(['a3_version', 'trial_version', 'a3_first_qualified_s', 'trial_first_qualified_index',
    'trial_first_qualified_s', 'trial_elapsed_ms'].map(key => rows[4][key]), ['2','3','','2','0.4','0']);
  assert.equal(rows[0].trial_first_qualified_s, '');
  assert.ok(header.indexOf('trial_to_id') < header.indexOf('a3_first_qualified_index'));
});

test('CSV quotes names and protects spreadsheet cells while preserving numeric signs', () => {
  const run = six();
  run.txNames[0] = '=1,"quoted"\nAP';
  run.rxIds[0] = '  +cmd';
  const csv = trajectoryCsv(analyzeTrajectory(run)!, -90);
  assert.ok(csv.includes('"\'=1,""quoted""\nAP"'));
  assert.ok(csv.includes("'  +cmd"));
  assert.match(csv, /,-70,/);
});
