// The task at a glance for the task page (`GET /v1/tasks/{task}/glance`, contracts/changes/TASK-GLANCE.md): read when
// the page opens, again shortly after every `task` frame of the task (the row in the store changes) and every
// `attention` frame of it (a question asked or answered), after every (re)connect of the live channel and every
// `GLANCE_REFRESH_MS` while the page is visible – the state of a pull request, its CI and its stages change at GitHub
// without a frame of the task (`useFreshReload`).
//
// - `loading` until the first answer, `off` when the hub has no glance (`404 not_found`: the switch `task_glance` is
//   off, or an older hub; it is not asked again while the page is open) or the first read failed (a later read may
//   bring it): the page then looks and works as it did before the glance.
// - `ready` with the glance as the hub answered it; a later read that fails keeps the last answer and names the failure
//   (`failed`), so the head says that it is not current and offers "Try again" – it never silently shows an old state
//   as the current one.
import { useCallback, useEffect, useRef, useState } from 'react';
import type { AttentionRow } from '../../../../core/store/slices/attention';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { type Glance, loadTaskGlance } from '../../../../core/tasks/glance';
import { sendErrorCode } from '../../../../core/tasks/send';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { useAppEnv } from '../../../shell/context';

/** How often a visible task page reads the glance again without a frame (pull requests change at GitHub). */
export const GLANCE_REFRESH_MS = 60_000;
/** Frames that come together (a turn ends: task, session and attention) cause one read. */
export const GLANCE_SETTLE_MS = 250;

export type GlanceRead =
  | { readonly status: 'loading' }
  | { readonly status: 'off' }
  | { readonly status: 'ready'; readonly glance: Glance; readonly failed: string | null };

const LOADING: GlanceRead = { status: 'loading' };

/** The glance of `row` (module comment); `again` reads it at once. */
export function useGlance(
  row: TaskRow,
  attention: AttentionRow | null,
): { readonly read: GlanceRead; readonly again: () => void } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<GlanceRead>(LOADING);
  const task = row.task_id;
  // the newest read wins: an older answer that arrives later is dropped
  const counter = useRef(0);
  // a hub without the glance does not get asked again while the page is open
  const absent = useRef(false);
  const again = useCallback(() => {
    if (absent.current) return;
    const mine = ++counter.current;
    loadTaskGlance(app.tasks, task).then(
      (glance) => {
        if (mine !== counter.current) return;
        absent.current = glance === null;
        setRead(glance === null ? { status: 'off' } : { status: 'ready', glance, failed: null });
      },
      (failure: unknown) => {
        if (mine !== counter.current) return;
        const code = sendErrorCode(failure);
        setRead((known) => (known.status === 'ready' ? { ...known, failed: code } : { status: 'off' }));
      },
    );
  }, [app, task]);
  // the first read at once; every later change of the row or the record after the frames settled
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      again();
      return undefined;
    }
    const timer = setTimeout(again, GLANCE_SETTLE_MS);
    return () => clearTimeout(timer);
  }, [again, row, attention]);
  useFreshReload(app.store, again, GLANCE_REFRESH_MS);
  return { read, again };
}
