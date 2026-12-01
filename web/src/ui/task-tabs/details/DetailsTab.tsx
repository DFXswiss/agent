// Tab "Details" of a task (06-web.md section 5.2b): the task itself as a ticket – everything the platform knows about
// the task as an object, not its terminal, chat or sessions. On top its number, title, workgroup, who created it and
// when, its last change, the state of its agent (the hub's attention record, `core/tasks/details.ts`: in progress,
// waiting for a question, no agent) and the total of its charges (`GET /v1/tasks/{task}/charges`, shown only when the
// hub lets the user read them); below them the ticket fields with "Edit" and the status choice for writers
// (`TaskFields`: the same form and requests as before, no write path of its own) and the linked pull requests with
// their state (`LinkList`, as in the tab "Pull requests"). Readers see everything read-only. The task list links here
// (`?tab=details`); "Claude Code" stays the default tab (KONZEPT E-43, ADR-105). The fields stack in one column on a
// phone and wrap long values, so the tab never scrolls sideways.
import { type ReactNode, useEffect, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatUsd, loadTaskChargesPage } from '../../../core/billing/billing';
import { parseTime } from '../../../core/encoding/time';
import { formatEventTime, localTimeZone } from '../../../core/i18n';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Directory } from '../../../core/tasks/directory';
import { agentState, lastChange } from '../../../core/tasks/details';
import { sendErrorCode } from '../../../core/tasks/send';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { knownPersonName } from '../../names/names';
import { LinkList } from '../../pulls/LinkList';
import type { TaskTabProps } from '../../registries/task-tabs';
import { TaskFields } from '../../screens/task/TaskFields';
import { useDirectory, useOrgView, useOwner, useTitle } from '../../screens/tasks/hooks';
import { useAppEnv } from '../../shell/context';

/** Refusals that mean the user may not read the charges: the total is left out, not reported as a failure. */
const HIDDEN = new Set(['forbidden', 'not_found']);

const tabLink = (org: string, task: string, tab: string) =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}?tab=${tab}`;

/** One field of the summary: its label and value. */
function Item({
  label,
  testId,
  state,
  children,
}: {
  readonly label: string;
  readonly testId: string;
  readonly state?: string;
  readonly children: ReactNode;
}) {
  return (
    <div className="flex min-w-0 flex-col">
      <dt className="text-xs text-gray-600">{label}</dt>
      <dd className="break-words" data-testid={testId} data-state={state}>
        {children}
      </dd>
    </div>
  );
}

type Charges =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly micro: number }
  | { readonly status: 'hidden' }
  | { readonly status: 'error'; readonly code: string };

const LOADING: Charges = { status: 'loading' };

/** The total of the task's charges with a link to the tab "Costs" (module comment). */
function ChargesTotal({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t, locale, error } = useI18n();
  const { task_id: taskId, org_id: orgId } = row;
  // the answer of the task it was read for: another task's (the tab shows the next task) is loading again
  const [read, setRead] = useState<{ readonly task: string; readonly charges: Charges } | null>(null);
  const charges: Charges = read?.task === taskId ? read.charges : LOADING;
  useEffect(() => {
    let live = true;
    const done = (value: Charges) => {
      if (live) setRead({ task: taskId, charges: value });
    };
    loadTaskChargesPage(app.tasks, taskId, null).then(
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
  }, [app, taskId]);
  if (charges.status === 'hidden') return null;
  return (
    <Item label={t('task.details.charges')} testId="task.details.charges" state={charges.status}>
      {charges.status === 'loading' && t('task.details.charges.loading')}
      {charges.status === 'error' && (
        <span data-code={charges.code}>{t('task.details.charges.failed', { reason: error(charges.code).title })}</span>
      )}
      {charges.status === 'ready' && (
        <Link
          className="inline-flex min-h-11 min-w-11 items-center text-blue-800 underline"
          to={tabLink(orgId, taskId, 'charges')}
          data-testid="task.details.charges.link"
        >
          {formatUsd(charges.micro, locale)}
        </Link>
      )}
    </Item>
  );
}

/** Number, title, workgroup, creation, last change, the agent's state and the charges (module comment). */
function Summary({ row, directory }: { readonly row: TaskRow; readonly directory: Directory }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const id = useId();
  const title = useTitle(row);
  const owner = useOwner(row);
  const now = useNow(false);
  const record = useStore((state) => state.attention.rows[row.task_id] ?? null, app.store);
  const agent = agentState(row, record);
  const changed = lastChange(row);
  const time = (value: string) =>
    formatEventTime(parseTime(value), { locale, timeZone: localTimeZone(), now });
  return (
    <section
      className="flex min-w-0 flex-col gap-3 rounded border border-gray-200 p-3"
      aria-labelledby={id}
      data-testid="task.details.summary"
    >
      <h2 id={id} className="font-semibold">
        {t('task.details.heading')}
      </h2>
      <dl className="grid grid-cols-1 gap-2 text-sm sm:grid-cols-2">
        <Item label={t('task.details.number')} testId="task.details.number">
          {row.number === undefined ? t('tickets.panel.none') : `#${row.number}`}
        </Item>
        <Item label={t('task.details.title')} testId="task.details.title" state={title.status}>
          {title.status === 'verified' && title.text}
          {title.status === 'missing' && t('tasks.title.loading')}
          {title.status === 'unverifiable' && t('tasks.title.unverifiable', { code: title.code })}
        </Item>
        <Item label={t('task.details.workgroup')} testId="task.details.workgroup">
          {directory.workgroups.get(row.wg_id) ?? t('task.details.workgroup.unknown')}
        </Item>
        <Item label={t('task.details.agent')} testId="task.details.agent" state={agent}>
          {t(`task.details.agent.${agent}`)}
        </Item>
        <Item label={t('task.details.created-by')} testId="task.details.created-by">
          {knownPersonName(t, directory, owner) ?? t('tasks.owner.unknown')}
        </Item>
        <Item label={t('task.details.created')} testId="task.details.created">
          <time dateTime={row.created_at}>{time(row.created_at)}</time>
        </Item>
        <Item label={t('task.details.changed')} testId="task.details.changed">
          <time dateTime={changed}>{time(changed)}</time>
        </Item>
        <ChargesTotal row={row} />
      </dl>
    </section>
  );
}

export function DetailsTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const pullsId = useId();
  const row = useStore((state) => state.tasks.tasks[taskId], app.store);
  const { state, userId } = useOrgView(orgId);
  const directory = useDirectory(orgId, state !== null);
  if (row === undefined)
    return (
      <p className="text-sm text-gray-600" data-testid="task.details.loading">
        {t('task.loading')}
      </p>
    );
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="task.details" data-writer={writer}>
      <Summary row={row} directory={directory} />
      <TaskFields row={row} writer={writer} directory={directory} />
      <section
        className="flex min-w-0 flex-col gap-2 rounded border border-gray-200 p-3"
        aria-labelledby={pullsId}
        data-testid="task.details.pulls"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id={pullsId} className="font-semibold">
            {t('task.details.pulls')}
          </h2>
          <Link
            className="inline-flex min-h-11 items-center text-sm text-blue-800 underline"
            to={tabLink(orgId, taskId, 'pulls')}
            data-testid="task.details.pulls.open"
          >
            {t('task.details.pulls.open')}
          </Link>
        </div>
        <LinkList org={orgId} wg={row.wg_id} task={taskId} writer={writer} />
      </section>
    </div>
  );
}
