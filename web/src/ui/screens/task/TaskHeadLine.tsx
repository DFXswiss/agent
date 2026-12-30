// The sub-line and the state of the task page's head in the DFX Work design (the prototype's `pages/task.js`: the title,
// below it one quiet line, on its right the ring with its word). The sub-line names what the page holds already: the
// task's number (mono), its workgroup and its pull requests as links to the tab "Pull requests" - those of the task at a
// glance while the head shows it, else the task's links the store holds once they were read (no request of its own) -
// or "no pull request" where the glance says there is none. The first three pull requests stand in three fixed places
// (`SHOWN_PULLS`), the rest is one counted link "+n" to the same tab, so the head stays one line and no list is drawn
// by map (U-WEB-list-markup). An analysis task (ADR-097 section 6) and a title its session wrote ("Renamed by
// session", WEB-09) add one quiet word each, in place of a badge. The state is the hub's state of the task in the five words
// of the design (`work_state` of the attention record, contracts/changes/DFX-WORK-STATES.md), or what its pull request
// lacks (`workStateKey`), left out while the hub names none.
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { isAnalysis } from '../../../core/analysis/analysis';
import '../../../core/i18n/lazy/analysis';
import '../../../core/i18n/lazy/operations';
import { queryKey, taskPreview } from '../../../core/pulls/queries';
import { linkList, listKey } from '../../../core/pulls/state';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { type WorkState, workStateKey } from '../../../core/tasks/workStates';
import type { RingKind } from '../../calm/ring';
import { StateLabel } from '../../calm/StateLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { selectLinks } from '../../pulls/LinkList';
import { useAppEnv } from '../../shell/context';

/** The ring of each of the five states, the merge ring for "Waiting for merge" (`ui/calm/ring.tsx`). */
const WORK_RING: Readonly<Record<WorkState, RingKind>> = {
  merge: 'merge',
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
  const reason = useStore((store) => store.attention.rows[task]?.reason, app.store);
  if (state === null) return null;
  return (
    <StateLabel label={t(workStateKey(state, reason))} ring={WORK_RING[state]} code={state} testId="task.work-state" />
  );
}

/** One pull request of the sub-line: its number as a link to the tab "Pull requests". */
interface Pull {
  readonly repo: string;
  readonly number: number;
}

/** The pull requests the sub-line names by number; the rest is one counted link to the tab (module comment). */
export const SHOWN_PULLS = 3;

const LINK = 'inline-flex min-h-11 items-center font-medium text-blue-800 hover:underline md:min-h-0';

/** One pull request of the sub-line, followed by a comma unless it is the last item. */
function PullLink({ pull, to, last }: { readonly pull: Pull; readonly to: string; readonly last: boolean }) {
  return (
    <span className="inline-flex items-center">
      {/* a short number is still a 44 px target below `md` (06-web.md section 12.3) */}
      <Link
        className={`${LINK} max-md:min-w-11 max-md:justify-center`}
        to={to}
        title={`${pull.repo}#${pull.number}`}
        data-testid="task.subline.pull"
      >
        {`#${pull.number}`}
      </Link>
      {!last && ','}
    </span>
  );
}

/** The sub-line of the head (module comment); `glance`: the pull requests of the task at a glance, null without it. */
export function TaskSubLine({
  row,
  workgroup,
  glance,
  renamed = false,
}: {
  readonly row: TaskRow;
  readonly workgroup: string;
  readonly glance: readonly Pull[] | null;
  /** The newest title was written by a session of the task (WEB-09). */
  readonly renamed?: boolean;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  // the list the tab reads (its newest ten with the number of all), before the tab was open the one of the start page
  const preview = queryKey(row.wg_id, taskPreview(row.task_id));
  const opened = useStore((state) => state.pulls.lists[preview] !== undefined, app.store);
  const key = opened ? preview : listKey(row.wg_id, row.task_id);
  const select = useMemo(() => selectLinks(key), [key]);
  const links = useStore(select, app.store);
  const list = useStore((state) => linkList(state.pulls, key), app.store);
  const pulls: readonly Pull[] =
    glance ?? links.flatMap((link) => (link.pull === null ? [] : [{ repo: link.pull.repo, number: link.pull.number }]));
  // "no pull request" only where the page knows that there is none
  const none = pulls.length === 0 && (glance !== null || list.status === 'ready');
  const tab = `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=pulls`;
  // three fixed places, the rest counted (module comment)
  const [first, second, third] = pulls;
  // the number of all only where the hub stored one that covers the page: ten loaded rows are not all of them; a page
  // that is the whole list counts at least what it holds, also while the stored number is behind
  const paged = glance === null && list.nextCursor !== null;
  const stored = glance === null ? (list.total ?? null) : null;
  const total = stored !== null && (!paged || stored > pulls.length) ? stored : null;
  const uncounted = paged && total === null;
  const rest = uncounted ? 0 : Math.max(0, Math.max(total ?? 0, pulls.length) - SHOWN_PULLS);
  const more = uncounted || rest > 0;
  return (
    <p
      className="flex min-w-0 flex-wrap items-center gap-x-2 text-sm text-gray-600 [overflow-wrap:anywhere]"
      data-testid="task.subline"
    >
      {row.number !== undefined && <span className="font-mono text-xs text-gray-600">{`#${row.number}`}</span>}
      {row.number !== undefined && <span aria-hidden="true">·</span>}
      <span data-testid="task.subline.workgroup">{workgroup}</span>
      {(pulls.length > 0 || none) && <span aria-hidden="true">·</span>}
      {first !== undefined && <PullLink pull={first} to={tab} last={second === undefined && !more} />}
      {second !== undefined && <PullLink pull={second} to={tab} last={third === undefined && !more} />}
      {third !== undefined && <PullLink pull={third} to={tab} last={!more} />}
      {more && (
        <Link
          className={LINK}
          to={tab}
          aria-label={uncounted ? t('task.head.pulls.uncounted') : t('task.head.pulls.more', { count: rest })}
          data-testid="task.subline.more"
        >
          <span className="font-mono text-xs">{uncounted ? '…' : `+${rest}`}</span>
        </Link>
      )}
      {none && <span data-testid="task.subline.none">{t('task.head.pulls.none')}</span>}
      {/* an analysis task (ADR-097 section 6) and a title its session wrote (WEB-09): one quiet word each */}
      {isAnalysis(row) && (
        <>
          <span aria-hidden="true">·</span>
          <span data-testid="task.analysis">{t('analysis.badge')}</span>
        </>
      )}
      {renamed && (
        <>
          <span aria-hidden="true">·</span>
          <span data-testid="task.renamed">{t('operations.renamed')}</span>
        </>
      )}
    </p>
  );
}
