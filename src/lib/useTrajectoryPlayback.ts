import { useCallback, useEffect, useMemo, useState } from 'react';
import type { CsiRun, CsiSelection } from '../api';
import { analyzeTrajectory } from './trajectoryDiagnostics';
import { followTxId, markerSamples, type FollowMode } from './trajectoryPlayback';

/** A single clock and selection for the 3D viewport, chart, matrix and link preview. */
export function useTrajectoryPlayback(
  run: CsiRun | null, selection: CsiSelection | null, onSelect: (next: CsiSelection) => void,
  active: boolean, projectId: string,
) {
  const [playingId, setPlayingId] = useState<string | null>(null);
  const [mode, setMode] = useState<FollowMode>('fixed');
  const [threshold, setThreshold] = useState(-90);
  const trace = useMemo(() => run && analyzeTrajectory(run), [run]);
  const markers = useMemo(() => trace ? markerSamples(trace, threshold) : [], [trace, threshold]);
  const sampleIndex = selection?.sampleIndex ?? 0;
  const canPlay = active && run?.mode === 'trajectory' && !!selection && run.timeSeconds.length > 1;
  const playing = canPlay && playingId === run.runId && sampleIndex + 1 < run.timeSeconds.length;

  useEffect(() => { setThreshold(-90); }, [projectId]);
  // Live and archived views may share an ID, but have independent selections.
  useEffect(() => { setMode('fixed'); setPlayingId(null); }, [run]);
  useEffect(() => { if (!canPlay) setPlayingId(null); }, [canPlay]);

  const move = useCallback((index: number, policy: FollowMode, txId?: string) => {
    if (!selection || !run || index < 0 || index >= run.timeSeconds.length) return;
    const target = txId ?? (trace ? followTxId(trace, policy, index, selection.txId) : selection.txId);
    if (index !== selection.sampleIndex || target !== selection.txId) {
      onSelect({ ...selection, sampleIndex: index, txId: target });
    }
  }, [selection, run, trace, onSelect]);

  useEffect(() => {
    if (!playing || !run) return;
    const delay = (run.timeSeconds[sampleIndex + 1] - run.timeSeconds[sampleIndex]) * 1000;
    const timer = window.setTimeout(() => move(sampleIndex + 1, mode), Math.max(45, delay));
    return () => window.clearTimeout(timer);
  }, [playing, run, sampleIndex, mode, move]);

  const pause = useCallback(() => setPlayingId(null), []);
  const seek = useCallback((index: number, txId?: string) => {
    pause();
    if (txId) setMode('fixed');
    move(index, mode, txId);
  }, [mode, move, pause]);

  const setFollow = (next: FollowMode) => {
    setMode(next);
    move(sampleIndex, next);
  };
  const select = (next: CsiSelection) => {
    pause();
    setMode('fixed');
    onSelect(next);
  };
  const togglePlayback = () => {
    if (!canPlay || !run) return;
    if (playing) return pause();
    if (sampleIndex === run.timeSeconds.length - 1) move(0, mode);
    setPlayingId(run.runId);
  };
  return {
    trace, markers, sampleIndex, threshold, setThreshold, mode, setFollow,
    playing, canPlay, togglePlayback, pause, seek, select,
  };
}

export type TrajectoryPlayback = ReturnType<typeof useTrajectoryPlayback>;
