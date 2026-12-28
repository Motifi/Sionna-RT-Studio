import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { HandoverWindow, ServingReading, WindowSwitch } from '../src/api';
import { matchesTrial, pairedQuality, verifyWindow, windowChanges } from '../src/lib/handoverWindow';
import { analyzeTrajectory } from '../src/lib/trajectoryDiagnostics';
import { trajectoryRun } from './trajectory-fixtures';

function at(timeS: number, creditedFromS = 0, from = 'a', to = 'b'): WindowSwitch {
  return { from, to, timeS, creditedFromS, firstQualifiedS: creditedFromS, stepIndex: 1, pingPong: false,
    previousMs: 0, elapsedMs: 1000 * (timeS - creditedFromS) };
}

function fixture(): HandoverWindow {
  const full = at(65.88202460157892, 60.12195512232591);
  const dense = at(65.59401293781399, 60.4099574263168);
  const reading = (txId: string | null, dbm: number | null): ServingReading => ({ txId, dbm });
  return {
    associationVersion: 3, parentRunId: 'parent', localRunId: 'local', startTimeS: 60, endTimeS: 67, prefixCount: 1,
    policy: { hysteresisDb: 3, timeToTriggerMs: 5120, pingPongWindowS: 1 },
    shared: [1, 2, 3].map((parentIndex, i) => ({ parentIndex, localIndex: 2 * i, timeS: [60, 63, full.timeS][i] })),
    full: { count: 3, firstTxId: 'a', events: [full],
      serving: [reading('a', -20), reading('a', -90), reading(null, null), reading('b', null)] },
    local: { count: 6, firstTxId: 'a', events: [dense],
      serving: [reading('a', -91), reading('a', -10), reading(null, null), reading('b', -10), reading('b', -85), reading('b', -60)] },
    sparseHistory: { count: 4, firstTxId: 'a', events: [full] },
    sparseReset: { count: 4, firstTxId: 'a', events: [full] },
    denseHistory: { count: 6, firstTxId: 'a', events: [dense] },
  };
}

test('a window requires the same v3 replay, observed start and dwell on both traces', () => {
  const refinement = { parentRunId: 'p', centerSampleIndex: 1, localCenterIndex: 1, targetIntervalMs: 200,
    startTimeS: 1, endTimeS: 1.4, startDistanceM: 0 };
  const run = trajectoryRun([[-60,-70], [-60,-55], [-60,-55], [-60,-55]], [0,.2,.3,.4]);
  const trace = analyzeTrajectory({ ...run, refinement })!;
  const policy = { hysteresisDb: 3, timeToTriggerMs: 160, pingPongWindowS: 1 };
  const analysis = { ...policy, associationVersion: 3, servingTxIds: ['ap0','ap0','ap0','ap1'],
    handoverCount: 1, instantaneousChangeCount: 1, pingPongCount: 0, events: [{
      fromTxId: 'ap0', toTxId: 'ap1', fromTxName: 'A', toTxName: 'B', stepIndex: 3, timeS: .4,
      firstQualifiedS: .2, firstQualifiedStep: 1, elapsedMs: 200, pingPong: false }] };
  const readings = analysis.servingTxIds.map(txId => ({txId, dbm: txId === 'ap0' ? -60 : -55}));
  const base = { ...at(1.4, 1.2, 'ap0', 'ap1'), stepIndex: 3 };
  const sparse = { count: 3, firstTxId: 'ap0', events: [base] };
  const dense = { count: 4, firstTxId: 'ap0', events: [{ ...base, previousMs: 100 }] };
  const report: HandoverWindow = { ...policy, policy, associationVersion: 3, parentRunId: 'p', localRunId: 'a',
    startTimeS: 1, endTimeS: 1.4, prefixCount: 0,
    shared: [0,1,3].map((localIndex, parentIndex) => ({parentIndex, localIndex, timeS: 1+run.timeSeconds[localIndex]})),
    full: { ...sparse, events: [{...base, stepIndex:2}], serving: [readings[0],readings[1],readings[3]] },
    local: { ...dense, serving: readings }, sparseReset: sparse, sparseHistory: sparse, denseHistory: dense };
  verifyWindow(report, trace, analysis);
  assert.ok(matchesTrial(trace, policy, analysis));
  assert.ok(!matchesTrial(trace, policy, {...analysis, associationVersion: 2}));
  assert.ok(!matchesTrial(trace, policy, {...analysis, events: [], handoverCount: 0}));
  assert.ok(!matchesTrial(trace, policy, {...analysis, hysteresisDb: 6}));
  assert.ok(!matchesTrial(trace, policy, {...analysis, servingTxIds: ['ap0']}));
  for (const bad of [{firstQualifiedStep: 0}, {firstQualifiedS: 0}, {elapsedMs: 400},
    {firstQualifiedS: .3, firstQualifiedStep: 2, elapsedMs: 100}, {stepIndex: 4}, {toTxId: 'other'}]) {
    assert.ok(!matchesTrial(trace, policy, {...analysis, events: [{...analysis.events[0], ...bad}]}));
  }
  const immediate = { ...analysis, timeToTriggerMs: 0, events: [{...analysis.events[0],
    firstQualifiedS: .4, firstQualifiedStep: 3, elapsedMs: 0}] };
  assert.ok(matchesTrial(trace, immediate, immediate));
  assert.ok(!matchesTrial(trace, immediate, {...analysis, timeToTriggerMs: 0}));
  assert.throws(() => verifyWindow({...report, associationVersion: 2}, trace, {...analysis, associationVersion: 2}));
  assert.throws(() => verifyWindow({...report, associationVersion: 2}, trace, analysis));
  for (const bad of [{creditedFromS: 1}, {elapsedMs: 140}, {previousMs: 200}, {firstQualifiedS: 1.1}]) {
    const mismatch = structuredClone(report);
    Object.assign(mismatch.local.events[0], bad);
    assert.throws(() => verifyWindow(mismatch, trace, analysis));
  }
});

test('common scores count exact threshold, outages and missing serving paths in their denominator', () => {
  const data = fixture(), before = structuredClone(data);
  const scores = pairedQuality(data, -90);
  assert.deepEqual([scores.parentPassed, scores.localPassed, scores.total], [1, 1, 3]);
  assert.equal(scores.sameAp, 2);
  assert.equal(scores.bothUnassociated, 1);
  assert.equal(scores.parentOverall, 2);
  assert.equal(scores.localOverall, 4);
  assert.deepEqual([pairedQuality(data, -92).localPassed, pairedQuality(data, -89).parentPassed], [2, 0]);
  assert.deepEqual(data, before);
});

test('no interpolation, omission or silent denominator change for unusable matches', () => {
  const data = fixture();
  data.shared[1].localIndex = 99;
  assert.throws(() => pairedQuality(data, -90));
  data.shared = [];
  assert.throws(() => pairedQuality(data, -90));
});

test('signed millisecond effects use original clocks, including the two terms of the timer', () => {
  const data = fixture();
  const [change] = windowChanges(data);
  const rounded = (ms: number | null) => ms?.toFixed(3);
  assert.equal(rounded(change.observed), '-288.012');
  assert.equal(rounded(change.creditedShift), '288.002');
  assert.equal(rounded(change.overrunShift), '-576.014');
  assert.equal(change.gridHistory, change.observed);
  assert.equal(change.gridReset, change.observed);
  assert.deepEqual([change.initSparse, change.initDense, change.interaction, change.residual], [0, 0, 0, 0]);
  assert.equal(change.kind, 'grid');
});

test('no false attribution when there is a bridge residual or a grid and history interaction', () => {
  const data = fixture();
  data.sparseHistory.events = [at(65.9)];
  data.denseHistory.events = [at(65.8)];
  const [change] = windowChanges(data);
  assert.equal(change.kind, 'mixed');
  assert.equal(change.interaction?.toFixed(3), '-188.012');
  assert.equal(change.residual?.toFixed(3), '17.975');
  assert.equal((change.gridHistory! + change.initDense! + change.residual!).toFixed(3), change.observed?.toFixed(3));
  assert.equal((change.gridReset! + change.initSparse! + change.residual!).toFixed(3), change.observed?.toFixed(3));
  data.local.events = data.sparseReset.events = [at(65.8)];
  data.sparseHistory.events = data.denseHistory.events = [at(65.8)];
  assert.equal(windowChanges(data)[0].kind, 'residual');
});

test('pure initialization effect, no change, and zero TTT omit inappropriate claims', () => {
  const data = fixture();
  data.sparseReset.events = data.local.events;
  data.denseHistory.events = data.full.events;
  assert.equal(windowChanges(data)[0].kind, 'initial');
  data.sparseReset.events = data.local.events = data.full.events;
  assert.equal(windowChanges(data)[0].kind, 'equal');
  data.policy.timeToTriggerMs = 0;
  const [change] = windowChanges(data);
  assert.equal(change.creditedShift, null);
  assert.equal(change.overrunShift, null);
});

test('only unique changes in the same direction are paired, retaining the evidence when a control is absent', () => {
  const data = fixture();
  data.local.events = [];
  const [missing] = windowChanges(data);
  assert.equal(missing.observed, null);
  assert.equal(missing.initDense, null);
  assert.equal(missing.kind, 'unpaired');
  assert.notEqual(missing.gridHistory, null);
  data.local.events = [at(61, 60, 'b', 'a')];
  const reverse = windowChanges(data);
  assert.equal(reverse.length, 2);
  assert.ok(reverse.every(row => row.observed === null));
  data.local.events.push(at(62), at(63));
  const [repeated] = windowChanges(data);
  assert.equal(repeated.local.count, 2);
  assert.equal(repeated.observed, null);
  data.local.events = [at(65)];
  data.sparseHistory.events = [];
  assert.notEqual(windowChanges(data)[0].observed, null);
  assert.equal(windowChanges(data)[0].kind, 'unpaired');
  for (const run of [data.full, data.local, data.sparseReset, data.denseHistory]) run.events = [];
  assert.deepEqual(windowChanges(data), []);
});
