import { useEffect, useMemo, useRef, useState } from 'react';
import { Download } from 'lucide-react';
import { inspectCsiLink, type CsiLinkPreview, type CsiRun, type CsiSelection } from '../api';
import { useI18n, type LocalizedText } from '../i18n';
import { pathIdentity, pathProfile, pathProfileCsv, type ProfileRow } from '../lib/pathProfile';
import type { InteractionKind, PropagationPath } from '../types';
import { downloadFile } from './downloadFile';
import { PowerDelayChart } from './PowerDelayChart';

const interactions: Record<InteractionKind, LocalizedText> = {
  specular: ['Specular', '镜面反射'], diffuse: ['Diffuse', '散射'], diffraction: ['Diffraction', '绕射'],
  refraction: ['Refraction', '折射'], other: ['Other', '其他'],
};
const pathTypes: Record<PropagationPath['type'], LocalizedText> = {
  LOS: ['LOS', '直射'], Reflection: ['Reflection', '反射'], Diffraction: ['Diffraction', '绕射'], NLOS: ['NLOS', '非直射'],
};
const fixed = (value?: number | null, unit = '', digits = 2) =>
  value != null && Number.isFinite(value) ? value.toFixed(digits) + unit : '—';
const selectClass = 'min-w-0 rounded border border-[var(--line)] bg-white px-1.5 py-1';
const perPage = 50;

interface Props {
  link: CsiLinkPreview;
  run: CsiRun;
  selection: CsiSelection;
  focused: ProfileRow | null;
  onFocus: (row: ProfileRow | null) => void;
  pause: () => void;
}

function PathDetails({ row }: { row: ProfileRow }) {
  const { path, excessNs } = row;
  const { t } = useI18n();
  const angles = (az?: number | null, el?: number | null) => fixed(az, '°', 1) + ' / ' + fixed(el, '°', 1);
  return (
    <div id="csi-path-details" className="grid gap-1 rounded bg-slate-50 p-2 text-[11px]">
      <div className="flex flex-wrap justify-between gap-1 text-slate-800">
        <strong>{t(...pathIdentity(row))} · {t(...pathTypes[path.type])}</strong>
        <span className="readout">{fixed(path.receivedPowerDbm, ' dBm')}</span>
      </div>
      {!!path.interactionKinds?.length && <p>{path.interactionKinds.map(k => t(...(interactions[k] ?? interactions.other))).join(' → ')}</p>}
      {[
        [t('Length / path loss', '路径长度 / 损耗'), fixed(path.distance, ' m') + ' / ' + fixed(path.pathLossDb, ' dB')],
        [t('Absolute / excess (ns)', '绝对 / 超额时延 (ns)'), fixed(path.delayNs, '', 3) + ' / ' + fixed(excessNs, '', 3)],
        [t('Doppler', '多普勒频移'), fixed(path.dopplerHz, ' Hz')],
        [t('Departure · az / el', '出发方位角 / 仰角'), angles(path.aodAzimuthDeg, path.aodElevationDeg)],
        [t('Arrival · az / el', '到达方位角 / 仰角'), angles(path.aoaAzimuthDeg, path.aoaElevationDeg)],
      ].map(([label, value]) => <p key={label} className="flex flex-wrap justify-between gap-1">
        <span>{label}</span><span className="readout">{value}</span>
      </p>)}
      {!(path.points?.length >= 2) && <p>{t('Ray geometry unavailable.', '缺少射线几何数据。')}</p>}
    </div>
  );
}

export function CsiPathInspector({ link, run, selection, focused, onFocus, pause }: Props) {
  const { t } = useI18n();
  const [request, setRequest] = useState(0);
  const [expanded, setExpanded] = useState<CsiLinkPreview | null>(null);
  const [error, setError] = useState('');
  const [order, setOrder] = useState('delay');
  const [excess, setExcess] = useState(false);
  const [page, setPage] = useState(0);
  const loading = request > 0 && !expanded && !error;
  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    inspectCsiLink(run.runId, selection, run.projectId, { allPaths: true, signal: controller.signal }).then(
      result => { if (!controller.signal.aborted) setExpanded(result); },
      reason => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : String(reason)); },
    );
    return () => controller.abort();
  }, [request, run.runId, run.projectId, selection]);

  const profile = useMemo(() => pathProfile(expanded ?? link), [expanded, link]);
  const { total, rows, truncated, firstNs, rmsNs, byDelay, byPower } = profile;
  const sorted = order === 'delay' ? byDelay : byPower;
  const selected = focused ? rows.find(row => row.path.id === focused.path.id) : undefined;
  const table = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (selected) setPage(Math.floor(sorted.indexOf(selected) / perPage));
  }, [selected, sorted]);
  useEffect(() => {
    // Keep the selected row visible without moving the outer results pane.
    const box = table.current;
    if (!box) return;
    const active = box.querySelector<HTMLButtonElement>('[aria-pressed="true"]');
    if (!active) { box.scrollTop = 0; return; }
    const top = active.offsetTop - box.scrollTop;
    if (top < (box.firstElementChild?.clientHeight ?? 0) || top + active.clientHeight > box.clientHeight) {
      box.scrollTop = active.offsetTop - (box.clientHeight - active.clientHeight) / 2;
    }
  }, [selected, page, sorted]);
  const pick = (row: ProfileRow) => {
    pause();
    onFocus(row === selected ? null : row);
    setPage(Math.floor(sorted.indexOf(row) / perPage));
  };
  if (!total) return <p className="mt-2 text-xs text-slate-600">
    {t('No resolved paths at this sample. There is no delay profile.', '该样点没有可解析路径，暂无功率时延谱。')}
  </p>;
  return (
    <div className="mt-2 grid min-w-0 gap-2 text-[11px] text-slate-700">
      <div className="flex flex-wrap justify-between gap-1">
        <span>{t('Full-link first arrival', '全量首径')} <b className="readout">{fixed(firstNs, ' ns')}</b></span>
        <span>{t('RMS spread', 'RMS 时延扩展')} <b className="readout">{fixed(rmsNs, ' ns')}</b></span>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-1">
        <span>{t('Listed paths', '已列路径')} <b id="csi-path-count" className="readout">{rows.length} / {total}</b></span>
        {truncated && link.morePathsAvailable && !expanded && <button type="button" id="btn-csi-all-paths"
          disabled={loading} className="btn-quiet cursor-pointer px-2 py-1 disabled:opacity-60"
          onClick={() => { pause(); setError(''); setRequest(n => n + 1); }}>
          {loading ? t('Loading…', '读取中…') : error ? t('Retry', '重试') : t('Load all paths', '读取全部路径')}
        </button>}
      </div>
      {error && <p role="alert" className="break-words text-red-700">{error}</p>}
      {truncated && <p className="text-amber-800">{link.morePathsAvailable && !expanded
        ? t('The chart, list and CSV currently include only the strongest paths.', '图表、列表和 CSV 当前仅含最强的部分路径。')
        : t('This archive only retains the strongest paths. Link statistics cover all paths.', '该归档仅保留最强的部分路径，链路统计来自全部路径。')}</p>}
      {!!rows.length && <>
        <div className="flex flex-wrap items-center justify-between gap-1">
          <select id="csi-delay-reference" className={selectClass} aria-label={t('Delay reference', '时延基准')}
            value={excess ? 'excess' : 'absolute'} onChange={e => setExcess(e.target.value === 'excess')}>
            <option value="absolute">{t('Absolute delay', '绝对时延')}</option>
            <option value="excess" disabled={firstNs === null}>{t('Relative to first arrival', '相对首径')}</option>
          </select>
          <button type="button" id="btn-csi-paths-csv" disabled={loading}
            className="btn-quiet flex cursor-pointer items-center gap-1 px-2 py-1 disabled:opacity-60"
            onClick={() => downloadFile(pathProfileCsv(profile, run.runId, selection, run.timeSeconds[selection.sampleIndex]),
              `paths_${run.runId.slice(0, 8)}_ap${run.txIds.indexOf(selection.txId) + 1}_ue${run.rxIds.indexOf(selection.rxId) + 1}_${selection.sampleIndex}${truncated ? '_partial' : ''}.csv`,
              'text/csv;charset=utf-8')}>
            <Download size={12} aria-hidden="true" />{truncated ? t('Partial CSV', '部分路径 CSV') : t('Path CSV', '路径 CSV')}
          </button>
        </div>
        <PowerDelayChart profile={profile} selected={selected} excess={excess} onPick={pick} />
        {selected && <PathDetails row={selected} />}
        <div className="flex flex-wrap items-center justify-between gap-1">
          <select id="select-csi-path-order" className={selectClass} value={order} aria-label={t('Sort paths', '路径排序')}
            onChange={event => { setOrder(event.target.value); if (!selected) setPage(0); }}>
            <option value="delay">{t('Earliest first', '时延从小到大')}</option>
            <option value="power">{t('Strongest first', '功率从大到小')}</option>
          </select>
          {selected && <button className="cursor-pointer text-[var(--accent-deep)] underline" type="button"
            onClick={() => onFocus(null)}>{t('Restore preview', '恢复射线预览')}</button>}
        </div>
        <p id="csi-path-identity" className="leading-relaxed text-slate-600">
          {t('#1 is strongest. Sorting keeps power ranks. Solver IDs apply only to this run, sample and link.',
            '#1 功率最强，换排序后排名不变。求解器 ID 仅在本次运行的当前样点和链路内有效。')}
        </p>
        <div ref={table} className="relative max-h-48 overflow-y-auto rounded border border-[var(--line)]">
          <div className="sticky top-0 grid grid-cols-[3rem_1fr_3.7rem_3.7rem] gap-1 bg-slate-100 px-2 py-1 text-right font-semibold">
            <span className="text-left">{t('Rank', '功率序')}</span><span className="text-left">{t('Type / ID', '类型 / ID')}</span>
            <span>dBm</span><span>{excess ? 'Δ ns' : 'ns'}</span>
          </div>
          {sorted.slice(page * perPage, (page + 1) * perPage).map(row => <button key={row.path.id}
            data-profile-row={row.index} data-power-rank={row.powerRank} type="button" aria-pressed={row === selected}
            title={t(...pathIdentity(row))}
            className="grid w-full cursor-pointer grid-cols-[3rem_1fr_3.7rem_3.7rem] items-center gap-1 border-t border-[var(--line)] px-2 py-1 text-right hover:bg-slate-50 aria-pressed:bg-orange-50 aria-pressed:font-bold"
            onClick={() => pick(row)}>
            <span className="readout text-left">#{row.powerRank}</span>
            <span className="min-w-0 text-left">{t(...pathTypes[row.path.type])}
              <span className="readout block break-all text-[10px] text-slate-600">{row.path.id}</span>
            </span>
            <span className="readout">{fixed(row.path.receivedPowerDbm)}</span>
            <span className="readout">{fixed(excess ? row.excessNs : row.path.delayNs)}</span>
          </button>)}
        </div>
        {rows.length > perPage && <div className="flex justify-between gap-2">
          <button type="button" disabled={!page} onClick={() => setPage(page - 1)} className="cursor-pointer disabled:opacity-50">{t('Previous', '上一页')}</button>
          <span>{page + 1} / {Math.ceil(rows.length / perPage)}</span>
          <button type="button" disabled={(page + 1) * perPage >= rows.length} onClick={() => setPage(page + 1)} className="cursor-pointer disabled:opacity-50">{t('Next', '下一页')}</button>
        </div>}
      </>}
    </div>
  );
}
