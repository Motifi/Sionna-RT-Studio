import type { CsiLinkPreview, CsiSelection } from '../api';
import { csvRow } from './csv';

/** Absolute propagation times are independent of the exported CIR delay origin. */
export function pathProfile({ metrics, paths }: CsiLinkPreview) {
  const total = metrics.numPaths;
  const truncated = total > paths.length;
  const earliestShown = paths.reduce((n, p) => Math.min(n, p.delayNs), Infinity);
  // A legacy preview may contain only the strongest paths. The earliest
  // visible path is then only an upper bound on the actual first arrival.
  const first = metrics.firstArrivalDelayNs ?? (!truncated ? earliestShown : null);
  const firstNs = total && first != null && Number.isFinite(first) && first >= 0 && first <= earliestShown + 1e-9
    ? first : null;
  const rmsNs = total && metrics.rmsDelaySpreadValid !== false && Number.isFinite(metrics.rmsDelaySpreadNs)
    ? metrics.rmsDelaySpreadNs : null;
  const rows = paths.map((path, index) => ({
    index, path, powerRank: 0, excessNs: firstNs === null ? null : Math.max(0, path.delayNs - firstNs),
  }));
  const byDelay = [...rows].sort((a, b) => a.path.delayNs - b.path.delayNs);
  const byPower = [...rows].sort((a, b) => b.path.receivedPowerDbm - a.path.receivedPowerDbm);
  // Stable sort preserves solver order on ties. Only the derived rows are annotated.
  byPower.forEach((row, i) => { row.powerRank = i + 1; });
  return { rows, byDelay, byPower, strongest: byPower[0] ?? null, total, truncated, firstNs, rmsNs };
}

export type PathProfile = ReturnType<typeof pathProfile>;
export type ProfileRow = PathProfile['rows'][number];

export function pathIdentity({ powerRank, path }: ProfileRow) {
  return [`Power rank #${powerRank} · ID ${path.id}`, `功率排名 #${powerRank} · ID ${path.id}`] as const;
}

export function pathProfileCsv(
  profile: PathProfile, runId: string, selection: CsiSelection, timeS: number,
) {
  const { txId, rxId, sampleIndex } = selection;
  const lines = [csvRow([
    'run_id', 'sample_index', 'time_s', 'tx_id', 'rx_id', 'path_id', 'power_rank', 'total_paths', 'listed_paths',
    'type', 'order', 'distance_m', 'rss_dbm', 'path_loss_db', 'delay_ns', 'excess_delay_ns',
    'first_arrival_ns', 'rms_delay_ns', 'doppler_hz', 'aod_azimuth_deg', 'aod_elevation_deg',
    'aoa_azimuth_deg', 'aoa_elevation_deg', 'interaction_kinds', 'points_enu_m_json',
  ])];
  for (const { path, powerRank, excessNs } of profile.rows) {
    lines.push(csvRow([
      runId, sampleIndex, timeS, txId, rxId, path.id, powerRank, profile.total, profile.rows.length,
      path.type, path.order, path.distance, path.receivedPowerDbm, path.pathLossDb, path.delayNs, excessNs,
      profile.firstNs, profile.rmsNs, path.dopplerHz, path.aodAzimuthDeg, path.aodElevationDeg,
      path.aoaAzimuthDeg, path.aoaElevationDeg, path.interactionKinds?.join(' > '),
      path.points?.length ? JSON.stringify(path.points.map(({ x, y, z }) => [x, y, z])) : null,
    ]));
  }
  return lines.join('\r\n') + '\r\n';
}
