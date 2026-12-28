import type { CsiRefinementRequest, CsiRun, CsiRunRequest } from '../api';
import type { SimulationJob } from './simulationJobs';

export class CsiIdentityError extends Error {
  constructor() { super('CSI history identity mismatch'); }
}

type Identity = Pick<CsiRun, 'projectId' | 'runId'>;
type Intent = Pick<CsiRunRequest, 'projectId' | 'mode'> | Pick<CsiRefinementRequest, 'projectId' | 'parentRunId'>;

export function matchesCsiIdentity(value: Identity | null | undefined, projectId?: string, runId?: string): boolean {
  return !!value && value.projectId === projectId && typeof value.runId === 'string'
    && /^[0-9a-f]{32}$/.test(value.runId) && (runId === undefined || value.runId === runId);
}

function matchesResult(input: Intent, result: CsiRun | null) {
  if (!result || !matchesCsiIdentity(result, input.projectId)) return false;
  if ('parentRunId' in input) {
    return result.mode === 'trajectory' && result.refinement?.parentRunId === input.parentRunId
      && result.runId !== input.parentRunId;
  }
  return result.mode === input.mode && !result.refinement;
}

export function failedCsiJob(jobId: string, errorCode: string, error: string): SimulationJob<CsiRun> {
  return { jobId, kind: 'csi', status: 'failed', stage: 'finished', queuePosition: null, canCancel: false,
    errorCode, error, result: null };
}

// Fail closed before loading a preview, refreshing history, or opening a local archive.
export function checkCsiJob(input: Intent, jobId: string, snapshot: SimulationJob<CsiRun>): SimulationJob<CsiRun> {
  if (snapshot?.kind === 'csi' && snapshot.jobId === jobId
      && (snapshot.status !== 'succeeded' || matchesResult(input, snapshot.result))) return snapshot;
  return failedCsiJob(jobId, 'CSI_RESPONSE_MISMATCH', 'CSI response does not match this request');
}
