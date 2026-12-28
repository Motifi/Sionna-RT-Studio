import { useState, type MouseEvent } from 'react';
import { useI18n } from '../i18n';
import { pathIdentity, type PathProfile, type ProfileRow } from '../lib/pathProfile';

interface Props {
  profile: PathProfile;
  selected?: ProfileRow;
  excess: boolean;
  onPick: (row: ProfileRow) => void;
}

const left = 37, right = 303, top = 10, bottom = 110;

export function PowerDelayChart({ profile, selected, excess, onPick }: Props) {
  const { t } = useI18n();
  const [hover, setHover] = useState<number | null>(null);
  const { rows, byDelay, byPower } = profile;
  if (!rows.length) return null;
  const delay = (row: ProfileRow) => excess ? row.excessNs! : row.path.delayNs;
  const start = excess ? 0 : Math.floor(profile.firstNs ?? delay(byDelay[0]));
  const end = Math.max(start + 1, Math.ceil(delay(byDelay.at(-1)!)));
  const high = Math.ceil((byPower[0].path.receivedPowerDbm + 2) / 5) * 5;
  const low = Math.floor((byPower.at(-1)!.path.receivedPowerDbm - 2) / 5) * 5;
  const x = (ns: number) => left + (ns - start) / (end - start) * (right - left);
  const y = (row: ProfileRow) => top + (high - row.path.receivedPowerDbm) / (high - low) * (bottom - top);
  const closest = (event: MouseEvent<SVGSVGElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    const px = 314 * (event.clientX - bounds.left) / bounds.width;
    const py = 133 * (event.clientY - bounds.top) / bounds.height;
    if (px < left - 5 || px > right + 5 || py > bottom) return null;
    let found: ProfileRow | null = null, best = 8;
    for (const row of rows) {
      const d = Math.hypot(x(delay(row)) - px, Math.max(0, y(row) - py));
      if (d < best) {
        found = row;
        best = d;
      }
    }
    return found;
  };
  const active = (hover === null ? undefined : rows[hover]) ?? selected;
  return (
    <figure className="min-w-0">
      <figcaption className="flex flex-wrap justify-between gap-1 text-[11px] text-slate-600">
        <span>{t('Power per path (dBm)', '每径功率 (dBm)')}</span>
        <span>{excess ? t('Excess delay (ns)', '超额时延 (ns)') : t('Absolute delay (ns)', '绝对时延 (ns)')}</span>
      </figcaption>
      <svg id="csi-power-delay" role="img" aria-label={t('Power delay profile', '功率时延谱')} viewBox="0 0 314 133"
        className="block w-full cursor-crosshair select-none"
        onMouseMove={e => setHover(closest(e)?.index ?? null)} onMouseLeave={() => setHover(null)}
        onClick={e => { const row = closest(e); if (row) onPick(row); }}>
        <rect x={left} y={top} width={right - left} height={bottom - top} fill="#fcfbf8" />
        {[high, (high + low) / 2, low].map(db => {
          const h = top + (high - db) / (high - low) * (bottom - top);
          return <g key={db}>
            <line x1={left} x2={right} y1={h} y2={h} stroke="#e4e0d6" />
            <text x={left - 5} y={h + 3} fontSize="10" fill="#615e58" textAnchor="end">{db}</text>
          </g>;
        })}
        {[0, 0.25, 0.5, 0.75, 1].map(f => {
          const ns = start + f * (end - start);
          return <text key={f} x={x(ns)} y="126" fontSize="10" fill="#615e58"
            textAnchor={f === 0 ? 'start' : f === 1 ? 'end' : 'middle'}>{Number(ns.toFixed(2))}</text>;
        })}
        <path stroke="#246878" strokeWidth="1.5" fill="none" strokeLinecap="round"
          d={rows.map(row => `M${x(delay(row)).toFixed(2)} ${bottom}V${y(row).toFixed(2)}`).join('')} />
        {active && <g stroke="#c14f29">
          <line x1={x(delay(active))} x2={x(delay(active))} y1={bottom} y2={y(active)} strokeWidth="2.5" />
          <circle cx={x(delay(active))} cy={y(active)} r="3.5" fill="#fff" strokeWidth="2" />
        </g>}
      </svg>
      <p id="csi-profile-readout" className="readout min-h-4 text-[11px] text-slate-600">{active
        ? `${t(...pathIdentity(active))} · ${delay(active).toFixed(3)} ns · ${active.path.receivedPowerDbm.toFixed(2)} dBm`
        : t('Select a stem or a row to isolate one ray.', '点选谱线或下方一行，单独查看该射线。')}</p>
    </figure>
  );
}
