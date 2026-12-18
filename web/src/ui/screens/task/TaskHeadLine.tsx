// The sub-line and the state of the task page's head in the DFX Work design (the prototype's `pages/task.js`: the title,
// below it one quiet line, on its right the ring with its word). The sub-line names what the page holds already: the
// task's number (mono), its workgroup and its pull requests as links to the tab "Pull requests" - those of the task at a
// glance while the head shows it, else the task's links the store holds once they were read (no request of its own) -
// or "no pull request" where the glance says there is none. The state is the hub's state of the task in the five words
// of the design (`work_state` of the attention record, contracts/changes/DFX-WORK-STATES.md), left out while the hub
// names none.
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { linkList, listKey } from '../../../core/pulls/state';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { WorkState } from '../../../core/tasks/workStates';
import type { RingKind } from '../../calm/ring';
import { StateLabel } from '../../calm/StateLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { selectLinks } from '../../pulls/LinkList';
import { useAppEnv } from '../../shell/context';

/** The ring of each of the five states (the merge ring of the prototype is the passed ring until `ui/calm` has its own). */
const WORK_RING: Readonly<Record<WorkState, RingKind>> = {
  merge: 'ok',
  waiting: 'wait',
  working: 'work',
  noagent: 'idle',
  done: 'done',
};

/** The state of the task in the design's words with its ring (module comment). */
export function WorkStateMark({ task }: { readonly task: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const state = useStore((store) => store.attention.rows[task]?.work_state ?? null, app.store);
  if (state === null) return null;
  return (
    <StateLabel label={t(`task.work-state.${state}`)} ring={WORK_RING[state]} code={state} testId="task.work-state" />
  );
}

/** One pull request of the sub-line: its number as a link to the tab "Pull requests". */
interface Pull {
  readonly repo: string;
  readonly number: number;
}

/** The sub-line of the head (module comment); `glance`: the pull requests of the task at a glance, null without it. */
export function TaskSubLine({
  row,
  workgroup,
  glance,
}: {
  readonly row: TaskRow;
  readonly workgroup: string;
  readonly glance: readonly Pull[] | null;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const key = listKey(row.wg_id, row.task_id);
  const select = useMemo(() => selectLinks(key), [key]);
  const links = useStore(select, app.store);
  const read = useStore((state) => linkList(state.pulls, key).status === 'ready', app.store);
  const pulls: readonly Pull[] =
    glance ?? links.flatMap((link) => (link.pull === null ? [] : [{ repo: link.pull.repo, number: link.pull.number }]));
  // "no pull request" only where the page knows that there is none
  const none = pulls.length === 0 && (glance !== null || read);
  const tab = `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=pulls`;
  return (
    <p
      className="flex min-w-0 flex-wrap items-center gap-x-2 text-sm text-gray-600 [overflow-wrap:anywhere]"
      data-testid="task.subline"
    >
      {row.number !== undefined && <span className="font-mono text-xs text-gray-600">{`#${row.number}`}</span>}
      {row.number !== undefined && <span aria-hidden="true">·</span>}
      <span data-testid="task.subline.workgroup">{workgroup}</span>
      {(pulls.length > 0 || none) && <span aria-hidden="true">·</span>}
      {pulls.map((pull, index) => (
        <span key={`${pull.repo}#${pull.number}`} className="inline-flex items-center">
          <Link
            className="inline-flex min-h-11 items-center font-medium text-blue-800 hover:underline md:min-h-0"
            to={tab}
            title={`${pull.repo}#${pull.number}`}
            data-testid="task.subline.pull"
          >
            {`#${pull.number}`}
          </Link>
          {index < pulls.length - 1 && ','}
        </span>
      ))}
      {none && <span data-testid="task.subline.none">{t('task.head.pulls.none')}</span>}
    </p>
  );
}
