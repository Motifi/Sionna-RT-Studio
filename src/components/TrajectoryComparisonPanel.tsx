import { useMemo } from 'react';
import { Download, LocateFixed } from 'lucide-react';
import { useI18n, type LocalizedText } from '../i18n';
import { compareTrajectories, trajectoryComparisonCsv, type TrajectoryComparison, type TrajectoryMismatch } from '../lib/trajectoryComparison';
import type { TrajectoryTrace } from '../lib/trajectoryDiagnostics';
import { downloadFile } from './downloadFile';

const mismatchText: Record<TrajectoryMismatch['reason'], LocalizedText> = {
  same_run: ['Choose another saved trajectory or run a new deployment for B.', '选择另一次历史轨迹，或调整部署并重新运行作为 B。'],
  project: ['Different projects', '不属于同一项目'],
  ue: ['Different UE IDs', 'UE 标识不同'],
  context: ['Missing comparison settings in this archive', '归档缺少对比所需的设置'],
  anchor: ['Different ENU origins or elevation references', 'ENU 原点或高程基准不同'],
  frequency: ['Different carrier frequencies', '载频不同'],
  scene: ['Different solver scenes or materials', '求解场景或材料不同'],
  array: ['Different UE arrays', 'UE 阵列不同'],
  solver: ['Different tracing or antenna settings', '追踪或天线设置不同'],
  length: ['Different sample counts', '样点数量不同'],
  time: ['Sample times differ by more than 1 µs', '采样时刻相差超过 1 µs'],
  position: ['3D positions differ by more than 1 mm', '三维位置相差超过 1 mm'],
};

interface Props {
  trace: TrajectoryTrace;
  baseline: TrajectoryTrace | null;
  onBaseline: (baseline: TrajectoryTrace | null) => void;
  threshold: number;
  index: number;
  seek: (index: number, txId?: string) => void;
}

const signed = (n: number, digits = 1) => (n > 0 ? '+' : '') + n.toFixed(digits);

function Differences({ result, index, seek }: Pick<Props, 'index' | 'seek'> & { result: TrajectoryComparison }) {
  const { t } = useI18n();
  const { a, b, before, after, common, added, lost, meanDeltaDb, passDeltaPoints, rows } = result;
  const rate = (n: number) => (100 * n / rows.length).toFixed(1) + '%';
  const label = (row: typeof rows[number]) => row.deltaDb !== null ? signed(row.deltaDb, 2) + ' dB'
    : row.state === 'added' ? t('New path', '新增有径') : row.state === 'lost' ? t('Lost path', '变为无径') : t('Both absent', '两侧无径');
  const degradations = rows.filter(row => row.state === 'lost' || (row.deltaDb !== null && row.deltaDb < 0))
    .sort((x, y) => x.state === y.state ? (x.deltaDb ?? 0) - (y.deltaDb ?? 0) : x.state === 'lost' ? -1 : 1);
  return (
    <>
      <table className="w-full text-right text-[11px]">
        <thead><tr><th className="text-left">{t('Best AP', '最强 AP')}</th><th>A</th><th>B</th><th>B − A</th></tr></thead>
        <tbody className="readout">
          <tr className="border-y border-[var(--line)]">
            <th className="py-1 text-left font-sans font-normal">{t('Pass rate', '样点达标率')}</th>
            <td>{rate(before.passed)}</td><td>{rate(after.passed)}</td>
            <td>{signed(passDeltaPoints)} {t('pp', '百分点')}</td>
          </tr>
          <tr>
            <th className="py-1 text-left font-sans font-normal">{t('No path', '无径数')}</th>
            <td>{before.missing}</td><td>{after.missing}</td><td>{signed(after.missing - before.missing, 0)}</td>
          </tr>
        </tbody>
      </table>
      <p>{t(`New paths ${added} · Lost paths ${lost}`, `新增有径 ${added} 点 · 变为无径 ${lost} 点`)}</p>
      <p>{meanDeltaDb === null ? t('No samples with paths in both runs.', '无共同有径样点。')
        : t(`Mean RSS change over ${common} common samples · ${signed(meanDeltaDb, 2)} dB`,
          `${common} 个共同有径样点 · 平均功率变化 ${signed(meanDeltaDb, 2)} dB`)}</p>
      <div id="trajectory-selected-comparison" className="grid min-w-0 gap-1 rounded bg-slate-50 px-2 py-1.5">
        <div className="flex justify-between gap-2">
          <span>{t('Selected sample', '当前样点')} {index + 1}</span>
          <strong className="readout">{label(rows[index])}</strong>
        </div>
        {[a.samples[index].best, b.samples[index].best].map((best, i) =>
          <div key={i} className="flex min-w-0 items-baseline gap-1.5">
            <strong>{i ? 'B' : 'A'}</strong>
            <span className="truncate" title={best?.txId}>{best?.txName}</span>
            <span className="readout ml-auto shrink-0">{best ? best.receivedPowerDbm.toFixed(2) + ' dBm' : t('No path', '无径')}</span>
          </div>)}
      </div>
      {degradations.length > 0 && <details>
        <summary className="cursor-pointer font-semibold">
          {t(`Degraded samples · ${degradations.length}`, `退化样点 · ${degradations.length} 个`)}
          {result.worstDrop && <span className="ml-1 readout">{label(result.worstDrop)}</span>}
        </summary>
        <div className="mt-1 grid max-h-28 gap-1 overflow-y-auto">
          {degradations.map(row => {
            const point = b.samples[row.index];
            return <button key={row.index} type="button" onClick={() => seek(row.index, point.best?.txId)}
              className="btn-quiet flex cursor-pointer items-center gap-1.5 px-2 py-1 text-left">
              <LocateFixed size={12} aria-hidden="true" />#{row.index + 1} · {point.timeS.toFixed(2)} s
              <span className="readout ml-auto text-red-700">{label(row)}</span>
            </button>;
          })}
        </div>
      </details>}
      <button type="button" id="trajectory-comparison-csv"
        className="btn-quiet flex cursor-pointer items-center justify-center gap-1.5 px-2 py-1.5"
        onClick={() => downloadFile(trajectoryComparisonCsv(result),
          `trajectory_${a.runId.slice(0, 8)}_${b.runId.slice(0, 8)}.csv`, 'text/csv;charset=utf-8')}>
        <Download size={13} aria-hidden="true" />{t('Download B − A CSV', '下载轨迹对比 CSV')}
      </button>
    </>
  );
}

export function TrajectoryComparisonPanel({ trace, baseline, onBaseline, threshold, index, seek }: Props) {
  const { t } = useI18n();
  const result = useMemo(() => baseline && compareTrajectories(baseline, trace, threshold), [baseline, trace, threshold]);
  const pinned = baseline?.runId === trace.runId;
  return (
    <details id="trajectory-comparison" className="border-t border-[var(--line)] pt-2.5">
      <summary className="cursor-pointer font-semibold text-slate-800">
        {t('Compare deployments', '部署对比')}
        <span className="ml-2 readout text-[11px] font-normal text-slate-600">{baseline ? 'A · ' + baseline.runId.slice(0, 8) : 'A / B'}</span>
      </summary>
      <div className="mt-2 grid min-w-0 gap-2 text-[11px]">
        <div className="flex flex-wrap items-center gap-2">
          <span className="readout mr-auto">{pinned ? 'A' : 'B'} · {trace.runId.slice(0, 8)}</span>
          {!pinned && <button type="button" id="btn-set-trajectory-a" onClick={() => onBaseline(trace)}
            className="btn-quiet cursor-pointer px-2 py-1">
            {baseline ? t('Replace A', '替换 A') : t('Set as A', '设为 A')}
          </button>}
          {baseline && <button type="button" id="btn-clear-trajectory-a" className="cursor-pointer text-slate-700 underline"
            onClick={() => onBaseline(null)}>{t('Clear A', '清除 A')}</button>}
        </div>
        {!result ? <p className="leading-relaxed text-slate-600">
          {t('Pin this run, then change APs and rerun the same UE route or choose a saved run. Both use the RSS threshold above.',
            '将本次结果设为 A。调整 AP 后重跑相同的 UE 轨迹，或打开另一条历史运行作为 B。两次使用上方同一门限。')}
        </p> : 'reason' in result ? <p id="trajectory-mismatch" role="status" className={pinned ? 'text-slate-600' : 'text-amber-800'}>
          {result.index != null && t(`Sample ${result.index + 1} · `, `样点 ${result.index + 1} · `)}
          {t(...mismatchText[result.reason])}
        </p> : <Differences result={result} index={index} seek={seek} />}
      </div>
    </details>
  );
}
