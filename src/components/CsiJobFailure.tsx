import { useLayoutEffect, useRef } from 'react';
import { AlertTriangle, History, RotateCw } from 'lucide-react';
import type { CsiRunMode } from '../api';
import { useI18n } from '../i18n';
import type { SimulationJob } from '../lib/simulationJobs';

interface Props {
  mode: CsiRunMode | 'refine';
  job: SimulationJob<unknown> | null;
  error: string;
  checkHistory?: () => void;
  retry?: () => void;
}

export function CsiJobFailure({ mode, job, error, checkHistory, retry }: Props) {
  const { t, locale } = useI18n();
  const ref = useRef<HTMLElement>(null);
  const raw = job?.error || error;
  // Older backends used a single message for both location and metadata checks.
  const code = job?.errorCode ?? (raw === 'CSI run does not belong to this project' ? 'CSI_ARCHIVE_UNVERIFIED'
    : raw?.startsWith('CSI run could not be saved to project history:') ? 'CSI_ARCHIVE_IO'
      : job ? 'CSI_FAILED' : 'CSI_STATUS_UNKNOWN');
  const name = mode === 'trajectory' ? t('Trajectory CSI', '轨迹 CSI')
    : mode === 'refine' ? t('Local refinement', '局部精算') : t('Static CSI', '静态 CSI');
  const saveProblem = code.startsWith('CSI_ARCHIVE_');
  const rejected = code === 'CSI_INVALID_INPUT' || code === 'CSI_REFINEMENT_SOURCE' || code === 'CSI_QUEUE_FULL';
  const uncertain = code === 'CSI_STATUS_UNKNOWN' || code === 'CSI_RESPONSE_MISMATCH';
  const title = saveProblem ? t(`${name} could not be saved`, `${name} 结果保存失败`)
    : rejected ? t(`${name} could not start`, `${name} 未启动`)
    : code === 'CSI_TASK_CONFLICT' ? t('Task ID conflict', '任务编号冲突')
    : code === 'CSI_RESPONSE_MISMATCH' ? t('Unexpected CSI result', 'CSI 结果与请求不符')
      : uncertain ? t('Task status unknown', '无法确认任务状态') : t(`${name} failed`, `${name} 计算失败`);
  const reason = () => {
    switch (code) {
      case 'CSI_INVALID_INPUT':
        return t(raw && raw.length <= 160 ? raw : 'Check the inputs and diagnostic details before submitting again.',
          mode === 'refine' ? '服务未接受精算请求。请核对时间窗、采样间隔和全程归档，再提交。'
            : '服务未接受计算请求。请查看诊断信息，核对仿真输入后再提交。');
      case 'CSI_REFINEMENT_SOURCE':
        return t('The original trajectory is unavailable. Check this project’s history and reopen the full run.',
          '无法读取原全程轨迹。请核对服务地址，从当前项目历史重新打开全程归档。');
      case 'CSI_QUEUE_FULL':
        return t('The queue is full. Wait for a task to finish before retrying.', '计算队列已满。请等已有任务完成后重试。');
      case 'CSI_TASK_CONFLICT':
        return t('Another request already uses this ID. This task did not start. Check the project and retry with a new ID.',
          '该编号已用于另一请求。本次计算未启动。请核对项目，重试时会自动使用新编号。');
      case 'CSI_ARCHIVE_LOCATION':
        return t('The archive location could not be verified. Check the local archive directory before retrying.',
          '归档目录校验未通过。请先核对本机服务的归档目录，再重试。');
      case 'CSI_ARCHIVE_IDENTITY':
        return t('The project or run ID does not match. Check the project and server address before retrying.',
          '项目或运行标识不匹配。请先核对当前项目和本机服务地址。');
      case 'CSI_ARCHIVE_UNVERIFIED':
        return t('Archive verification failed. Check the project, local server and archive location.',
          '归档校验未通过。请核对当前项目、服务地址和归档目录。');
      case 'CSI_ARCHIVE_IO':
        return t('Could not write the archive. Check the local archive location and free space.',
          '无法写入归档。请检查本机归档目录和磁盘可用空间。');
      case 'CSI_RESPONSE_MISMATCH':
        return t('This response was not loaded. Check the project and server address.',
          '已拦截不匹配的结果。请核对项目和本机服务地址。');
      case 'CSI_STATUS_UNKNOWN':
        return t('Check the local server connection. The task may already have finished.',
          '请检查本机服务连接。任务可能已完成。');
      default:
        return t('Check the inputs and the diagnostic details before retrying.', '请核对仿真输入和下方诊断信息，再重试。');
    }
  };

  useLayoutEffect(() => {
    // The Run button often sits at the bottom edge when the response arrives.
    // Do not move focus out of another editor or workspace.
    const panel = ref.current;
    if (!panel?.getClientRects().length) return;
    const active = document.activeElement;
    const inAction = active === document.body || !active || active.closest('#csi-job-failure, [id^=btn-run-csi], #btn-run-refinement');
    if (inAction) panel.focus({ preventScroll: true });
    const sidebar = panel.closest('.studio-results');
    const visible = sidebar && panel.getBoundingClientRect().top < sidebar.getBoundingClientRect().bottom
      && panel.getBoundingClientRect().bottom > sidebar.getBoundingClientRect().top;
    if (inAction || (visible && active?.matches('[data-studio-language]'))) {
      panel.scrollIntoView({ block: 'nearest' });
    }
  }, [job?.jobId, code, locale]);

  return <section id="csi-job-failure" ref={ref} tabIndex={-1} aria-labelledby="csi-failure-title"
    className="grid min-w-0 scroll-my-3 gap-2 rounded-lg border border-red-300 bg-red-50 p-3 text-sm leading-snug text-red-950">
    <div role="alert" aria-atomic="true" className="grid min-w-0 gap-1.5 break-words">
      <h4 id="csi-failure-title" className="flex items-start gap-2 text-[15px] font-bold text-red-900">
        <AlertTriangle size={18} aria-hidden="true" className="mt-px shrink-0" />{title}
      </h4>
      <p>{reason()}</p>
      {saveProblem && <p>{t('No run was added. Your current project and existing history are intact.',
        '本次未写入历史。当前项目和已有记录已保留，无需重置。')}</p>}
      {uncertain && checkHistory && <p>{t('Check this project’s history first to avoid a duplicate run.',
        '先查看本项目历史，确认没有新记录再重试，避免重复计算。')}</p>}
    </div>
    <div className="grid gap-1.5">
      {checkHistory && <button type="button" className="btn-quiet flex items-center justify-center gap-1.5 px-2 py-2"
        id="btn-csi-check-history" onClick={checkHistory}>
        <History size={16} aria-hidden="true" />{t('Check project history', '查看当前项目历史')}
      </button>}
      {retry && code !== 'CSI_INVALID_INPUT' && <>
        <button type="button" id="btn-csi-retry" onClick={retry}
          className="btn-signal flex items-center justify-center gap-1.5 px-2 py-2">
          <RotateCw size={16} aria-hidden="true" />{t('Retry same inputs', '用相同参数重试')}
        </button>
        <p className="text-[13px] text-slate-700">{uncertain
          ? t('Retry may start a new calculation.', '重试可能会重新计算。')
          : t('Retry starts a new calculation.', '重试会重新计算。')}</p>
      </>}
    </div>
    <details className="min-w-0 text-[13px] text-slate-700"
      onToggle={e => { if (e.currentTarget.open) e.currentTarget.scrollIntoView({ block: 'nearest' }); }}>
      <summary className="cursor-pointer font-semibold">{t('Diagnostic details', '诊断信息')}</summary>
      <p className="mt-1 select-text break-words font-mono">{code}</p>
      {job?.jobId && <p className="select-text break-all">{t('Task', '任务')} {job.jobId}</p>}
      {raw && <p className="select-text break-words">{raw}</p>}
    </details>
  </section>;
}
