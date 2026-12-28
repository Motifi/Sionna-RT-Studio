import { useMemo } from 'react';
import { Download, LocateFixed } from 'lucide-react';
import type { HandoverAnalysis, HandoverConfig } from '../api';
import { useI18n } from '../i18n';
import { assessTrajectory, servingLink, trajectoryCsv, type TrajectoryTrace } from '../lib/trajectoryDiagnostics';
import { NumberField } from './NumberField';
import { TrajectoryChart } from './TrajectoryChart';
import { TrajectoryComparisonPanel } from './TrajectoryComparisonPanel';
import { TrajectoryHandover, useHandoverTrial } from './TrajectoryHandover';
import { downloadFile } from './downloadFile';

interface Props {
  trace: TrajectoryTrace;
  index: number;
  txId: string;
  seek: (index: number, txId?: string) => void;
  threshold: number;
  setThreshold: (value: number) => void;
  baseline: TrajectoryTrace | null;
  onBaseline: (baseline: TrajectoryTrace | null) => void;
  draft: HandoverConfig | null;
  parentDraft?: HandoverConfig;
  onEditDraft: (draft: HandoverConfig | null) => void;
}

export function TrajectoryDiagnostics({
  trace, index, txId, seek, threshold, setThreshold, baseline, onBaseline, draft, parentDraft, onEditDraft,
}: Props) {
  const { t } = useI18n();
  const experiment = useHandoverTrial(trace, draft, onEditDraft, parentDraft);
  const { trial, error } = experiment;
  const exportBlocked = !!draft && !trial;
  const { samples, handover } = trace;
  const current = samples[index];
  const stats = useMemo(() => assessTrajectory(trace, threshold), [trace, threshold]);
  const { passed, missing, weak, worst, gaps } = stats;
  const linkSummary = (label: string, analysis?: HandoverAnalysis) => {
    const link = analysis ? servingLink(current, analysis) : current.best;
    const id = analysis ? analysis.servingTxIds[index] : link?.txId;
    const name = id && (trace.txNames[trace.txIds.indexOf(id)] ?? id);
    return <div id={!analysis ? 'trajectory-best' : analysis === trial ? 'trajectory-trial-serving' : 'trajectory-serving'}
      className="flex min-w-0 items-baseline gap-2">
      <span className="shrink-0 text-slate-600">{label}</span>
      {id && <button type="button" className="min-w-0 cursor-pointer truncate font-semibold text-[var(--accent-deep)] hover:underline"
        onClick={() => seek(index, id)} title={name}>{name}</button>}
      <span className="readout ml-auto shrink-0">{link ? link.receivedPowerDbm.toFixed(1) + ' dBm'
        : analysis && !id ? t('Unassociated', '未关联') : t('No path', '无径')}</span>
    </div>;
  };
  return (
    <section id="trajectory-diagnostics" aria-labelledby="trajectory-title" className="grid min-w-0 gap-2.5 text-xs text-slate-700">
      {handover && parentDraft && !experiment.matchesParent && (
        <button type="button" id="btn-use-parent-trial" onClick={experiment.applyParent} aria-controls="trajectory-a3"
          className="btn-quiet cursor-pointer px-2 py-1.5 text-xs font-semibold">
          {t('Use full-route trial', '沿用全程试算参数')} · TTT {parentDraft.timeToTriggerMs} ms
          <span className="mt-0.5 block text-[11px] font-normal text-slate-600">
            {t('Hysteresis', '迟滞')} {parentDraft.hysteresisDb} dB · {t('Ping-pong window', '乒乓窗口')} {parentDraft.pingPongWindowS ?? 1} s
          </span>
        </button>
      )}
      <div className="flex flex-wrap items-center justify-between gap-1">
        <h5 id="trajectory-title" className="font-semibold text-slate-900">{t('Route quality', '轨迹质量')}</h5>
        <button type="button" id="trajectory-csv" disabled={exportBlocked}
          title={exportBlocked ? t('Wait for the trial, retry, or restore the recorded result.', '请等待试算完成、重试或恢复原结果。') : undefined}
          className="btn-quiet flex cursor-pointer items-center gap-1.5 px-2 py-1 text-[11px] disabled:cursor-not-allowed disabled:opacity-60"
          onClick={() => downloadFile(trajectoryCsv(trace, threshold, trial),
            `trajectory_${trace.runId.slice(0, 8)}${trial ? '_trial' : ''}.csv`, 'text/csv;charset=utf-8')}>
          <Download size={13} aria-hidden="true" />{trial ? t('CSV with trial', '逐 AP CSV · 含试算')
            : exportBlocked ? error ? t('CSV · retry trial', 'CSV · 请重试') : t('CSV · updating…', 'CSV · 试算中…')
            : t('Per-AP CSV', '逐 AP 数据 CSV')}
        </button>
      </div>
      <TrajectoryChart trace={trace} index={index} txId={txId} threshold={threshold} seek={seek} trial={trial} />
      <div className="grid gap-1 rounded-md bg-slate-50 px-2.5 py-2 text-[11px]">
        <div className="mb-0.5 flex flex-wrap justify-between gap-1 border-b border-[var(--line)] pb-1.5 readout">
          <strong>{current.distanceM.toFixed(2)} m</strong>
          <span>ENU · {current.position.map(v => v.toFixed(2)).join(', ')} m</span>
        </div>
        {linkSummary(t('Best AP', '瞬时最强'))}
        {handover && linkSummary(t('A3 serving', 'A3 服务'), handover)}
        {trial && linkSummary(t('Trial serving', '试算服务'), trial)}
        {current.sumDbm !== null && <div className="flex justify-between gap-1">
          <span>{t('Noncoherent sum', '非相干功率和')}</span><span className="readout">{current.sumDbm.toFixed(1)} dBm</span>
        </div>}
      </div>
      <label className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <span className="mr-auto">{t('Best AP threshold', '最强 AP 达标门限')}</span>
        <span className="w-4 border-t border-dashed border-[#876024]" aria-hidden="true" />
        <NumberField id="trajectory-threshold" value={threshold} onChange={setThreshold} step="any" min={-300} max={100}
          className="readout w-[5.5rem] rounded border border-[var(--line)] bg-white px-2 py-1 text-right text-xs" />
        dBm
      </label>
      <div className="grid grid-cols-[1.35fr_1fr_1fr] gap-1 text-[11px]">
        {([
          [t('Samples passing', '样点达标率'), (100 * passed / samples.length).toFixed(1) + '%', '#4e6b4a', 'trajectory-passed'],
          [t('Weak', '弱覆盖'), weak, '#86682c', 'trajectory-weak'],
          [t('No path', '无径'), missing, '#a03d33', 'trajectory-missing'],
        ] as const).map(([label, value, color, id]) => <div key={id} className="border-l-2 pl-2" style={{ borderColor: color }}>
          <span className="block text-slate-600">{label}</span>
          <strong id={id} className="readout text-sm" style={{ color }}>{value}</strong>
        </div>)}
      </div>
      {worst?.best && <button type="button" id="trajectory-worst" onClick={() => seek(worst.index, worst.best?.txId)}
        className="flex cursor-pointer flex-wrap items-center gap-1 text-left text-[11px] font-semibold text-[var(--accent-deep)] hover:underline">
        <LocateFixed size={13} aria-hidden="true" />{t('Weakest resolved', '最弱有径样点')}
        <span className="readout ml-auto">{worst.best.receivedPowerDbm.toFixed(1)} dBm · {worst.timeS.toFixed(2)} s</span>
      </button>}
      {gaps.length > 0 && <details id="trajectory-gaps" className="border-t border-[var(--line)] pt-2.5">
        <summary className="cursor-pointer font-semibold text-slate-800">
          {t(`Below target · ${gaps.length} stretches`, `连续未达标区间 · ${gaps.length} 段`)}
        </summary>
        <div className="mt-2 grid max-h-36 gap-1 overflow-y-auto">
          {gaps.map(({ start, end }) => {
            const first = samples[start], last = samples[end];
            const absent = samples.slice(start, end + 1).filter(s => !s.best).length;
            return <button key={start} type="button" data-gap-start={start} onClick={() => seek(start, first.best?.txId)}
              className="btn-quiet flex cursor-pointer flex-wrap items-baseline justify-between gap-1 px-2 py-1.5 text-left text-[11px]">
              <span className="readout">#{start + 1}{end !== start && '–' + (end + 1)} · {first.timeS.toFixed(2)}
                {end !== start && '–' + last.timeS.toFixed(2)} s</span>
              <span className="text-slate-600">{t(`${absent} without paths`, `无径 ${absent} 点`)}</span>
            </button>;
          })}
        </div>
      </details>}
      {handover && <TrajectoryHandover trace={trace} original={handover} threshold={threshold}
        experiment={experiment} seek={seek} />}
      <TrajectoryComparisonPanel trace={trace} index={index} threshold={threshold} seek={seek}
        baseline={baseline} onBaseline={onBaseline} />
    </section>
  );
}
