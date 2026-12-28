import type { CsiRun } from '../src/api';
import { DEFAULT_SOLVER_OPTIONS } from '../src/types';

// Synthetic measurements. Reverse the order in each step to catch positional joins.
export function trajectoryRun(rss: (number | null)[][], times = rss.map((_, i) => i)): CsiRun {
  const txIds = rss[0].map((_, i) => 'ap' + i);
  const txNames = txIds.map(id => id.toUpperCase());
  return {
    mode: 'trajectory', output: 'cir', runId: 'a', projectId: 'project', sceneId: 'office', txIds, txNames,
    timeSeconds: times, rxIds: ['ue'], rxNames: ['User'], rxPositions: times.map((_, i) => [[3 * i, 0, 4 * i]]),
    txPositions: txIds.map(() => [0, 0, 2]), frequenciesHz: [0], shape: [rss.length, 1, 1, txIds.length, 1, 1],
    pathCount: 2, uncompressedBytes: 32, carrierFrequencyGhz: 3.5, numSubcarriers: 1, subcarrierSpacing: 30000,
    normalizeDelays: true, links: [],
    trajectoryContext: { anchor: null, maxDepth: 1, rxArray: [1, 1], options: { ...DEFAULT_SOLVER_OPTIONS }, combineMode: 'sum' },
    steps: rss.map((powers, index) => ({
      index, rxPosition: { x: 3 * index, y: 0, z: 4 * index }, paths: [],
      receivedPowerDbm: -89.99, rmsDelaySpreadNs: 0, rmsDelaySpreadValid: false,
      numPaths: powers.filter(p => p !== null).length * 2, maxDopplerHz: 15, losStatus: 'NLOS',
      perTx: powers.map((p, i) => ({
        txId: txIds[i], txName: txNames[i], receivedPowerDbm: p ?? -200, numPaths: p === null ? 0 : 2,
        rmsDelaySpreadNs: p === null ? 0 : 24, maxDopplerHz: p === null ? 0 : 15, losStatus: 'NLOS' as const,
      })).reverse(),
    })),
  };
}

export const qualityCases = [
  { name: "threshold_equality_single_ap", times: [0, 0.1, 0.35],
    rss: [[-90], [-90], [-91]], threshold: -90, best: [0, 0, 0],
    passed: 2, weak: 1, missing: 0, worst: 2, gaps: [[2, 2]] },
  { name: "both_aps_minus93_below_threshold", times: [0, 0.12, 0.3, 0.55],
    rss: [[-93, -93], [-93, -93], [-93, -93], [-93, -93]], threshold: -90, best: [0, 0, 0, 0],
    passed: 0, weak: 4, missing: 0, worst: 0, gaps: [[0, 3]] },
  { name: "all_no_path", times: [0, 0.2, 0.45],
    rss: [[null, null], [null, null], [null, null]], threshold: -95, best: [null, null, null],
    passed: 0, weak: 0, missing: 3, worst: null, gaps: [[0, 2]] },
  { name: "strong_weak_crossing", times: [0, 0.1, 0.25, 0.55, 0.9],
    rss: [[-85, -95], [-92, -88], [-95, -90], [-91, -92], [-89, -91]], threshold: -90, best: [0, 1, 1, 0, 0],
    passed: 4, weak: 1, missing: 0, worst: 3, gaps: [[3, 3]] },
  { name: "multiple_middle_gaps", times: [0, 0.09, 0.22, 0.37, 0.58, 0.74, 0.93],
    rss: [[-88, -105], [-102, -108], [-97.5, -99], [null, null], [-101, -98.5], [-104.5, -100.2], [-100, -103]], threshold: -100, best: [0, 0, 0, null, 1, 1, 0],
    passed: 4, weak: 2, missing: 1, worst: 1, gaps: [[1, 1], [3, 3], [5, 5]] },
  { name: "three_ap_left_tie", times: [0, 0.16, 0.41, 0.65],
    rss: [[-92, -90, -90], [-88, -88, -91], [-95, -90, -90], [-91, -93, -94]], threshold: -90, best: [1, 0, 1, 0],
    passed: 3, weak: 1, missing: 0, worst: 3, gaps: [[3, 3]] },
  { name: "four_ap_threshold_minus75", times: [0, 0.14, 0.33, 0.49, 0.8],
    rss: [[-80, -78, -76, -74], [-75, -75, -76, -77], [-80, null, -79, -82], [null, null, null, null], [-74.5, -74.4, -76, -78]], threshold: -75, best: [3, 0, 2, null, 1],
    passed: 3, weak: 1, missing: 1, worst: 2, gaps: [[2, 3]] },
  { name: "decimal_extremely_weak_signal", times: [0, 0.11, 0.27, 0.48, 0.76],
    rss: [[-86.4, -110.2, null], [-130.75, -128.5, -125.25], [null, -104.5, -105], [-115.2, null, -112.8], [-107.25, -106.75, -107]], threshold: -105, best: [0, 2, 1, 2, 1],
    passed: 2, weak: 3, missing: 0, worst: 1, gaps: [[1, 1], [3, 4]] },
  { name: "all_passed_empty_gaps", times: [0, 0.18, 0.41, 0.7],
    rss: [[-80, -96], [-94, -92], [-93, -94], [-95, -95.5]], threshold: -95, best: [0, 1, 0, 0],
    passed: 4, weak: 0, missing: 0, worst: 3, gaps: [] },
  { name: "min_two_samples", times: [0, 0.37],
    rss: [[-90, -84.5, -84.5, -92], [-88, -86, -89.2, -87.5]], threshold: -85, best: [1, 1],
    passed: 1, weak: 1, missing: 0, worst: 1, gaps: [[1, 1]] },
  { name: "leading_and_trailing_gaps", times: [0, 0.3, 0.52, 0.71, 1.15],
    rss: [[-102, -98], [null, -97], [-90, -96], [-94.5, -95], [null, null]], threshold: -95, best: [1, 1, 0, 0, null],
    passed: 2, weak: 2, missing: 1, worst: 0, gaps: [[0, 1], [4, 4]] },
  { name: "single_ap_mixed_gap", times: [0, 0.18, 0.43, 0.61, 0.83, 1.07],
    rss: [[-95], [-100], [null], [-105.5], [null], [-99.95]], threshold: -100, best: [0, 0, null, 0, null, 0],
    passed: 3, weak: 1, missing: 2, worst: 3, gaps: [[2, 4]] },
];

export const comparisonCases = [
  { name: "no common paths",
    a: [-80, null, -95, null], b: [null, -85, null, -70], threshold: -90, passA: 1, passB: 2, added: 2, lost: 2,
    delta: [null, null, null, null], worstDropIndex: null },
  { name: "all null",
    a: [null, null, null], b: [null, null, null], threshold: -90, passA: 0, passB: 0, added: 0, lost: 0,
    delta: [null, null, null], worstDropIndex: null },
  { name: "all improvement",
    a: [-100, -95, -92], b: [-90, -88, -85], threshold: -90, passA: 0, passB: 3, added: 0, lost: 0,
    delta: [10, 7, 7], worstDropIndex: null },
  { name: "signed delta cancellation",
    a: [-80, -100, -85], b: [-85, -95, -85], threshold: -90, passA: 2, passB: 2, added: 0, lost: 0,
    delta: [-5, 5, 0], worstDropIndex: 0 },
  { name: "repeated worst drop",
    a: [-80, -90, -95, -100], b: [-95, -105, -100, -95], threshold: -90, passA: 2, passB: 0, added: 0, lost: 0,
    delta: [-15, -15, -5, 5], worstDropIndex: 0 },
  { name: "exact threshold boundary",
    a: [-90, -90, null], b: [-90, -95, -90], threshold: -90, passA: 2, passB: 2, added: 1, lost: 0,
    delta: [0, -5, null], worstDropIndex: 1 },
  { name: "extremely weak valid -230",
    a: [-230, -230, null], b: [-230, -240, -230], threshold: -90, passA: 0, passB: 0, added: 1, lost: 0,
    delta: [0, -10, null], worstDropIndex: 1 },
  { name: "zero dBm and decimals",
    a: [0, -80.5, -95.25], b: [-0.5, -80.5, -94.75], threshold: -90, passA: 2, passB: 2, added: 0, lost: 0,
    delta: [-0.5, 0, 0.5], worstDropIndex: 0 },
];
