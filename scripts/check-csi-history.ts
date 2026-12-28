import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as api from '../src/api';
import * as trajectory from '../src/lib/trajectory';
import { startCsiJob } from '../src/lib/simulationJobs';
import type { SimulationJob } from '../src/lib/simulationJobs';
import { checkCsiJob, CsiIdentityError } from '../src/lib/csiOwnership';

const runId = 'b'.repeat(32);

test('history requests are scoped to the selected project and preserve archived metadata by default', async () => {
  const requests: { url: string; body: unknown }[] = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    requests.push({ url: String(url), body: init?.body ? JSON.parse(String(init.body)) : undefined });
    return Response.json(String(url).endsWith('/' + runId) ? { run: { projectId: 'project-a', runId } } : []);
  };
  try {
    await api.listCsiRuns('project-a');
    await api.readCsiRun('project-a', runId);
    await api.inspectCsiLink('run-b', { txId: 'ap', rxId: 'ue', sampleIndex: 2 }, 'project-a');
    await api.exportCsiRun('run-b', undefined, 'project-a');
    await api.replayCsiHandover('run-b', { hysteresisDb: 2.5, timeToTriggerMs: 80, pingPongWindowS: 1.5 }, 'project-a');
    await api.replayCsiHandover('run-c', { hysteresisDb: 0, timeToTriggerMs: 0 });
    await api.inspectCsiLink('run-b', { txId: 'ap', rxId: 'ue', sampleIndex: 2 }, 'project-a', { allPaths: true });
    const refinement = { projectId: 'project-a', parentRunId: 'run-b', centerSampleIndex: 1,
      targetIntervalMs: 100, sourceTimes: [1, 1.1, 1.2] };
    await startCsiJob(refinement, 'retry id');
    assert.deepEqual(requests.map(request => request.url), [
      '/api/projects/project-a/csi-runs',
      '/api/projects/project-a/csi-runs/' + runId,
      '/api/csi-runs/run-b/preview?sampleIndex=2&txId=ap&rxId=ue&projectId=project-a',
      '/api/csi-runs/run-b/export?projectId=project-a',
      '/api/csi-runs/run-b/handover?projectId=project-a',
      '/api/csi-runs/run-c/handover',
      '/api/csi-runs/run-b/preview?sampleIndex=2&txId=ap&rxId=ue&projectId=project-a&allPaths=true',
      '/api/simulation-jobs/csi/refine?jobId=retry%20id',
    ]);
    assert.deepEqual(requests[3].body, {});
    assert.deepEqual(requests[7].body, refinement);
    assert.deepEqual(requests[4].body, { hysteresisDb: 2.5, timeToTriggerMs: 80, pingPongWindowS: 1.5 });
  } finally {
    globalThis.fetch = original;
  }
});

test('foreign, missing and substituted identities never reach history or a live result', async () => {
  const original = globalThis.fetch;
  try {
    const valid = { projectId: 'a', runId };
    for (const entry of [{ ...valid, projectId: 'b' }, { runId }, { ...valid, runId: 'bad' }, null]) {
      globalThis.fetch = async () => Response.json([valid, entry]);
      await assert.rejects(api.listCsiRuns('a'), CsiIdentityError);
      globalThis.fetch = async () => Response.json({ run: entry });
      await assert.rejects(api.readCsiRun('a', runId), CsiIdentityError);
    }
    globalThis.fetch = async () => Response.json({ run: valid });
    await assert.rejects(api.readCsiRun('a', 'f'.repeat(32)), CsiIdentityError);
    globalThis.fetch = async () => Response.json([valid]);
    assert.deepEqual(await api.listCsiRuns('a'), [valid]);
  } finally {
    globalThis.fetch = original;
  }
});

test('only an explicit job ID conflict becomes a terminal non-cancellable submission', async () => {
  const original = globalThis.fetch;
  const input = { projectId: 'a', mode: 'trajectory' } as api.CsiRunRequest;
  try {
    const conflict = 'This job ID already belongs to a different simulation request.';
    globalThis.fetch = async () => Response.json({ detail: conflict }, { status: 409 });
    const response = await startCsiJob(input, 'submitted-id');
    assert.equal(response.errorCode, 'CSI_TASK_CONFLICT');
    assert.equal(response.jobId, 'submitted-id');
    assert.equal(response.canCancel, false);
    assert.equal(response.status, 'failed');
    assert.equal(response.result, null);
    for (const [status, detail] of [[409, 'The saved trajectory inputs are incomplete or unreadable.'], [503, conflict]] as const) {
      globalThis.fetch = async () => Response.json({ detail }, { status });
      await assert.rejects(startCsiJob(input, 'submitted-id'), (e: unknown) => e instanceof api.ApiRequestError && e.status === status);
    }
  } finally {
    globalThis.fetch = original;
  }
});

test('rejected CSI inputs, unavailable source and full queue never masquerade as lost status', async () => {
  const original = globalThis.fetch;
  const refinement = { projectId: 'a', parentRunId: runId, centerSampleIndex: 3, targetIntervalMs: 160, sourceTimes: [1, 2] };
  try {
    for (const [status, code] of [[400, 'CSI_INVALID_INPUT'], [422, 'CSI_INVALID_INPUT'],
      [404, 'CSI_REFINEMENT_SOURCE'], [409, 'CSI_REFINEMENT_SOURCE'], [429, 'CSI_QUEUE_FULL']] as const) {
      globalThis.fetch = async () => Response.json({ detail: 'server detail' }, { status });
      const result = await startCsiJob(refinement, 'new-job');
      assert.equal(result.errorCode, code);
      assert.equal(result.status, 'failed');
      assert.equal(result.error, 'server detail');
      assert.equal(result.result, null);
      assert.equal(result.canCancel, false);
    }
  } finally {
    globalThis.fetch = original;
  }
});

test('only the requested job, project, mode and refinement source can supply a result', () => {
  const input = { projectId: 'a', mode: 'trajectory' as const };
  const result = { ...input, runId } as api.CsiRun;
  const job: SimulationJob<api.CsiRun> = { jobId: 'job', kind: 'csi', status: 'succeeded', result,
    stage: 'finished', error: null, queuePosition: null, canCancel: false };
  assert.equal(checkCsiJob(input, 'job', job), job);
  const pending = { ...job, status: 'running' as const, result: null };
  assert.equal(checkCsiJob(input, 'job', pending), pending);
  for (const bad of [{ ...job, jobId: 'other' }, { ...pending, jobId: 'other' }, { ...job, kind: 'coverage' as const },
    { ...job, result: null }, ...[{ projectId: 'b' }, { projectId: undefined }, { mode: 'static' }, { runId: 'bad' },
      { refinement: { parentRunId: 'other' } }].map(change => ({ ...job, result: { ...result, ...change } as api.CsiRun }))]) {
    const checked = checkCsiJob(input, 'job', bad);
    assert.equal(checked.status, 'failed');
    assert.equal(checked.errorCode, 'CSI_RESPONSE_MISMATCH');
    assert.equal(checked.result, null);
    assert.equal(checked.canCancel, false);
    assert.equal(checked.jobId, 'job');
  }
  const local = { projectId: 'a', parentRunId: 'c'.repeat(32) };
  const refinement = { parentRunId: local.parentRunId } as NonNullable<api.CsiRun['refinement']>;
  const child = { ...job, result: { ...result, refinement } };
  assert.equal(checkCsiJob(local, 'job', child), child);
  assert.equal(checkCsiJob({ ...local, parentRunId: 'another' }, 'job', child).result, null);
  const ephemeral = { ...input, projectId: undefined };
  assert.equal(checkCsiJob(ephemeral, 'job', job).result, null);
  const temporary = { ...job, result: { ...result, projectId: undefined } };
  assert.equal(checkCsiJob(ephemeral, 'job', temporary), temporary);
});

test('historical markers use the actual resolved ENU coordinates', () => {
  const device = { height: 1, heightReference: 'roof' as const, enu: { x: 0, y: 0, z: 0 } };
  assert.deepEqual(trajectory.deviceAtRunPosition(device, [12, -4, 7]), {
    height: 7, heightReference: 'enu', enu: { x: 12, y: -4, z: 7 },
  });
  assert.equal(trajectory.deviceAtRunPosition(device, undefined), device);
});

test('paired replay sends only the active policy and selects the child in its own project', async () => {
  const original = globalThis.fetch;
  const policy = { hysteresisDb: 0, timeToTriggerMs: 0, pingPongWindowS: 0 };
  globalThis.fetch = async (url, init) => {
    assert.equal(String(url), '/api/projects/proj%201/csi-runs/local%2Frun/handover-window');
    assert.equal(init?.method, 'POST');
    assert.deepEqual(JSON.parse(String(init?.body)), policy);
    return new Response('{}');
  };
  try {
    const recorded = { ...policy, events: [], servingTxIds: ['unexpected'], parentRunId: 'wrong' };
    await api.compareCsiHandoverWindow('proj 1', 'local/run', recorded);
  } finally {
    globalThis.fetch = original;
  }
});

test('changing sample or trial parameters cancels the obsolete read', async () => {
  const original = globalThis.fetch;
  globalThis.fetch = async (_url, init) => {
    await Promise.resolve();
    init?.signal?.throwIfAborted();
    return new Response('{}');
  };
  try {
    const controller = new AbortController();
    const pending = [
      api.inspectCsiLink('r', { txId: 'a', rxId: 'ue', sampleIndex: 0 }, undefined, { signal: controller.signal }),
      api.inspectCsiLink('r', { txId: 'a', rxId: 'ue', sampleIndex: 0 }, undefined, { signal: controller.signal, allPaths: true }),
      api.replayCsiHandover('r', { hysteresisDb: 1, timeToTriggerMs: 0 }, undefined, controller.signal),
      api.compareCsiHandoverWindow('p', 'r', { hysteresisDb: 1, timeToTriggerMs: 0 }, controller.signal),
    ];
    controller.abort();
    await Promise.all(pending.map(request => assert.rejects(request, { name: 'AbortError' })));
  } finally {
    globalThis.fetch = original;
  }
});
