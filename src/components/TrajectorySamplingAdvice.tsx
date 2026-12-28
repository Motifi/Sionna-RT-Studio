import { useI18n } from '../i18n';
import { MAX_TRAJECTORY_SAMPLES, type trajectorySampling } from '../lib/trajectory';

type Sampling = NonNullable<ReturnType<typeof trajectorySampling>>;

export function TrajectorySamplingAdvice({ sampling, temporary }: { sampling: Sampling; temporary: boolean }) {
  const { t } = useI18n();
  const { advice, requestedMs, tttMs, sampleCount, maxSamplesByLinks: limit, distanceM, durationSeconds } = sampling;
  if (!advice || !(sampling.overTarget || sampling.overTtt || sampling.exceedsLinkLimit)) return null;
  const targets = [
    { label: t('Request', '请求'), ms: requestedMs, ...advice.requested },
    ...(advice.threshold ? [{ label: 'A3 TTT', ms: tttMs, ...advice.threshold }] : []),
  ];
  return (
    <div id="trajectory-sampling-advice" className="grid gap-1.5 border-t border-[var(--line)] pt-2">
      <div className="flex flex-wrap items-center justify-between gap-1">
        <strong className="text-slate-900">{t('Full route', '全程概览')}</strong>
        <span>{t('Best possible mean', '平均间隔下限')} <b className="readout">{advice.bestMeanMs.toFixed(1)} ms</b></span>
      </div>
      <table className="w-full text-right">
        <thead><tr className="text-slate-600">
          <th className="text-left font-normal">{t('Target', '目标间隔')}</th>
          <th className="font-normal">{t('Min. points', '最少样点')}</th>
          <th className="font-normal">{t(`Max. at ${limit} pts`, `${limit} 点最多覆盖`)}</th>
        </tr></thead>
        <tbody>{targets.map(row => <tr key={row.label} className="border-t border-[var(--line)]">
          <td className="py-1 text-left">{row.label} <span className="readout">{row.ms} ms</span></td>
          <td className={`readout font-semibold ${row.points > limit ? 'text-amber-800' : ''}`}>{row.points}</td>
          <td className="readout">{distanceM === null ? `${(row.spanMs / 1000).toFixed(2)} s`
            : `${(distanceM * row.spanMs / (1000 * durationSeconds)).toFixed(2)} m`}</td>
        </tr>)}</tbody>
      </table>
      <p className="text-slate-600">{t(
        'Uniform spacing, including both ends. Turns and terrain can require more samples.',
        '按匀速等间隔估算，包含首尾。保留拐点和高程变化可能需要更多样点。')}</p>
      {sampleCount >= limit && <p className="leading-relaxed text-amber-800">{limit < MAX_TRAJECTORY_SAMPLES
        ? t(`The link budget allows ${limit} samples at this AP count. Shorten the route or increase spacing.`,
          `当前 AP 数下，链路预算最多允许 ${limit} 点。请缩短路线或增大间隔。`)
        : t('The sample and link limits are separate. Reducing the interval alone cannot add more samples here.',
          '样点和链路快照分别限额。样点已满，单独减小间隔无法增加样点。')}</p>}
      {!sampling.exceedsLinkLimit && <p className="rounded bg-teal-50 p-1.5 leading-relaxed text-teal-900">{temporary
        ? t('Shorten the route for finer sampling. Local refinement requires a saved run.',
          '可缩短路线以加密采样。局部精算需要已保存的运行。')
        : t('Trace the full route for context. Then select a sample or A3 event and open Local refinement to retrace a shorter window.',
          '先算全程看趋势。选中样点或 A3 切换事件后，展开「局部精算」可单独追踪这段路线。')}</p>}
    </div>
  );
}
