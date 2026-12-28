import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ChevronDown, GitCompareArrows } from 'lucide-react';
import { ApiRequestError, compareCsiHandoverWindow, type HandoverAnalysis, type HandoverWindow,
  type ServingReading } from '../api';
import { useI18n } from '../i18n';
import { CURRENT_A3_VERSION, pairedQuality, servingPass, verifyWindow } from '../lib/handoverWindow';
import type { TrajectoryTrace } from '../lib/trajectoryDiagnostics';
import { A3SwitchEvidence } from './A3SwitchEvidence';

interface Props {
  trace: TrajectoryTrace;
  analysis: HandoverAnalysis | null;
  threshold: number;
  seek: (index: number, txId?: string) => void;
}

type ResultProps = Pick<Props, 'seek' | 'threshold'> & {
  data: HandoverWindow;
  name: (id: string | null) => string;
};

function SharedSamples({ data, threshold, name, seek }: ResultProps) {
  const { t } = useI18n();
  const score = pairedQuality(data, threshold);
  const { total } = score;
  const cell = (reading: ServingReading) => <td className="break-words py-1 text-right">
    <span className="block">{name(reading.txId)}</span>
    {reading.txId && <span className={servingPass(reading, threshold) ? 'readout' : 'readout text-amber-800'}>
      {reading.dbm === null ? t('No path', '无径') : reading.dbm.toFixed(2)}
    </span>}
  </td>;
  return <>
    <div className="flex flex-wrap items-baseline justify-between gap-x-1">
      <strong>{t('Paired samples · A3 serving RSS', '共同样点 · A3 服务达标率')}</strong>
      <span className="readout">≥ {threshold} dBm</span>
    </div>
    <div className="grid grid-cols-2 gap-1.5">
      {([['parent', t('Full · prior history', '全程 · 延续状态'), score.parentPassed],
        ['local', t('Local · reset', '局部 · 首点重置'), score.localPassed]] as const).map(([key, label, passed]) =>
        <div id={`window-${key}-score`} key={key} className="rounded-md border border-teal-100 bg-teal-50 px-2 py-1.5 text-teal-950">
          <p>{label}</p>
          <div className="readout mt-0.5 flex flex-wrap items-baseline gap-x-2">
            <strong className="text-base leading-tight">{(100 * passed / total).toFixed(1)}%</strong>
            <span>{passed}/{total}</span>
          </div>
        </div>)}
    </div>
    <div className="space-y-1">
      <p>{t('Same serving AP', '服务 AP 一致')} <b className="readout">{score.sameAp}/{total}</b>
        {score.bothUnassociated > 0 && <> · {t('Both unassociated', '双方均未关联')} {score.bothUnassociated}/{total}</>}</p>
      <p className="text-slate-600">{t(
        'The 3D map uses the strongest AP. Here each matched time and position counts once. No association or no serving path counts as a failure.',
        '视口按最强 AP 统计。此处按 A3 服务 AP 统计，同一时刻和位置配对，每点等权。未关联或服务 AP 无径均计未达标。')}</p>
      <p className="text-slate-600">{t('Separate totals', '各自全部样点')} · {t('Full', '全程')} {score.parentOverall}/{data.full.serving.length}
        {' · '}{t('Local', '局部')} {score.localOverall}/{data.local.serving.length}
        {t('. The sample sets differ. Do not compare these rates.', '。样点范围不同，不能直接比较达标率。')}</p>
    </div>
    <details id="window-pairs">
      <summary className="cursor-pointer font-semibold text-[var(--accent-deep)]">
        {t(`Inspect ${total} pairs · dBm`, `逐点核对 ${total} 对样点 · dBm`)}
      </summary>
      <p className="my-1 text-slate-600">{t('Select a local index to inspect it. Pass/fail uses unrounded RSS.',
        '点局部编号可定位。达标按未舍入的 RSS 判定。')}</p>
      <div className="max-h-52 overflow-y-auto overscroll-contain">
        <table className="w-full table-fixed text-right">
          <thead className="sticky top-0 bg-slate-100"><tr>
            <th className="w-[23%] py-1 text-left">{t('Time', '全程')} (s)</th>
            <th>{t('Full', '全程')}</th><th>{t('Local', '局部')}</th>
            <th className="w-[18%]">{t('Local #', '局部 #')}</th>
          </tr></thead>
          <tbody>{data.shared.map(({ parentIndex, localIndex, timeS }) => {
            const reading = data.local.serving[localIndex];
            return <tr key={parentIndex} className="border-b border-[var(--line)]">
              <td className="readout break-words py-1 text-left">{timeS.toFixed(3)}<br />#{parentIndex + 1}</td>
              {cell(data.full.serving[parentIndex])}{cell(reading)}
              <td><button type="button" data-local-index={localIndex}
                className="readout w-full cursor-pointer py-2 text-right font-semibold text-[var(--accent-deep)] underline"
                aria-label={t(`Go to local sample #${localIndex + 1}`, `定位到局部样点 #${localIndex + 1}`)}
                onClick={() => seek(localIndex, reading.txId ?? undefined)}>#{localIndex + 1}</button></td>
            </tr>;
          })}</tbody>
        </table>
      </div>
    </details>
  </>;
}

function WindowReport({ trace, analysis, seek, threshold, retry }: Props & { analysis: HandoverAnalysis; retry: () => void }) {
  const { t } = useI18n();
  const [data, setData] = useState<HandoverWindow | null>(null);
  const [error, setError] = useState<number | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    compareCsiHandoverWindow(trace.projectId!, trace.runId, analysis, signal).then(report => {
      if (signal.aborted) return;
      try {
        verifyWindow(report, trace, analysis);
      } catch {
        setError(409);
        return;
      }
      setData(report);
    }).catch(reason => {
      if (!signal.aborted) setError(reason instanceof ApiRequestError ? reason.status : 0);
    });
    return () => controller.abort();
  }, [trace, analysis]);
  if (error !== null) return <div role="alert" className="rounded bg-amber-50 p-2 text-amber-900">
    {error === 404 ? t('The original full or local archive is missing.', '找不到对应的全程或局部归档。')
      : error === 409 || error === 400 ? t('The archives or settings could not be aligned. Comparison is unavailable.',
        '归档、样点或参数无法对齐，已停止对比。')
      : t('Could not load the comparison.', '暂时无法读取对比。')}{' '}
    <button type="button" id="btn-retry-a3-window" className="cursor-pointer font-semibold underline" onClick={retry}>{t('Retry', '重试')}</button>
  </div>;
  if (!data) return <p role="status">{t('Aligning saved measurements…', '正在对齐归档测量…')}</p>;
  const name = (id: string | null) => id === null ? t('Unassociated', '未关联') : trace.txNames[trace.txIds.indexOf(id)] || id;
  const { policy } = data;
  return <div id="a3-window-result" className="grid min-w-0 gap-2 break-words pt-2">
    <div className="rounded-md bg-slate-100 px-2 py-1.5">
      <div className="flex flex-wrap justify-between gap-x-2 font-semibold text-slate-900">
        <span>{t('Full clock', '全程时间')} {data.startTimeS.toFixed(3)}–{data.endTimeS.toFixed(3)} s</span>
        <span>TTT {policy.timeToTriggerMs} ms</span>
      </div>
      <p>{t('Same policy', '两侧同参')} · {t('Hysteresis', '迟滞')} {policy.hysteresisDb} dB · {t('Ping-pong', '乒乓窗口')} {policy.pingPongWindowS} s</p>
    </div>
    <SharedSamples {...{ data, threshold, name, seek }} />
    <A3SwitchEvidence data={data} name={name} seek={seek} />
  </div>;
}

export function A3WindowComparison({ trace, analysis, threshold, seek }: Props) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const panel = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    if (open) panel.current?.scrollIntoView({ block: 'start' });
  }, [open]);
  if (!trace.refinement || !trace.projectId) return null;
  const key = analysis && JSON.stringify([trace.projectId, trace.runId, analysis.hysteresisDb,
    analysis.timeToTriggerMs, analysis.pingPongWindowS, attempt]);
  return <section ref={panel} className="min-w-0 rounded-lg border border-[var(--line)] bg-white p-2 leading-relaxed">
    <button type="button" id="btn-compare-a3-window" aria-expanded={open} aria-controls="a3-window"
      className="flex w-full cursor-pointer items-center gap-1.5 text-left text-xs font-semibold text-[var(--accent-deep)]"
      onClick={() => setOpen(!open)}>
      <GitCompareArrows size={15} aria-hidden="true" className="shrink-0" />
      {t('Same-window comparison · explain A3', '同窗口对比 · 解释 A3 切换')}
      <ChevronDown size={14} aria-hidden="true" className={`ml-auto shrink-0 ${open ? 'rotate-180' : ''}`} />
    </button>
    <div key={key} id="a3-window" hidden={!open}>
      {open && (!analysis ? <p className="mt-1 text-slate-600">{t('Complete a valid trial first.', '等待本次试算成功后再对比。')}</p>
        : analysis.associationVersion !== CURRENT_A3_VERSION ? <p className="mt-1 text-amber-800">
          {t('Start a trial to replay both runs with A3 v3.', '请先试算，两侧将统一使用 A3 v3。')}</p>
        : <WindowReport {...{ trace, analysis, threshold, seek }} retry={() => setAttempt(n => n + 1)} />)}
    </div>
  </section>;
}
