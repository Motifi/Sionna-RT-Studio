import { Fragment, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { HandoverAnalysis, HandoverConfig } from '../api';
import { replayCsiHandover } from '../api';
import { useI18n } from '../i18n';
import { servingQuality, type TrajectoryTrace } from '../lib/trajectoryDiagnostics';
import { CURRENT_A3_VERSION, matchesTrial } from '../lib/handoverWindow';
import { NumberField } from './NumberField';
import { A3WindowComparison } from './A3WindowComparison';

export const MAX_TRIAL_DRAFTS = 32;

interface Props {
  trace: TrajectoryTrace;
  original: HandoverAnalysis;
  experiment: ReturnType<typeof useHandoverTrial>;
  threshold: number;
  seek: (index: number, txId?: string) => void;
}

function HandoverEvents({ analysis, seek, offset }: Pick<Props, 'seek'> & { analysis: HandoverAnalysis; offset?: number }) {
  const { t } = useI18n();
  if (!analysis.events.length) return <p className="text-slate-600">{offset != null
    ? t('No handover observed in this window.', '本区间未观察到切换。')
    : t('No handover observed on this route.', '全程未观察到切换。')}</p>;
  return (
    <ul className="max-h-32 space-y-1 overflow-y-auto">
      {analysis.events.map(event => <li key={event.stepIndex}>
        <button type="button" onClick={() => seek(event.stepIndex, event.toTxId)}
          className="btn-quiet flex w-full cursor-pointer items-baseline gap-2 px-2 py-1.5 text-left">
          <span className="readout shrink-0">{event.timeS.toFixed(3)} s · #{event.stepIndex + 1}
            {offset != null && <span className="block text-[10px] text-slate-600">
              {t('Full route', '全程')} {(event.timeS + offset).toFixed(3)} s
            </span>}
          </span>
          <span className="min-w-0 break-words">{event.fromTxName} → {event.toTxName}
            {analysis.associationVersion === CURRENT_A3_VERSION && event.firstQualifiedStep != null
              && event.elapsedMs != null && <span className="block text-[10px] text-slate-600">
                {t('First qualified', '首次满足')} #{event.firstQualifiedStep + 1} · {event.elapsedMs.toFixed(3)} ms
              </span>}
            {event.pingPong && <span className="text-amber-800">{t(' · ping-pong', ' · 乒乓')}</span>}
          </span>
        </button>
      </li>)}
    </ul>
  );
}

export function useHandoverTrial(
  trace: TrajectoryTrace, draft: HandoverConfig | null, onEditDraft: (draft: HandoverConfig | null) => void,
  parentDraft?: HandoverConfig,
) {
  const { t } = useI18n();
  const [response, setResponse] = useState<{ trace: TrajectoryTrace; draft: HandoverConfig; result: HandoverAnalysis } | null>(null);
  const trial = response && response.trace === trace && response.draft === draft ? response.result : null;
  const [error, setError] = useState('');
  const panel = useRef<HTMLDetailsElement>(null);
  const focusAfterCopy = useRef(false);
  const matchesParent = !!parentDraft && !!draft && parentDraft.hysteresisDb === draft.hysteresisDb
    && parentDraft.timeToTriggerMs === draft.timeToTriggerMs
    && (parentDraft.pingPongWindowS ?? 1) === (draft.pingPongWindowS ?? 1);
  const change = (next: HandoverConfig | null) => {
    setResponse(null);
    setError('');
    onEditDraft(next);
  };
  const applyParent = () => {
    if (!parentDraft) return;
    focusAfterCopy.current = true;
    change({ ...parentDraft });
  };
  useLayoutEffect(() => {
    if (!focusAfterCopy.current || !panel.current) return;
    focusAfterCopy.current = false;
    panel.current.open = true;
    panel.current.querySelector('summary')?.focus({ preventScroll: true });
    panel.current.scrollIntoView({ block: 'start' });
  }, [draft]);
  useEffect(() => {
    if (!draft) return;
    setError('');
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      replayCsiHandover(trace.runId, draft, trace.projectId, controller.signal).then(
        result => {
          if (controller.signal.aborted) return;
          if (matchesTrial(trace, draft, result)) setResponse({ trace, draft, result });
          else setError('A3_RESPONSE_MISMATCH');
        },
        reason => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : String(reason)); },
      );
    }, 220);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [draft, trace]);
  const message = error === 'A3_RESPONSE_MISMATCH'
    ? t('Check A3 v3, trial settings and sample times. Recorded results are unchanged.',
      '试算版本、参数或采样时间不符，请检查后端是否支持 A3 v3。原记录未改动。')
    : error;
  return { draft, trial, error: message, change, matchesParent, applyParent, panel };
}

export function TrajectoryHandover({ trace, original, experiment, threshold, seek }: Props) {
  const { t } = useI18n();
  const { draft, trial, error, change } = experiment;
  const [expanded, setExpanded] = useState(!!draft);
  const columns = trial ? [original, trial] : [original];
  const quality = columns.map(analysis => servingQuality(trace, analysis, threshold));
  const coarse = (config: HandoverConfig) => config.timeToTriggerMs > 0 && trace.maxIntervalMs > config.timeToTriggerMs + 1e-9;
  const fieldClass = 'readout mt-1 w-full min-w-0 rounded border border-[var(--line)] bg-white px-1.5 py-1 text-xs';
  return (
    <details id="trajectory-a3" ref={experiment.panel} open={expanded} onToggle={event => setExpanded(event.currentTarget.open)}
      className="border-t border-[var(--line)] pt-2.5">
      <summary className="cursor-pointer font-semibold text-slate-800">
        {t(`A3 handovers · ${original.handoverCount}`, `A3 切换 · ${original.handoverCount} 次`)}
        <span className="ml-2 text-[11px] font-normal text-slate-600">
          {trial ? t(`Trial · ${trial.handoverCount}`, `试算 · ${trial.handoverCount} 次`)
            : error ? t('Trial failed', '试算失败') : draft ? t('Updating…', '试算中…') : t('Review & try settings', '查看与试算')}
        </span>
      </summary>
      <div className="mt-2 grid gap-2 text-[11px]">
        <div className="flex flex-wrap items-baseline justify-between gap-1">
          <span>{t('Recorded', '原运行')} v{original.associationVersion ?? 1} · {original.hysteresisDb} dB / {original.timeToTriggerMs} ms · {original.pingPongWindowS} s</span>
          <span>{t(`${original.instantaneousChangeCount} raw switches`, `瞬时最强切换 ${original.instantaneousChangeCount} 次`)}</span>
        </div>
        <p>{t('A3 v3 starts each candidate timer at zero on first qualification. Trials reuse saved RSS.',
          'A3 v3 为每个候选单独计时，首次满足条件从零起计。试算复用已存 RSS。')}</p>
        {original.associationVersion !== CURRENT_A3_VERSION && <p className="text-amber-800">
          {t('Recorded events keep their original clock. Use a v3 trial for same-window comparisons.',
            '原记录保留旧计时和切换事件。同窗比较请先试算，统一使用 v3。')}
          {(original.associationVersion ?? 1) === 1 && t(' v1 may retain an AP across an outage.', 'v1 可能在断链时保留服务 AP。')}
        </p>}
        <HandoverEvents analysis={original} seek={seek} offset={trace.refinement?.startTimeS} />
        {trace.refinement && draft && <div className="grid gap-1 rounded-md bg-teal-50 p-2 text-teal-950">
          {experiment.matchesParent && <strong>{t('Matches the full-route trial settings', '与全程试算参数一致')}</strong>}
          <p>{t('The trial uses local RSS. The serving AP and timer restart at the first sample. Both sampling and initial state can affect the result.',
            '试算复用局部 RSS。服务 AP 和计时从区间首点重新初始化。采样间隔和初始状态都可能影响切换。')}</p>
        </div>}
        {draft ? <div className="grid gap-2 rounded-md bg-slate-50 p-2">
          <div className="flex items-center justify-between gap-1">
            <strong>{t('Trial · saved RSS', '试算 · 复用已有 RSS')}</strong>
            <button type="button" id="btn-reset-trial" onClick={() => change(null)} className="cursor-pointer text-[var(--accent-deep)] underline">
              {t('Restore original', '恢复原结果')}
            </button>
          </div>
          <div className="grid grid-cols-3 gap-1.5">
            <label className="min-w-0">{t('Hyst. (dB)', '迟滞 (dB)')}
              <NumberField id="trial-hysteresis" min={0} max={15} step={0.5} value={draft.hysteresisDb}
                className={fieldClass} onChange={hysteresisDb => change({ ...draft, hysteresisDb })} />
            </label>
            <label className="min-w-0">TTT (ms)
              <NumberField id="trial-ttt" min={0} max={5120} step="any" value={draft.timeToTriggerMs}
                className={fieldClass} onChange={timeToTriggerMs => change({ ...draft, timeToTriggerMs })} />
            </label>
            <label className="min-w-0">{t('Ping-pong (s)', '乒乓窗口 (s)')}
              <NumberField id="trial-window" min={0} max={10} step={0.1} value={draft.pingPongWindowS ?? 1}
                className={fieldClass} onChange={pingPongWindowS => change({ ...draft, pingPongWindowS })} />
            </label>
          </div>
          {error ? <p role="alert" className="break-words text-red-700">{error}{' '}
            <button type="button" className="underline" onClick={() => change({ ...draft })}>{t('Retry', '重试')}</button>
          </p> : !trial && <span role="status">{t('Updating…', '试算中…')}</span>}
          <p className="text-slate-600">{t(
            `This page keeps settings for the last ${MAX_TRIAL_DRAFTS} edited runs until reload or project import. Export the AP CSV to keep results. The CSI ZIP is unchanged.`,
            `本页按运行暂存最近 ${MAX_TRIAL_DRAFTS} 组试算参数，刷新或导入项目后清空。可导出逐 AP CSV，原设置与 CSI ZIP 不变。`)}</p>
        </div> : <button type="button" id="btn-trial-a3" className="btn-quiet cursor-pointer px-2 py-1.5 text-xs"
          onClick={() => change({ hysteresisDb: original.hysteresisDb, timeToTriggerMs: original.timeToTriggerMs,
            pingPongWindowS: original.pingPongWindowS })}>{t('Try A3 settings without tracing', '试算 A3 参数 · 无需重新追踪')}</button>}
        <table id={trial ? 'trial-result' : undefined} className="w-full text-right">
          <thead><tr><th className="pb-1 text-left">{t('Serving AP', '服务 AP')}</th><th>{t('Original', '原运行')} v{original.associationVersion ?? 1}</th>
            {trial && <th>{t('Trial', '试算')} v{trial.associationVersion}</th>}</tr></thead>
          <tbody>{[
            [t('Handovers', '切换次数'), columns.map(c => c.handoverCount)],
            [t('Ping-pongs', '乒乓次数'), columns.map(c => c.pingPongCount)],
            [t('Samples below best', '弱于最强的样点'), quality.map(q => q.belowBest)],
            [t('Serving pass rate', '服务样点达标率'), quality.map(q => (100 * q.passed / trace.samples.length).toFixed(1) + '%')],
          ].map(([label, values]: [string, (string | number)[]]) => (
            <tr key={label} className="border-t border-[var(--line)]">
              <th scope="row" className="py-1 text-left font-normal">{label}</th>
              {values.map((v, i) => <td key={i} className="readout">{v}</td>)}
            </tr>
          ))}</tbody>
        </table>
        {trial && <div id="trial-events" className="grid gap-1">
          <strong>{t('Trial handovers', '试算切换')} · {trial.timeToTriggerMs} ms</strong>
          <HandoverEvents analysis={trial} seek={seek} offset={trace.refinement?.startTimeS} />
        </div>}
        {trace.refinement && <Fragment key={trace.runId}>
          <A3WindowComparison trace={trace} analysis={draft ? trial : original} threshold={threshold} seek={seek} />
        </Fragment>}
        {(coarse(original) || (draft && coarse(draft))) && <p className="rounded bg-amber-50 p-2 leading-relaxed text-amber-800">
          {t(`The longest sample interval (${trace.maxIntervalMs.toFixed(1)} ms) exceeds TTT. Switches are resolved only at sampled times.`,
            `最长采样间隔 ${trace.maxIntervalMs.toFixed(1)} ms 超过触发时间。只能定位到采样时刻，切换时刻精度受限。`)}
        </p>}
      </div>
    </details>
  );
}
