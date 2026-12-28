import assert from 'node:assert/strict';
import { test } from 'node:test';
import { OrthographicCamera, PerspectiveCamera } from 'three';
import { analyzeTrajectory } from '../src/lib/trajectoryDiagnostics';
import { followTxId, markerSamples, pickTrajectorySample } from '../src/lib/trajectoryPlayback';
import { trajectoryRun } from './trajectory-fixtures';

const trace = analyzeTrajectory({
  ...trajectoryRun([[-70, -92], [-90, -91], [-96, -94], [null, null], [null, -85], [-82, -82]]),
  handover: { hysteresisDb: 3, timeToTriggerMs: 160, pingPongWindowS: 1, associationVersion: 2,
    servingTxIds: ['ap0', 'ap0', 'ap0', null, 'ap1', 'ap1'], handoverCount: 0,
    pingPongCount: 0, instantaneousChangeCount: 1, events: [] },
})!;

test('the fixed, strongest and recorded A3 modes are distinct and handle outages', () => {
  assert.equal(followTxId(trace, 'fixed', 2, 'ap1'), 'ap1');
  assert.equal(followTxId(trace, 'best', 2, 'ap0'), 'ap1');
  assert.equal(followTxId(trace, 'a3', 2, 'ap1'), 'ap0');
  assert.equal(followTxId(trace, 'a3', 5, 'ap0'), 'ap1');
  assert.equal(followTxId(trace, 'best', 5, 'ap1'), 'ap0');
  assert.equal(followTxId(trace, 'a3', 3, 'ap1'), 'ap1');
  assert.equal(followTxId(trace, 'best', 3, 'ap0'), 'ap0');
  assert.equal(followTxId({ ...trace, handover: null }, 'a3', 2, 'ap0'), 'ap0');
  assert.equal(followTxId({ ...trace, handover: { ...trace.handover!, servingTxIds: ['ap0','ap0','ap0',null,'ap0','ap1'] } },
    'a3', 4, 'ap1'), 'ap0');
});

test('3D data uses the recorded position, the same threshold and recorded A3 event indices', () => {
  const markers = markerSamples({ ...trace, handover: { ...trace.handover!, events: [
    { stepIndex: 2, timeS: 2, fromTxName: 'A', fromTxId: 'ap0', toTxName: 'B', toTxId: 'ap1', pingPong: false },
  ] } }, -90);
  assert.deepEqual(markers.map(m => m.status), ['pass', 'pass', 'weak', 'no_path', 'pass', 'pass']);
  assert.deepEqual(markers.map(m => m.handover), [false, false, true, false, false, false]);
  assert.deepEqual(markers[2].point.toArray().map(v => v || 0), [6, 8, 0]);
  assert.deepEqual(markerSamples(trace, -82).map(m => m.status), ['pass', 'weak', 'weak', 'no_path', 'weak', 'pass']);
});

test('3D picks use CSS pixels, ignore depth-clipped points, and break ties near the current time', () => {
  const camera = new OrthographicCamera(-20, 20, 20, -20, 0.1, 100);
  camera.position.z = 10;
  camera.updateMatrixWorld();
  const markers = markerSamples(trace, -90);
  const pick = (x: number, y: number, current = 0) => pickTrajectorySample(markers, camera, 400, 400, x, y, current);
  assert.equal(pick(260, 120), 2);
  assert.equal(pick(265, 123), 2);
  assert.equal(pick(270, 140), null);
  assert.equal(pick(290, 80), 3);
  markers[4].point.copy(markers[2].point);
  assert.equal(pick(260, 120, 5), 4);
  assert.equal(pick(260, 120, 1), 2);
  const perspective = new PerspectiveCamera(60, 1, 0.1, 100);
  perspective.position.z = -10;
  perspective.updateMatrixWorld();
  assert.equal(pickTrajectorySample(markers, perspective, 400, 400, 200, 200, 0), null);
});
