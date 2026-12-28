import { useState } from 'react';
import { Focus } from 'lucide-react';
import type { CsiRefinementRequest, CsiRun } from '../api';
import { useI18n } from '../i18n';
import { formatCsiBytes } from '../lib/csiSize';
import { MAX_LINK_SNAPSHOTS } from '../lib/trajectory';
import { planRefinement } from '../lib/trajectoryRefinement';

interface Props {
  run: CsiRun;
  index: number;
  maxIntervalMs: number;
  disabled: boolean;
  pause: () => void;
  onRefine: (request: CsiRefinementRequest) => void;
  onReturn: () => void;
}

// Allow room for preserved turns and uneven intervals in a 100-point window.
const suggestedRadius = (ms: number) => Math.min(6, 37.5 * ms / 1000);
const field = 'readout mt-1 w-full min-w-0 rounded border border-[var(--line)] bg-white px-2 py-1.5 text-xs';
const quiet = 'btn-quiet cursor-pointer px-2 py-1 disabled:opacity-50';

export function TrajectoryRefinement({ run, index, maxIntervalMs, disabled, pause, onRefine, onReturn }: Props) {
  const { t } = useI18n();
  const info = run.refinement;
  const ttt = run.handover?.timeToTriggerMs ?? 0;
  const target = ttt > 0 && ttt < maxIntervalMs - 1e-9 ? ttt : Math.max(1, Math.floor(maxIntervalMs / 2));
  const [radius, setRadius] = useState(String(suggestedRadius(target)));
  const [step, setStep] = useState(String(target));
  if (info) return (
    <div id="trajectory-refined-result" className="grid gap-1.5 rounded-md bg-teal-50 p-2 text-[11px] leading-relaxed text-teal-950">
      <div className="flex flex-wrap items-center justify-between gap-1">
        <strong>{t('Local result', '局部精算结果')} · {run.timeSeconds.length} {t('points', '点')}</strong>
        <button type="button" id="btn-refinement-parent" disabled={disabled} className={quiet}
          onClick={() => { pause(); onReturn(); }}>
          {t('Full route archive', '返回全程归档')} #{info.centerSampleIndex + 1}
        </button>
      </div>
      <p>{t('Source', '原运行')} {info.parentRunId.slice(0, 8)} · {info.startTimeS.toFixed(3)}–{info.endTimeS.toFixed(3)} s
        {' · '}{t('From', '起点')} {info.startDistanceM.toFixed(2)} m</p>
      <p className="readout">{t('Full-route time', '全程时刻')} {(info.startTimeS + run.timeSeconds[index]).toFixed(3)} s
        {' · '}{t('Max. gap / target', '最大间隔 / 目标')} {maxIntervalMs.toFixed(2)} / {info.targetIntervalMs} ms</p>
      <p>{t('The chart and quality metrics cover this window only.', '图表和达标率仅对应本区间。')}
        {run.handover && t(' A3 restarts at the first sample.', 'A3 从首点重新初始化。')}</p>
    </div>
  );
  if (!run.projectId || !run.trajectoryContext) return <p className="text-[11px] text-slate-600">
    {t('Local refinement needs a saved run with complete inputs.', '局部精算需要已保存且输入完整的运行。')}
  </p>;
  const plan = planRefinement(run, index, Number(radius), Number(step));
  const valid = plan && Number(step) >= 1 && Number(radius) >= .001;
  return (
    <details id="trajectory-refinement" onToggle={e => { if (e.currentTarget.open) pause(); }}
      className="rounded-md border border-[var(--line)] bg-[#f6faf9] px-2.5 py-2 text-[11px] text-slate-700">
      <summary className="cursor-pointer text-xs font-semibold text-[var(--accent-deep)]">
        {t('Local refinement', '局部精算')} · #{index + 1} · {run.timeSeconds[index].toFixed(3)} s
      </summary>
      <div className="mt-2 grid min-w-0 gap-2 leading-relaxed">
        <p>{t('Follow the saved 3D route around this sample. All positions are retraced in the original scene. Path counts and IDs may change.',
          '以当前样点为中心，沿原运行的三维折线加密。所有位置都在原场景重新追踪，路径数量和 ID 可能变化。')}</p>
        <div className="flex flex-wrap gap-1.5">
          {[target, target / 2].filter(ms => ms >= 1).map(ms =>
            <button key={ms} type="button" disabled={disabled} className={quiet} data-refine-step={ms}
              onClick={() => { pause(); setRadius(String(suggestedRadius(ms))); setStep(String(ms)); }}>
              {ms} ms · ±{suggestedRadius(ms)} s
            </button>)}
        </div>
        <div className="grid grid-cols-2 gap-2">
          <label>{t('Each side (s)', '前后各 (s)')}
            <input id="refine-radius" type="number" min="0.001" step="any" className={field} disabled={disabled}
              value={radius} onFocus={pause} onChange={e => setRadius(e.target.value)} />
          </label>
          <label>{t('Max. gap (ms)', '间隔上限 (ms)')}
            <input id="refine-step" type="number" min="1" step="any" className={field} disabled={disabled}
              value={step} onFocus={pause} onChange={e => setStep(e.target.value)} />
          </label>
        </div>
        {valid ? <div id="refinement-estimate" className="grid gap-1 rounded border border-[var(--line)] bg-white p-2">
          <p className="readout font-semibold">{plan.start.toFixed(3)}–{plan.end.toFixed(3)} s · {(plan.end - plan.start).toFixed(3)} s</p>
          <p>{t('Max. gap', '最大间隔')} <b className="readout">{plan.maxIntervalMs.toFixed(2)} ms</b>
            {' · '}{t('Original positions kept', '保留原采样位置')} {plan.retained}</p>
          <div className={`flex flex-wrap justify-between gap-1 ${plan.count > plan.limit ? 'font-semibold text-red-700' : ''}`}>
            <span>{t('Points', '样点')} {plan.count} / {plan.limit}</span>
            <span>{t('Link snapshots', '链路快照')} {plan.links} / {MAX_LINK_SNAPSHOTS}</span>
          </div>
          <p>{run.output === 'cir_cfr' && `CFR ${formatCsiBytes(plan.cfrBytes)} · `}
            {t('Est. CIR', 'CIR 约')} {formatCsiBytes(plan.estimatedCirBytes)}</p>
          <p className="text-slate-600">{t('CIR estimated from prior path count. Uncompressed limit',
            'CIR 按原路径数估算，未压缩总量上限')} {formatCsiBytes(plan.byteLimit)}</p>
          {plan.count > plan.estimatedLimit ? <div role="alert" className="grid gap-1 text-amber-800">
            <span>{plan.count > plan.limit
              ? t('Over budget. Shorten the window or increase spacing.', '超出预算，请缩短区间或增大间隔。')
              : t('The estimated total exceeds the size limit. The solve may fail.', '预计总量超限，求解可能失败。')}</span>
            {plan.fitRadius && <button id="btn-fit-refinement" className={quiet} type="button" disabled={disabled}
              onClick={() => setRadius(String(plan.fitRadius))}>
              {t('Shorten window', '按估算缩短至')} ±{plan.fitRadius} s
            </button>}
          </div> : !plan.request && <p role="alert" className="text-amber-800">
            {t('No new samples. Reduce the interval.', '没有新增样点，请减小间隔。')}
          </p>}
          {ttt > 0 && plan.maxIntervalMs > ttt + 1e-9 && <p className="text-amber-800">
            {t('The longest gap still exceeds TTT.', '最大间隔仍超过 TTT。')}
          </p>}
        </div> : <p role="alert" className="text-amber-800">
          {t('Enter at least 0.001 s per side and 1 ms spacing.', '前后范围至少 0.001 s，间隔至少 1 ms。')}
        </p>}
        {run.handover && <p>{t(
          `Uses the recorded TTT (${ttt} ms). A3 starts fresh here. Trial settings and prior timers are excluded.`,
          `沿用原运行 TTT（${ttt} ms）。A3 从区间首点重新初始化，不继承试算设置和已有计时。`)}</p>}
        <button id="btn-run-refinement" type="button" disabled={disabled || !valid || !plan?.request}
          className="btn-signal flex w-full cursor-pointer items-center justify-center gap-1.5 px-2 py-2 text-xs disabled:cursor-not-allowed disabled:opacity-60"
          onClick={() => { if (valid && plan.request) { pause(); onRefine(plan.request); } }}>
          <Focus size={13} aria-hidden="true" />{t('Retrace and save as new run', '重新追踪并另存为新运行')}
        </button>
      </div>
    </details>
  );
}
