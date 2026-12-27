// The total of a task's charges (`GET /v1/tasks/{task}/charges`, its newest page names the total): what the task
// really cost. Read by the tab "Details" and, while the head of the task page shows the task at a glance, by that head
// as "Cost so far" instead (one place, 06-web.md section 12.3b). Read when the reader mounts, again when the task changes
// its state (a turn ended, the task was closed), after a reconnect and on `again`; a failed re-read shows its failure,
// never the total of an earlier read (owner rule 2026-12-10: the frontend shows what the database holds).
import { useCallback, useEffect, useState } from 'react';
import { CHARGES_FIRST, loadTaskChargesPage } from '../../../core/billing/billing';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../core/tasks/send';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useAppEnv } from '../../shell/context';

/** Refusals that mean the user may not read the charges: the total is left out, not reported as a failure. */
export const HIDDEN = new Set(['forbidden', 'not_found']);

export const chargesLink = (org: string, task: string): string =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}?tab=charges`;

export type Charges =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly micro: number }
  | { readonly status: 'hidden' }
  | { readonly status: 'error'; readonly code: string };

const LOADING: Charges = { status: 'loading' };

/** The charges total of `row` (module comment) and a function that reads it again. */
export function useTaskCharges(row: TaskRow): readonly [Charges, () => void] {
  const { app } = useAppEnv();
  const { task_id: taskId, state_at: stateAt } = row;
  const [reload, setReload] = useState(0);
  const again = useCallback(() => setReload((n) => n + 1), []);
  useLiveReload(app.store, again);
  // the answer of the task it was read for: another task's (the page shows the next task) is loading again
  const [read, setRead] = useState<{ readonly task: string; readonly charges: Charges } | null>(null);
  const charges: Charges = read?.task === taskId ? read.charges : LOADING;
  useEffect(() => {
    let live = true;
    const done = (value: Charges) => {
      if (live) setRead({ task: taskId, charges: value });
    };
    loadTaskChargesPage(app.tasks, taskId, null, CHARGES_FIRST).then(
      // the newest page always names the total (`loadTaskChargesPage` refuses one without it)
      (page) => done({ status: 'ready', micro: page.totalMicroUsd! }),
      (failure: unknown) => {
        const code = sendErrorCode(failure);
        done(HIDDEN.has(code) ? { status: 'hidden' } : { status: 'error', code });
      },
    );
    return () => {
      live = false;
    };
  }, [app, taskId, stateAt, reload]);
  return [charges, again];
}
