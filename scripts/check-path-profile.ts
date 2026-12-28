import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { CsiLinkPreview } from '../src/api';
import { pathProfile, pathProfileCsv } from '../src/lib/pathProfile';

// Synthetic power-delay data, independently checked against the expected ordering.
const fixtures = [
  {"name":"empty","paths":[],"first":null,"count":0,"ordered":[],"relative":[],"strongest":null},
  {"name":"single-fractional","paths":[[12.5,-41.75]],"first":12.5,"count":1,"ordered":[0],"relative":[0],"strongest":0},
  {"name":"first-not-strongest","paths":[[5,-80],[8.5,-52],[15.25,-61.5]],"first":5,"count":3,"ordered":[0,1,2],"relative":[0,3.5,10.25],"strongest":1},
  {"name":"truncated-first-lost","paths":[[10,-70],[12,-55],[18,-62]],"first":6.5,"count":4,"ordered":[0,1,2],"relative":[3.5,5.5,11.5],"strongest":1},
  {"name":"truncated-first-unknown","paths":[[3.75,-60],[1.25,-45],[2.5,-58]],"first":null,"count":5,"ordered":[1,2,0],"relative":[null,null,null],"strongest":1},
  {"name":"unordered-full","paths":[[4,-65],[1.5,-50],[7.25,-58],[2.5,-72]],"first":1.5,"count":4,"ordered":[1,3,0,2],"relative":[2.5,0,5.75,1],"strongest":1},
  {"name":"duplicate-delay-tie","paths":[[5,-40],[2,-55],[5,-35],[8,-60]],"first":2,"count":4,"ordered":[1,0,2,3],"relative":[3,0,3,6],"strongest":2},
  {"name":"equal-power-tie","paths":[[3,-50],[6,-30],[9,-30],[12,-70]],"first":3,"count":4,"ordered":[0,1,2,3],"relative":[0,3,6,9],"strongest":1},
  {"name":"very-weak-power","paths":[[1,-120.5],[3.5,-95.25],[6,-130.75]],"first":1,"count":3,"ordered":[0,1,2],"relative":[0,2.5,5],"strongest":1},
  {"name":"zero-dbm","paths":[[2.25,-10],[4.5,0],[7,-15.5]],"first":2.25,"count":3,"ordered":[0,1,2],"relative":[0,2.25,4.75],"strongest":1},
  {"name":"zero-delay-tie","paths":[[0,-44],[0,-39],[1.5,-60]],"first":0,"count":3,"ordered":[0,1,2],"relative":[0,0,1.5],"strongest":1},
  {"name":"five-path-mixed","paths":[[8.25,-64],[1.125,-48.5],[3.75,-52.25],[10.5,-70],[6.5,-55]],"first":1.125,"count":5,"ordered":[1,2,4,0,3],"relative":[7.125,0,2.625,9.375,5.375],"strongest":1},
];

function preview({ paths, first, count }: typeof fixtures[number]): CsiLinkPreview {
  return {
    frequenciesHz: [], magnitudeDb: [],
    paths: paths.map(([delayNs, receivedPowerDbm], i) => ({
      id: 'p' + i, type: 'Reflection', order: 1, delayNs, receivedPowerDbm, dopplerHz: i ? -i : null,
      distance: 30, pathLossDb: 20 - receivedPowerDbm, phasesRad: [], materialsReached: [], interactionKinds: ['specular'],
      points: [{ x: 1, y: 2, z: 3 }, { x: 1, y: 4, z: 4 }, { x: 5, y: 6, z: 7 }],
    })),
    metrics: { firstArrivalDelayNs: first, totalRxPowerDbm: -52, numPaths: count, strongestPathPowerDbm: -53,
      strongestPathType: 'Reflection', rmsDelaySpreadNs: 28.6, losStatus: 'NLOS' },
  };
}

for (const data of fixtures) {
  test('power-delay profile · ' + data.name, () => {
    const link = preview(data);
    const before = structuredClone(link);
    const report = pathProfile(link);
    assert.equal(report.firstNs, data.first);
    assert.equal(report.total, data.count);
    assert.equal(report.truncated, data.count > data.paths.length);
    assert.equal(report.strongest?.index ?? null, data.strongest);
    assert.deepEqual(report.byDelay.map(row => row.index), data.ordered);
    assert.deepEqual(report.rows.map(row => row.excessNs), data.relative);
    assert.deepEqual(report.rows.map(row => row.path.delayNs), data.paths.map(pair => pair[0]));
    assert.equal(report.rmsNs, data.count ? 28.6 : null);
    assert.deepEqual(link, before);
  });
}

test('legacy results infer the first arrival only when every path is present', () => {
  const link = preview(fixtures[2]);
  delete link.metrics.firstArrivalDelayNs;
  assert.equal(pathProfile(link).firstNs, 5);
  link.metrics.numPaths += 1;
  assert.equal(pathProfile(link).firstNs, null);
  assert.ok(pathProfile(link).rows.every(row => row.excessNs === null));
  link.metrics.firstArrivalDelayNs = 999;
  assert.equal(pathProfile(link).firstNs, null);
  link.metrics.rmsDelaySpreadValid = false;
  assert.equal(pathProfile(link).rmsNs, null);
});

test('power ranks stay with solver IDs through ties, delay ordering and a longer list', () => {
  const link = preview(fixtures[7]);
  link.paths[2].id = 'path_54';
  const full = pathProfile(link);
  assert.deepEqual(full.byPower.map(row => row.powerRank), [1, 2, 3, 4]);
  assert.deepEqual(full.byDelay.map(row => row.powerRank), [3, 1, 2, 4]);
  const brief = pathProfile({ ...link, paths: full.byPower.slice(0, 2).map(row => row.path) });
  for (const profile of [brief, full]) {
    const second = profile.byDelay.find(row => row.path.id === 'path_54')!;
    assert.equal(second.powerRank, 2);
    assert.equal(second.path, link.paths[2]);
    assert.equal(profile.byPower[1], second);
  }
});

test('path CSV identifies sample, truncation, full-link first arrival, signed Doppler and exact geometry', () => {
  const link = preview(fixtures[3]);
  const profile = pathProfile(link);
  const rows = pathProfileCsv(profile, 'run-3', { sampleIndex: 2, txId: 'tx', rxId: 'rx' }, 1.25).trimEnd().split('\r\n');
  assert.equal(rows.length, 4);
  const header = rows[0].split(',');
  const row = rows[2].split(',');
  assert.equal(row[header.indexOf('power_rank')], '1');
  assert.equal(rows[1].split(',')[header.indexOf('power_rank')], '3');
  const cells = ['run_id', 'sample_index', 'time_s', 'tx_id', 'rx_id', 'path_id', 'total_paths', 'listed_paths',
    'delay_ns', 'excess_delay_ns', 'first_arrival_ns', 'rms_delay_ns', 'doppler_hz', 'interaction_kinds'];
  assert.deepEqual(cells.map(key => row[header.indexOf(key)]), ['run-3', '2', '1.25', 'tx', 'rx', 'p1', '4', '3',
    String(fixtures[3].paths[1][0]), String(fixtures[3].relative[1]), '6.5', '28.6', '-1', 'specular']);
  assert.match(rows[1], /"\[\[1,2,3\],\[1,4,4\],\[5,6,7\]\]"/);
  assert.equal(rows[1].split(',')[header.indexOf('doppler_hz')], '');
});
