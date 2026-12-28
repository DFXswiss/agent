// The work VMs of a session (13-work-vm.md section 10, KONZEPT idea 46): a work VM is not logged (ADR-3022), so its time
// is what the hub measured of it (`workvms` of `GET /v1/tasks/{task}/consumption`, ADR-477), read once when the page
// opens, every minute while the session runs, when its state changes and after a reconnect. The tile "Work VM time" of
// the card "Overview" (`SessionOverview.tsx`) and the panel "Work VM" (`WorkvmPanel.tsx`) share this one read. The hub
// lists at most the 1,000 work VMs of the task measured last (its sums count all): beyond them the figures of the
// session are only what the list holds (`partial`), and both views say so.
import { useEffect, useMemo, useState } from 'react';
import { loadTaskConsumption, type TaskConsumption, type WorkvmRow } from '../../../core/consumption/consumption';
import { runtimeRuns } from '../../../core/sessions/runtime';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { useNow } from '../../countdown/useNow';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useAppEnv } from '../../shell/context';

/** How often the figures are read again while the session runs (the hub's figures grow every 5 minutes). */
export const REFRESH_MS = 60_000;

export interface SessionWorkvms {
  /** `unknown`: the figures could not be read; then nothing is said about the work VMs, never "none". */
  readonly status: 'loading' | 'ready' | 'unknown';
  /** The measured work VMs of the session. */
  readonly rows: readonly WorkvmRow[];
  /** The measured runtime of the session's work VMs in ms (with `partial`: of the listed ones). */
  readonly sessionMs: number;
  /** The measured runtime of every work VM of the task in ms. */
  readonly taskMs: number;
  /** The measured work VMs of the task. */
  readonly vms: number;
  /** The listed ones of them: the figures of the session come from these alone. */
  readonly listed: number;
  /** The hub's list left work VMs of the task out: some of the session may be missing. */
  readonly partial: boolean;
}

const nothing = (status: 'loading' | 'unknown'): SessionWorkvms => ({
  status,
  rows: [],
  sessionMs: 0,
  taskMs: 0,
  vms: 0,
  listed: 0,
  partial: false,
});

/** The figures of `session` in the task's consumption. */
export function sessionWorkvms(found: TaskConsumption, session: string): SessionWorkvms {
  const rows = found.workvms.filter((vm) => vm.sessionId === session);
  return {
    status: 'ready',
    rows,
    sessionMs: rows.reduce((total, vm) => total + vm.measuredMs, 0),
    taskMs: found.total.workvmMeasuredMs,
    vms: found.total.workvms,
    listed: found.workvms.length,
    partial: found.total.workvms > found.workvms.length,
  };
}

export function useSessionWorkvms(row: SessionEntry['row']): SessionWorkvms {
  const { app } = useAppEnv();
  const { task_id: task, session_id: session, state } = row;
  const [reload, setReload] = useState(0);
  useLiveReload(app.store, () => setReload((n) => n + 1));
  const runs = runtimeRuns(row);
  const tick = useNow(runs, REFRESH_MS);
  // the time of a tick only marks the round
  const round = runs ? tick : 0;
  const [read, setRead] = useState<{ readonly task: string; readonly found: TaskConsumption | null } | null>(null);
  useEffect(() => {
    let live = true;
    const done = (found: TaskConsumption | null) => {
      if (live) setRead({ task, found });
    };
    loadTaskConsumption(app.tasks, task).then(done, () => done(null));
    return () => {
      live = false;
    };
  }, [app, task, state, reload, round]);
  return useMemo(() => {
    if (read?.task !== task) return nothing('loading');
    return read.found === null ? nothing('unknown') : sessionWorkvms(read.found, session);
  }, [read, task, session]);
}
