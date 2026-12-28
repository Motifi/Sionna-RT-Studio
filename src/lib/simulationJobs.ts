import { ApiRequestError, errorDetail, type CoverageJobRequest, type CsiRun, type CsiRunRequest, type CsiRefinementRequest } from '../api';
import type { RadioMapGrid } from '../types';
import { withRequestTimeout } from '../utils';
import { failedCsiJob } from './csiOwnership';

export interface SimulationJob<T> {
  jobId: string;
  kind: 'csi' | 'coverage';
  status: 'queued' | 'running' | 'cancelling' | 'succeeded' | 'failed' | 'cancelled';
  stage: 'waiting' | 'preparing' | 'tracing' | 'processing' | 'saving' | 'finished';
  queuePosition: number | null;
  canCancel: boolean;
  error: string | null;
  errorCode?: string;
  result: T | null;
}

const BASE = '/api/simulation-jobs';
const TIMEOUT_MS = 15_000;

function requestJob<T>(url: string, options: RequestInit = {}, signal?: AbortSignal): Promise<SimulationJob<T>> {
  return withRequestTimeout(TIMEOUT_MS, async requestSignal => {
    const response = await fetch(url, { ...options, signal: requestSignal });
    if (!response.ok) throw new ApiRequestError(response.status, await errorDetail(response));
    return await response.json() as SimulationJob<T>;
  }, signal);
}

function startJob<T>(kind: SimulationJob<T>['kind'] | 'csi/refine', input: unknown, jobId?: string): Promise<SimulationJob<T>> {
  const query = jobId ? `?jobId=${encodeURIComponent(jobId)}` : '';
  return requestJob<T>(`${BASE}/${kind}${query}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
}

export async function startCsiJob(input: CsiRunRequest | CsiRefinementRequest, jobId?: string): Promise<SimulationJob<CsiRun>> {
  try {
    return await startJob<CsiRun>('parentRunId' in input ? 'csi/refine' : 'csi', input, jobId);
  } catch (cause) {
    if (!jobId || !(cause instanceof ApiRequestError)) throw cause;
    // A conflicting ID was definitively rejected. Never poll/cancel that other
    // request or reuse its ID on manual retry. Other 409s can concern the source archive.
    if (cause.status === 409 && cause.message === 'This job ID already belongs to a different simulation request.') {
      return failedCsiJob(jobId, 'CSI_TASK_CONFLICT', cause.message);
    }
    // Apply these only to the submission. A 404 while polling after a restart
    // has different semantics: the job might already have published a result.
    if ('parentRunId' in input && (cause.status === 404 || cause.status === 409)) {
      return failedCsiJob(jobId, 'CSI_REFINEMENT_SOURCE', cause.message);
    }
    if (cause.status === 400 || cause.status === 422) return failedCsiJob(jobId, 'CSI_INVALID_INPUT', cause.message);
    if (cause.status === 429) return failedCsiJob(jobId, 'CSI_QUEUE_FULL', cause.message);
    throw cause;
  }
}

export function startCoverageJob(input: CoverageJobRequest, jobId?: string): Promise<SimulationJob<RadioMapGrid>> {
  return startJob('coverage', input, jobId);
}

export function pollSimulationJob<T>(jobId: string, signal?: AbortSignal): Promise<SimulationJob<T>> {
  return requestJob<T>(`${BASE}/${encodeURIComponent(jobId)}`, {}, signal);
}

export function cancelSimulationJob<T>(jobId: string): Promise<SimulationJob<T>> {
  return requestJob<T>(`${BASE}/${encodeURIComponent(jobId)}`, { method: 'DELETE' });
}
