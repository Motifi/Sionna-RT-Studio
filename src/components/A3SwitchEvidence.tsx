import { useState } from 'react';
import type { HandoverWindow } from '../api';
import { useI18n } from '../i18n';
import { negligibleMs, windowChanges, type WindowChange } from '../lib/handoverWindow';

interface EvidenceProps {
  data: HandoverWindow;
  name: (id: string | null) => string;
  seek: (index: number, txId?: string) => void;
}

type T = ReturnType<typeof useI18n>['t'];
const magnitude = (value: number) => Math.abs(value) < 0.0005 ? '<0.001' : Math.abs(value).toFixed(3);
const signed = (value: number | null) => value === null ? '—' : negligibleMs(value) ? '0'
  : (value < 0 ? '−' : '+') + magnitude(value);

function verdict(row: WindowChange, data: HandoverWindow, name: EvidenceProps['name'], t: T) {
  switch (row.kind) {
    case 'grid': return t(
      'Here the denser grid reproduces the shift. Changing initialization alone leaves the switch time unchanged.',
      '这个窗口内，加密采样复现了时差。只改变初始化，切换时刻不变。');
    case 'initial': return t(
      'Here the shift is reproduced by resetting at the window start. Grid density does not change the switch time.',
      '这个窗口内，首点重新初始化复现了时差。只改变采样密度，切换时刻不变。');
    case 'both': return t('Both sampling and initialization shift this switch.', '采样密度和初始化均影响了这次切换。');
    case 'mixed': return t(
      'The sampling effect depends on initialization. No single cause can explain this comparison.',
      '加密采样的影响随初始化方式而变，不能归为单一原因。');
    case 'residual': return t(
      'The sparse replay differs from the full route. Boundary samples or RSS may also contribute.',
      '稀疏重放与全程时刻仍有差异，还可能受窗口端点或 RSS 差异影响。');
    case 'equal': return t('All four controls and the original route agree on this switch time.', '四组对照与全程的切换时刻一致。');
    case 'unpaired': {
      if (row.denseHistory.count === 1 && !data.local.events.length && data.local.firstTxId === row.to) {
        return t(`After reset the first sample is already served by ${name(row.to)}. Only the replay with prior history shows this switch on the dense grid.`,
          `重置后首点已由 ${name(row.to)} 服务。加密采样下，仅重放窗前状态时观察到这次切换。`);
      }
      return t('A switch is absent or repeated in at least one replay. Only unique same-direction switches can be timed.',
        '至少一组没有这个方向的切换，或出现多次。只比较同一方向各出现一次的事件，无法配对处显示 —。');
    }
  }
}

function TimerDetails({ row, ttt }: { row: WindowChange; ttt: number }) {
  const { t } = useI18n();
  const a = row.full.single, b = row.local.single;
  if (!a || !b) return null;
  if (ttt === 0) return <p className="text-slate-600">{t(
    'With TTT = 0 the first qualifying sample triggers immediately.', 'TTT 为 0，首次满足条件的样点立即触发。')}</p>;
  const rows = [
    [t('First qualifies (s)', '本次首次满足 (s)'), a.firstQualifiedS, b.firstQualifiedS],
    [t('Counted from (s)', '计时起点 (s)'), a.creditedFromS, b.creditedFromS],
    [t('Previous dwell (ms)', '上点累计 (ms)'), a.previousMs, b.previousMs],
    [t('Final gap (ms)', '末段间隔 (ms)'), a.elapsedMs - a.previousMs, b.elapsedMs - b.previousMs],
    [t('Trigger dwell (ms)', '触发时累计 (ms)'), a.elapsedMs, b.elapsedMs],
    [t('Beyond TTT (ms)', '超出 TTT (ms)'), Math.max(0, a.elapsedMs - ttt), Math.max(0, b.elapsedMs - ttt)],
  ] as const;
  return <details id="window-timing">
    <summary className="cursor-pointer font-semibold text-[var(--accent-deep)]">{t('How the timer reaches TTT', '核对触发计时')}</summary>
    <p className="my-1 text-slate-600">{t(
      'A3 v3 starts each candidate at zero on first qualification. Switching occurs at the first qualifying sample reaching TTT.',
      'A3 v3 从各候选首次满足条件的样点起计，初值为零。连续满足且累计首次达到 TTT 时触发切换。')}</p>
    <table className="w-full table-fixed text-right">
      <thead><tr><th className="w-[40%] text-left">TTT {ttt} ms</th><th>{t('Full', '全程')}</th><th>{t('Local', '局部')}</th></tr></thead>
      <tbody>{rows.map(([label, x, y]) => <tr key={label} className="border-t border-[var(--line)]">
        <th scope="row" className="py-1 text-left font-normal">{label}</th>
        <td className="readout">{x.toFixed(3)}</td><td className="readout">{y.toFixed(3)}</td>
      </tr>)}</tbody>
    </table>
    <p className="mt-1 rounded bg-slate-50 p-1.5">
      {t('Local minus full', '局部减全程')} · {t('Start shift', '起点变化')} {signed(row.creditedShift)} ms
      {' · '}{t('Excess shift', '超时量变化')} {signed(row.overrunShift)} ms
      {' · '}{t('Total', '合计')} {signed(row.observed)} ms
      <span className="block text-slate-600">{t('Deltas use unrounded times. Values are displayed to three decimal places.',
        '时差均用未舍入数据计算，显示值保留三位小数。')}</span>
    </p>
  </details>;
}

function Controls({ row, data, name }: Pick<EvidenceProps, 'data' | 'name'> & { row: WindowChange }) {
  const { t } = useI18n();
  const { denseHistory, sparseHistory, local, sparseReset, prefixCount } = data;
  const ends = sparseHistory.count - data.shared.length;
  const time = ({ count, single }: WindowChange['full']) => single ? single.timeS.toFixed(3)
    : count ? t(`${count} switches`, `${count} 次`) : t('No switch', '无切换');
  return <div id="window-controls" className="grid min-w-0 gap-1.5">
    <strong>{t('Fixed local RSS · switch time (s)', '固定局部 RSS · 切换时刻 (s)')}</strong>
    <table className="w-full table-fixed text-right">
      <thead><tr className="bg-slate-100"><th className="w-[36%] p-1 text-left">{t('Initialization', '初始化')}</th>
        <th>{t('Sparse', '稀疏')} {sparseHistory.count}</th><th>{t('Dense', '加密')} {local.count}</th>
      </tr></thead>
      <tbody>
        {([[t('Prior history', '重放窗前'), row.sparseHistory, row.denseHistory],
          [t('Reset', '首点重置'), row.sparseReset, row.local]] as const).map(([label, left, right]) =>
          <tr key={label} className="border-b border-[var(--line)]">
            <th scope="row" className="py-1 text-left font-normal">{label}</th>
            <td className="readout">{time(left)}</td><td className="readout">{time(right)}</td>
          </tr>)}
        <tr><th scope="row" className="pt-1 text-left font-normal">{t('Reset − prior (ms)', '重置−重放 (ms)')}</th>
          <td className="readout">{signed(row.initSparse)}</td><td className="readout">{signed(row.initDense)}</td></tr>
      </tbody>
    </table>
    <p>{t('Dense − sparse', '加密−稀疏')} (ms) · {t('Prior', '重放')} {signed(row.gridHistory)}
      {' · '}{t('Reset', '重置')} {signed(row.gridReset)}</p>
    <p className="text-slate-600">{t(
      `Sparse keeps ${data.shared.length} matched points plus ${ends} extra endpoints. Dense uses all local samples. The ${prefixCount} earlier full-route samples restore state only and are excluded from scores. Reset picks the strongest reachable AP with a fresh timer.`,
      `稀疏保留 ${data.shared.length} 个共同点，另加 ${ends} 个端点。加密用全部局部样点。窗前 ${prefixCount} 个全程样点仅用于恢复状态，不计入分母。重置时从首点最强可达 AP 重新计时。`)}</p>
    <div className="text-slate-600">
      {sparseHistory.firstTxId === denseHistory.firstTxId && sparseReset.firstTxId === local.firstTxId
        ? <p>{t('First serving AP', '首点服务 AP')} · {t('Prior', '重放')} {name(denseHistory.firstTxId)}
          {' · '}{t('Reset', '重置')} {name(local.firstTxId)}</p>
        : <p>{t('First AP (sparse / dense)', '首点 AP（稀疏 / 加密）')} · {t('Prior', '重放')} {name(sparseHistory.firstTxId)} / {name(denseHistory.firstTxId)}
          {' · '}{t('Reset', '重置')} {name(sparseReset.firstTxId)} / {name(local.firstTxId)}</p>}
      <p>{t('Sparse with history − full', '稀疏重放−全程')} {signed(row.residual)} ms</p>
      {row.residual !== null && !negligibleMs(row.residual) && <p>{t(
        'This difference includes any change in endpoint placement and RSS.', '这一差值包含端点和 RSS 变化的影响。')}</p>}
      {row.interaction !== null && !negligibleMs(row.interaction) && <p>{t(
        'Change in the grid effect after reset', '重置后加密效应的变化')} {signed(row.interaction)} ms</p>}
    </div>
  </div>;
}

export function A3SwitchEvidence({ data, name, seek }: EvidenceProps) {
  const { t } = useI18n();
  const [choice, setChoice] = useState(0);
  const changes = windowChanges(data);
  const row = changes[choice] ?? changes[0];
  if (!row) return <div id="window-switches" className="border-t border-[var(--line)] pt-2">
    <p id="window-verdict">{t('No handover in the window on either run or in any control. No time difference to report.',
      '窗口内全程、局部及各组对照均未观察到切换，无法计算时差。')}</p>
    <p>{t('First serving AP', '首点服务 AP')} · {t('Prior', '重放')} {name(data.denseHistory.firstTxId)}
      {' · '}{t('Reset', '重置')} {name(data.local.firstTxId)}</p>
  </div>;
  const pair = (r: WindowChange) => `${name(r.from)} → ${name(r.to)}`;
  const event = ({ count, single }: WindowChange['full']) => single ? `#${single.stepIndex + 1} · ${single.timeS.toFixed(3)} s`
    : count ? t(`${count} switches`, `${count} 次切换`) : t('No switch', '无切换');
  const { observed, full, local } = row;
  const anchor = data.shared.find(p => p.parentIndex === full.single?.stepIndex);
  const added = local.single && !data.shared.some(p => p.localIndex === local.single?.stepIndex);
  const amount = observed !== null ? magnitude(observed) + ' ms' : '';
  return <div id="window-switches" className="grid min-w-0 gap-2 border-t border-[var(--line)] pt-2">
    {changes.length > 1 ? <select aria-label={t('Switch direction', '切换方向')} value={choice}
      className="w-full min-w-0 rounded border border-[var(--line)] bg-white p-1.5"
      onChange={e => setChoice(Number(e.target.value))}>
      {changes.map((r, i) => <option value={i} key={i}>{pair(r)}</option>)}
    </select> : <strong className="text-xs text-slate-900">{pair(row)}</strong>}
    <div className="rounded-md bg-slate-50 p-2">
      <div className="flex flex-wrap items-baseline justify-between gap-x-1">
        <span>{t('Full', '全程')} <span className="readout">{event(full)}</span></span>
        <span>{t('Local', '局部')} {local.single ? <button id="window-local-event" type="button"
          className="readout cursor-pointer text-[var(--accent-deep)] underline"
          onClick={() => seek(local.single!.stepIndex, row.to)}>{event(local)}</button> : event(local)}</span>
      </div>
      {observed !== null && <p id="window-time-delta" className="mt-1 font-semibold text-slate-900">
        {negligibleMs(observed) ? t('Same observed time', '观察到的时刻相同') : observed < 0
          ? t(`Local is ${amount} earlier`, `局部提前 ${amount}`) : t(`Local is ${amount} later`, `局部推迟 ${amount}`)}
      </p>}
      <p id="window-verdict" className="mt-0.5">{verdict(row, data, name, t)}</p>
      {anchor && local.single && anchor.localIndex !== local.single.stepIndex && <p className="mt-1">
        <button id="window-local-anchor" type="button" className="cursor-pointer text-[var(--accent-deep)] underline"
          onClick={() => seek(anchor.localIndex, data.local.serving[anchor.localIndex].txId ?? undefined)}>
          {t(`Full #${anchor.parentIndex + 1} matches local #${anchor.localIndex + 1}`,
            `全程 #${anchor.parentIndex + 1} 对应局部 #${anchor.localIndex + 1}`)}
        </button>
        {added && t(`. The local switch occurred at added sample #${local.single.stepIndex + 1}`,
          `，局部切换发生在新增样点 #${local.single.stepIndex + 1}`)}{t('.', '。')}
      </p>}
    </div>
    <Controls {...{ row, data, name }} />
    <TimerDetails row={row} ttt={data.policy.timeToTriggerMs} />
    <p className="text-slate-600">{t(
      'Only stored measurements are used. The timer starts at first qualification. Times are sampled on the full clock, not continuous estimates.',
      '复用测量，无需重追踪。从首次满足条件的样点开始计时。仅在全程时间轴的采样时刻判定，无法确定连续时间下的真实切换时刻。')}</p>
  </div>;
}
