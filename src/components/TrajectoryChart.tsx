import { useMemo, useState, type MouseEvent } from 'react';
import type { HandoverAnalysis } from '../api';
import { useI18n } from '../i18n';
import { nearestSample, type TrajectoryTrace } from '../lib/trajectoryDiagnostics';

const palette = ['#246878', '#b45836', '#696095', '#4f7544', '#94701d', '#af496a', '#4764a7', '#297c64'];
const color = (index: number) => palette[index % palette.length];
const left = 35, right = 304, top = 10, bottom = 114;

function plot(trace: TrajectoryTrace, threshold: number) {
  const { samples } = trace;
  const powers = samples.flatMap(s => s.links.flatMap(link => link ? [link.receivedPowerDbm] : []));
  const high = Math.ceil((Math.max(threshold, ...powers) + 2) / 5) * 5;
  const low = Math.floor((Math.min(threshold, ...powers) - 2) / 5) * 5;
  const end = samples.at(-1)!.timeS;
  const x = (time: number) => left + time / end * (right - left);
  const y = (power: number) => top + (high - power) / (high - low) * (bottom - top);
  const curves = trace.txIds.map((_, i) => {
    let d = '';
    for (const sample of samples) {
      const link = sample.links[i];
      if (!link) continue;
      const point = x(sample.timeS).toFixed(2) + ' ' + y(link.receivedPowerDbm).toFixed(2);
      d += (samples[sample.index - 1]?.links[i] ? 'L' : 'M') + point;
      // Round caps make an isolated measurement visible without bridging a gap.
      if (!samples[sample.index - 1]?.links[i] && !samples[sample.index + 1]?.links[i]) d += 'l0 0';
    }
    return d;
  });
  return { x, y, high, low, end, curves, empty: !powers.length };
}

interface Props {
  trace: TrajectoryTrace;
  trial: HandoverAnalysis | null;
  index: number;
  txId: string;
  threshold: number;
  seek: (index: number, txId?: string) => void;
}

export function TrajectoryChart({ trace, trial, index, txId, threshold, seek }: Props) {
  const { t } = useI18n();
  const { x, y, high, low, end, curves, empty } = useMemo(() => plot(trace, threshold), [trace, threshold]);
  const { samples, txIds, txNames } = trace;
  const selected = samples[index];
  const [hover, setHover] = useState<{ index: number; ap: number } | null>(null);
  const active = txIds.indexOf(txId);
  const preview = hover ? samples[hover.index] : selected;
  const previewAp = hover?.ap ?? active;
  const previewLink = preview.links[previewAp];
  const locate = (event: MouseEvent<SVGSVGElement>) => {
    const svg = event.currentTarget;
    const bounds = svg.getBoundingClientRect();
    const abscissa = 314 * (event.clientX - bounds.left) / bounds.width;
    const time = (abscissa - left) / (right - left) * end;
    const sample = nearestSample(samples, time);
    const ordinate = 148 * (event.clientY - bounds.top) / bounds.height;
    const markers = ordinate <= top ? trace.handover?.events : ordinate >= bottom - 8 && ordinate <= bottom + 2 ? trial?.events : null;
    const marker = markers?.find(e => Math.abs(x(samples[e.stepIndex].timeS) - abscissa) <= 4);
    if (marker) return { index: marker.stepIndex, ap: txIds.indexOf(marker.toTxId) };
    let ap = active, distance = 10;
    sample.links.forEach((link, i) => {
      if (!link) return;
      const d = Math.abs(y(link.receivedPowerDbm) - ordinate);
      if (d < distance) {
        distance = d;
        ap = i;
      }
    });
    return { index: sample.index, ap };
  };

  return (
    <figure className="min-w-0">
      <figcaption className="flex items-center justify-between gap-2 text-[11px] text-slate-600">
        <span>{t('RSS by AP (dBm)', '各 AP 接收功率（dBm）')}</span>
        <span>{t('Time (s)', '时间（s）')}</span>
      </figcaption>
      <div className="relative">
        <svg id="trajectory-chart" viewBox="0 0 314 148" className="block w-full cursor-crosshair select-none rounded"
          role="slider" aria-label={t('Select a trajectory sample by time', '按时间选择轨迹样点')}
          aria-valuemin={1} aria-valuemax={samples.length} aria-valuenow={index + 1}
          aria-valuetext={t(`Sample ${index + 1}, ${selected.timeS.toFixed(3)} s`, `样点 ${index + 1}，${selected.timeS.toFixed(3)} 秒`)}
          tabIndex={0} onMouseMove={event => setHover(locate(event))} onMouseLeave={() => setHover(null)}
          onClick={event => { const p = locate(event); setHover(null); seek(p.index, txIds[p.ap]); }}
          onKeyDown={event => {
            const next = ({ ArrowRight: index + 1, ArrowUp: index + 1, ArrowLeft: index - 1, ArrowDown: index - 1,
              Home: 0, End: samples.length - 1 } as Record<string, number>)[event.key];
            if (next === undefined) return;
            event.preventDefault();
            setHover(null);
            seek(Math.min(samples.length - 1, Math.max(0, next)));
          }}>
          <rect x={left} y={top} width={right - left} height={bottom - top} fill="#fcfbf8" />
          {[high, (high + low) / 2, low].map(db => <g key={db}>
            <line x1={left} y1={y(db)} x2={right} y2={y(db)} stroke="#e4e0d6" />
            <text x={left - 5} y={y(db) + 3.5} fontSize="10" textAnchor="end" fill="#6b6862">{db}</text>
          </g>)}
          {[0, 0.25, 0.5, 0.75, 1].map(part => <text key={part} fontSize="10" fill="#6b6862"
            x={x(end * part)} y="142" textAnchor={part === 0 ? 'start' : part === 1 ? 'end' : 'middle'}>
            {part === 0 ? '0' : Number((end * part).toPrecision(3))}
          </text>)}
          <line x1={left} x2={right} y1={y(threshold)} y2={y(threshold)} stroke="#876024" strokeDasharray="4 3" />
          {curves.map((d, i) => <path key={txIds[i]} d={d} fill="none" stroke={color(i)} strokeLinecap="round"
            strokeLinejoin="round" strokeWidth={i === active ? 2.3 : 1.6} opacity={i === active ? 1 : txIds.length > 6 ? 0.4 : 0.85}
            strokeDasharray={i >= palette.length ? '4 2' : undefined} />)}
          {samples.map(s => <line key={s.index} x1={x(s.timeS)} x2={x(s.timeS)} y1="120" y2="126"
            stroke={!s.best ? '#a33a32' : s.best.receivedPowerDbm < threshold ? '#b17b24' : '#7ca395'} strokeWidth="2" />)}
          {trace.handover?.events.map(e => <path key={e.stepIndex} fill="#413f39" data-policy="recorded"
            d={`M${x(samples[e.stepIndex].timeS)} 10l-4 -7h8Z`} />)}
          {trial?.events.map(e => <path key={e.stepIndex} fill="#733f95" data-policy="trial"
            d={`M${x(samples[e.stepIndex].timeS)} 106l-4 8h8Z`} />)}
          {empty && <text x={(left + right) / 2} y="50" fontSize="12" textAnchor="middle" fill="#6b6862">
            {t('No resolved paths', '全程无可解析路径')}
          </text>}
          <line x1={x(selected.timeS)} x2={x(selected.timeS)} y1={top} y2="127" stroke="#2f2e2b" strokeWidth="1.2" />
          {hover && <line x1={x(preview.timeS)} x2={x(preview.timeS)} y1={top} y2={bottom} stroke="#777" strokeDasharray="2 2" />}
          {selected.links.map((link, i) => link && <circle key={link.txId} cx={x(selected.timeS)} cy={y(link.receivedPowerDbm)}
            r={i === active ? 4.2 : 3} fill={color(i)} stroke="#fff" strokeWidth="1.2" />)}
        </svg>
        {hover && <div className="pointer-events-none absolute top-1 max-w-[63%] rounded bg-slate-900/90 px-2 py-1 text-[11px] text-white"
          style={preview.timeS > end / 2 ? { left: '12%' } : { right: '3%' }}>
          <div className="truncate">{txNames[previewAp] ?? txIds[previewAp]} · {preview.timeS.toFixed(3)} s</div>
          <div className="readout">{previewLink ? previewLink.receivedPowerDbm.toFixed(2) + ' dBm' : t('No path', '无径')}</div>
        </div>}
      </div>
      {(!!trace.handover?.events.length || !!trial?.events.length) && (
        <div className="my-1 flex flex-wrap justify-end gap-x-3 text-[11px]">
          {!!trace.handover?.events.length && <span className="text-[#413f39]">▼ {t('Recorded A3', '原 A3 切换')}</span>}
          {!!trial?.events.length && <span className="text-[#733f95]">▲ {t('Trial A3', '试算切换')}</span>}
        </div>
      )}
      <div className="grid max-h-24 grid-cols-2 gap-1 overflow-y-auto">
        {txIds.map((id, i) => <button key={id} type="button" aria-pressed={id === txId}
          onClick={() => seek(index, id)} title={txNames[i] ?? id}
          className="flex min-w-0 cursor-pointer items-center gap-1.5 rounded border border-transparent px-1.5 py-1 text-[11px] hover:bg-slate-100 aria-pressed:border-[var(--line)] aria-pressed:bg-slate-50">
          <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: color(i) }} />
          <span className="truncate">{txNames[i] ?? id}</span>
          <span className="readout ml-auto font-semibold">{selected.links[i]?.receivedPowerDbm.toFixed(1) ?? '—'}</span>
        </button>)}
      </div>
    </figure>
  );
}
