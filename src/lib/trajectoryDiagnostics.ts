import type { CsiRun, HandoverAnalysis, TxLinkMetrics } from '../api';
import { csvRow, type CsvCell } from './csv';

export interface TrajectorySample {
  index: number;
  timeS: number;
  distanceM: number;
  position: number[];
  links: (TxLinkMetrics | null)[];
  best: TxLinkMetrics | null;
  sumDbm: number | null;
}

export interface TrajectoryTrace extends Pick<CsiRun,
  'runId' | 'projectId' | 'sceneId' | 'carrierFrequencyGhz' | 'txIds' | 'txNames' | 'trajectoryContext' | 'refinement'> {
  rxId: string;
  samples: TrajectorySample[];
  maxIntervalMs: number;
  handover: HandoverAnalysis | null;
}

/** Join by AP ID in recorded order. A missing row is a data error, not an outage. */
export function analyzeTrajectory(run: CsiRun): TrajectoryTrace | null {
  const { steps, timeSeconds, txIds, txNames, trajectoryContext, handover } = run;
  if (run.mode !== 'trajectory' || run.rxIds.length !== 1 || !txIds.length || new Set(txIds).size !== txIds.length
      || timeSeconds.length < 2 || timeSeconds[0] !== 0 || steps?.length !== timeSeconds.length
      || run.rxPositions.length !== timeSeconds.length) return null;
  const samples: TrajectorySample[] = [];
  let maxIntervalMs = 0;
  let distanceM = 0;
  for (const [index, timeS] of timeSeconds.entries()) {
    const step = steps[index];
    const position = run.rxPositions[index]?.[0];
    if (step?.index !== index || step.perTx?.length !== txIds.length || position?.length !== 3
        || !position.every(Number.isFinite) || !Number.isFinite(timeS)) return null;
    if (index) {
      const previous = samples[index - 1];
      const dt = timeS - previous.timeS;
      if (dt <= 0) return null;
      maxIntervalMs = Math.max(maxIntervalMs, dt * 1000);
      distanceM += Math.hypot(...position.map((v, axis) => v - previous.position[axis]));
    }
    const byId = new Map(step.perTx.map(link => [link.txId, link]));
    let best: TxLinkMetrics | null = null;
    const links: (TxLinkMetrics | null)[] = [];
    for (const id of txIds) {
      const link = byId.get(id);
      if (!link || !Number.isInteger(link.numPaths) || link.numPaths < 0) return null;
      if (!link.numPaths) {
        links.push(null);
        continue;
      }
      if (!Number.isFinite(link.receivedPowerDbm)) return null;
      links.push(link);
      if (!best || link.receivedPowerDbm > best.receivedPowerDbm) best = link;
    }
    const summed = trajectoryContext ? trajectoryContext.combineMode === 'sum' : step.rmsDelaySpreadValid === false;
    const sumDbm = summed && best && Number.isFinite(step.receivedPowerDbm) ? step.receivedPowerDbm : null;
    samples.push({ index, timeS, distanceM, position, links, best, sumDbm });
  }
  const validA3 = txIds.length > 1 && Array.isArray(handover?.servingTxIds) && handover.servingTxIds.length === samples.length
    && handover.servingTxIds.every(id => id === null || txIds.includes(id))
    && Array.isArray(handover.events) && handover.events.every(e => Number.isInteger(e?.stepIndex)
      && !!samples[e.stepIndex] && txIds.includes(e.fromTxId) && txIds.includes(e.toTxId) && Number.isFinite(e.timeS));
  return {
    runId: run.runId, projectId: run.projectId, sceneId: run.sceneId, carrierFrequencyGhz: run.carrierFrequencyGhz,
    trajectoryContext, refinement: run.refinement, rxId: run.rxIds[0], txIds, txNames, samples, maxIntervalMs, handover: validA3 ? handover : null,
  };
}

export function linkStatus(link: TxLinkMetrics | null, threshold: number) {
  return !link ? 'no_path' : link.receivedPowerDbm >= threshold ? 'pass' : 'weak';
}

export function assessTrajectory(trace: TrajectoryTrace, threshold: number) {
  const gaps: { start: number; end: number }[] = [];
  let worst: TrajectorySample | null = null;
  let weak = 0, missing = 0;
  for (const sample of trace.samples) {
    if (sample.best && (!worst || sample.best.receivedPowerDbm < worst.best!.receivedPowerDbm)) worst = sample;
    const state = linkStatus(sample.best, threshold);
    if (state === 'pass') continue;
    if (state === 'weak') weak++;
    else missing++;
    const previous = gaps.at(-1);
    if (previous && previous.end === sample.index - 1) previous.end = sample.index;
    else gaps.push({ start: sample.index, end: sample.index });
  }
  return { passed: trace.samples.length - weak - missing, weak, missing, worst, gaps };
}

export function nearestSample(samples: TrajectorySample[], timeS: number) {
  return samples.reduce((best, item) => Math.abs(item.timeS - timeS) < Math.abs(best.timeS - timeS) ? item : best);
}

export function servingLink(sample: TrajectorySample, analysis: HandoverAnalysis) {
  const id = analysis.servingTxIds[sample.index];
  return sample.links.find(link => link?.txId === id) ?? null;
}

export function servingQuality(trace: TrajectoryTrace, analysis: HandoverAnalysis, threshold: number) {
  let passed = 0, belowBest = 0;
  for (const sample of trace.samples) {
    const link = servingLink(sample, analysis);
    if (link && link.receivedPowerDbm >= threshold) passed++;
    if (sample.best && (!link || link.receivedPowerDbm < sample.best.receivedPowerDbm)) belowBest++;
  }
  return { passed, belowBest };
}

function associationCells(sample: TrajectorySample, analysis?: HandoverAnalysis | null): CsvCell[] {
  const event = analysis?.events.find(e => e.stepIndex === sample.index);
  const serving = analysis && servingLink(sample, analysis);
  return [
    analysis?.associationVersion ?? (analysis ? 1 : null), analysis?.hysteresisDb, analysis?.timeToTriggerMs,
    analysis?.pingPongWindowS, analysis?.servingTxIds[sample.index], serving?.receivedPowerDbm,
    event && (event.pingPong ? 'ping_pong' : 'handover'), event?.fromTxId, event?.toTxId,
  ];
}

function timingCells(sample: TrajectorySample, analysis?: HandoverAnalysis | null): CsvCell[] {
  const event = analysis?.associationVersion === 3 ? analysis.events.find(e => e.stepIndex === sample.index) : null;
  return [
    event?.firstQualifiedStep, event?.firstQualifiedS, event?.elapsedMs,
  ];
}

export function trajectoryCsv(trace: TrajectoryTrace, threshold: number, trial?: HandoverAnalysis | null) {
  const source = trace.refinement;
  const columns = ['version', 'hysteresis_db', 'ttt_ms', 'ping_pong_window_s', 'tx_id', 'rss_dbm', 'event', 'from_id', 'to_id'];
  const evidence = ['first_qualified_index', 'first_qualified_s', 'elapsed_ms'];
  const lines = [csvRow([
    'run_id', 'rx_id', 'sample_index', 'time_s', 'distance_m', 'east_m', 'north_m', 'up_m',
    'tx_id', 'tx_name', 'path_count', 'rss_dbm', 'rms_delay_ns', 'max_doppler_hz', 'los',
    'sum_dbm', 'best_tx_id', 'best_dbm', 'threshold_dbm', 'tx_status', 'best_status',
    ...columns.map(k => 'a3_' + k), ...columns.map(k => 'trial_' + k),
    ...(source ? ['parent_run_id', 'parent_time_s', 'parent_distance_m'] : []),
    ...evidence.map(k => 'a3_' + k), ...evidence.map(k => 'trial_' + k),
  ])];
  for (const sample of trace.samples) {
    const policies = [...associationCells(sample, trace.handover), ...associationCells(sample, trial)];
    const timing = [...timingCells(sample, trace.handover), ...timingCells(sample, trial)];
    sample.links.forEach((link, i) => lines.push(csvRow([
      trace.runId, trace.rxId, sample.index, sample.timeS, sample.distanceM, ...sample.position,
      trace.txIds[i], trace.txNames[i], link?.numPaths ?? 0, link?.receivedPowerDbm,
      link?.rmsDelaySpreadNs, link?.maxDopplerHz, link?.losStatus, sample.sumDbm,
      sample.best?.txId, sample.best?.receivedPowerDbm, threshold, linkStatus(link, threshold), linkStatus(sample.best, threshold), ...policies,
      ...(source ? [source.parentRunId, source.startTimeS + sample.timeS, source.startDistanceM + sample.distanceM] : []),
      ...timing,
    ])));
  }
  return lines.join('\r\n') + '\r\n';
}
