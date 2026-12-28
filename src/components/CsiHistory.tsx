import { useEffect, useRef, useState } from 'react';
import { listCsiRuns, readCsiRun, type CsiHistoryEntry, type CsiHistoryRun } from '../api';
import { useI18n } from '../i18n';
import { formatCsiBytes } from '../lib/csiSize';
import { CsiIdentityError } from '../lib/csiOwnership';

export function useCsiHistory(projectId: string, online: boolean) {
  const [listing, setListing] = useState<{ projectId: string; runs: CsiHistoryEntry[]; refreshCount: number }>();
  const [listError, setListError] = useState<Error | null>(null);
  const [selectionError, setSelectionError] = useState<Error | null>(null);
  const { t } = useI18n();
  const [selected, setSelected] = useState<CsiHistoryRun>();
  const [pendingId, setPendingId] = useState('');
  const [refreshCount, setRefreshCount] = useState(0);
  const request = useRef(0);
  const refresh = () => {
    setSelectionError(null);
    setRefreshCount(count => count + 1);
  };

  useEffect(() => {
    let active = true;
    setListError(null);
    if (online) {
      listCsiRuns(projectId).then(
        runs => { if (active) setListing({ projectId, runs, refreshCount }); },
        error => { if (active) setListError(error instanceof Error ? error : new Error(String(error))); },
      );
    }
    return () => { active = false; };
  }, [online, projectId, refreshCount]);

  const close = () => {
    request.current++;
    setSelected(undefined);
    setPendingId('');
    setSelectionError(null);
  };

  // The same run can be live and archived. Any open/close action invalidates
  // an outstanding task's permission to navigate, even when the ID is unchanged.
  const trackView = () => {
    const key = request.current;
    return () => key === request.current;
  };

  const open = async (runId: string, onOpened?: () => void) => {
    if (!runId) {
      close();
      return;
    }
    const key = ++request.current;
    setSelectionError(null);
    setPendingId(runId);
    try {
      const run = await readCsiRun(projectId, runId);
      if (key === request.current) {
        setSelected(run);
        onOpened?.();
      }
    } catch (error) {
      if (key === request.current) setSelectionError(error instanceof Error ? error : new Error(String(error)));
    } finally {
      if (key === request.current) setPendingId('');
    }
  };

  const loading = online && (listing?.projectId !== projectId || listing.refreshCount !== refreshCount) && !listError;
  const problem = selectionError || listError;
  return {
    runs: listing?.projectId === projectId ? listing.runs : [],
    loading, count: online && !loading && !listError ? listing?.runs.length : undefined,
    selected, pendingId, error: problem instanceof CsiIdentityError
      ? t('History does not match the requested project or run. Check the local server address.',
        '返回的历史与所选项目或运行不符，已停止加载。请核对本机服务地址。') : problem?.message || '',
    open, close, refresh, trackView,
  };
}

export function CsiHistoryPicker({ history, id, online, returnToFailure }: {
  history: ReturnType<typeof useCsiHistory>;
  id: string;
  online: boolean;
  returnToFailure?: boolean;
}) {
  const { t, locale } = useI18n();
  const current = history.pendingId || history.selected?.run.runId || '';
  return (
    <section id={`${id}-panel`} tabIndex={-1} className="panel mb-2 grid scroll-my-2 gap-2 p-3 text-sm" aria-labelledby={`${id}-label`}>
      <div className="flex items-center justify-between gap-2">
        <label id={`${id}-label`} htmlFor={id} className="font-semibold">{t('CSI run history', 'CSI 运行历史')}</label>
        {history.selected && (
          <button type="button" id={id === 'select-csi-history' ? 'btn-close-csi-history' : undefined}
            className="btn-quiet rounded px-2 py-1 text-xs" onClick={history.close}>
            {t('Back to current project', '返回当前项目')}
          </button>
        )}
      </div>
      <select id={id} value={current} onChange={event => void history.open(event.target.value)}
        disabled={!online || history.runs.length === 0}
        className="min-w-0 rounded border border-[var(--line)] bg-white px-2 py-1.5 text-xs">
        <option value="">{t('Current project', '当前项目')}</option>
        {history.runs.map(run => (
          <option key={run.runId} value={run.runId}>
            {new Date(run.createdAtUtc).toLocaleString(locale)} · {run.mode === 'static'
              ? t('Static', '静态') : run.refinement
                ? t(`Local #${run.refinement.centerSampleIndex + 1}`, `局部精算 #${run.refinement.centerSampleIndex + 1}`)
                : t('Trajectory', '轨迹')} · {formatCsiBytes(run.uncompressedBytes)} · {run.runId.slice(0, 8)}
          </option>
        ))}
      </select>
      {history.pendingId || history.loading ? <p role="status" className="text-xs">{t('Reading runs…', '正在读取运行记录…')}</p>
        : history.error ? <div className="flex flex-wrap items-center gap-2 text-xs">
          <p role="alert" className="text-red-700">{history.error}</p>
          <button type="button" className="underline" onClick={history.refresh}>{t('Refresh', '刷新')}</button>
        </div> : history.selected ? <p role="status" className="text-xs">{t(
          'The scene, devices and CSI come from this run. Returning leaves the project unchanged.',
          '场景、设备和 CSI 来自这次运行。查看归档不会改写当前项目。')}</p>
          : online && !history.runs.length && <p className="text-xs">{t('No saved runs for this project on this device.', '此设备上还没有此项目的运行记录。')}</p>}
      {returnToFailure && <button type="button" id="btn-return-csi-failure" className="btn-quiet px-2 py-1.5"
        onClick={() => {
          const notice = document.getElementById('csi-job-failure');
          notice?.focus({ preventScroll: true });
          notice?.scrollIntoView({ block: 'end' });
        }}>{t('Back to task details', '返回失败提示')}</button>}
    </section>
  );
}
