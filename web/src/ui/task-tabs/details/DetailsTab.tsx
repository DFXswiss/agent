// Tab "Details" of a task (06-web.md section 5.2b): the task itself as a ticket – everything the platform knows about
// the task as an object, not its terminal, chat or sessions. On top its number, title, workgroup, who created it and
// when, its last change, the one state of its agent (`AgentStateLine`, the same words as the card of the start page
// and the head of the task: "Result ready – waiting for you", "Agent is working", …) and the total of its charges
// (`GET /v1/tasks/{task}/charges`, shown only when the hub lets the user read them, the failure in the words of the
// tab "Costs"); below them the ticket fields with "Edit" and the status choice for writers (`TaskFields`: the same
// form and requests as before, no write path of its own) and the linked pull requests with their state (`LinkList`,
// as in the tab "Pull requests"), and what the task has consumed at one glance as a link to the tab "Consumption"
// (`ConsumptionGlance`, ADR-477), and the task's model with the model its main session runs on, changed by the task's
// owner (a writer of an open task) with the picker of the form "New task" (`TaskModel`, ADR-641). Readers see everything read-only. It is the first tab and the default: the plain link
// of a task opens it (the owner's decision of 2026-12-02, ADR-105 addendum); the task list links here (`?tab=details`)
// as well, "Claude Code" and "Chat" follow it. The fields stack in one column on a phone
// and wrap long values, so the tab never scrolls sideways.
import { type ReactNode, useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatRuntime, formatUsd, loadTaskChargesPage } from '../../../core/billing/billing';
import { parseTime } from '../../../core/encoding/time';
import { formatEventTime, formatNumber, localTimeZone } from '../../../core/i18n';
import '../../../core/i18n/lazy/consumption';
import { formatBytes, formatDuration } from '../../../core/monitoring/units';
import { useConsumption } from '../consumption/ConsumptionTab';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Directory } from '../../../core/tasks/directory';
import { lastChange } from '../../../core/tasks/details';
import { sendErrorCode } from '../../../core/tasks/send';
import { useNow } from '../../countdown/useNow';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { knownPersonName } from '../../names/names';
import { LinkList } from '../../pulls/LinkList';
import type { TaskTabProps } from '../../registries/task-tabs';
import { AgentStateLine, useAgentState } from '../../screens/home/AgentStateLine';
import { TaskFields } from '../../screens/task/TaskFields';
import { useDirectory, useOrgView, useOwner, useTitle } from '../../screens/tasks/hooks';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { selectUnlock } from '../../../core/org/unlock';
import { TaskModel } from './TaskModel';

/** Refusals that mean the user may not read the charges: the total is left out, not reported as a failure. */
const HIDDEN = new Set(['forbidden', 'not_found']);

const chargesLink = (org: string, task: string) =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}?tab=charges`;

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

/**
 * The total of the task's charges with a link to the tab "Costs" (module comment): read when the tab opens, again when
 * the task changes its state (a turn ended, the task was closed), after a reconnect and with "Reload" after a failure;
 * the last total stays shown while it is read again and when that read fails.
 */
function ChargesTotal({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const reason = useReason();
  const { task_id: taskId, org_id: orgId, state_at: stateAt } = row;
  const [reload, setReload] = useState(0);
  useLiveReload(app.store, () => setReload((n) => n + 1));
  // the answer of the task it was read for: another task's (the tab shows the next task) is loading again
  const [read, setRead] = useState<{ readonly task: string; readonly charges: Charges } | null>(null);
  const charges: Charges = read?.task === taskId ? read.charges : LOADING;
  useEffect(() => {
    let live = true;
    const done = (value: Charges) => {
      if (!live) return;
      // a failed re-read keeps the total already shown (a short hiccup of the hub must not take a correct figure away);
      // the alert is only for a total that is not known
      setRead((last) =>
        value.status === 'error' && last?.task === taskId && last.charges.status === 'ready'
          ? last
          : { task: taskId, charges: value },
      );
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
  }, [app, taskId, stateAt, reload]);
  if (charges.status === 'hidden') return null;
  return (
    <Item label={t('billing.tab')} testId="task.details.charges" state={charges.status}>
      {charges.status === 'loading' && t('task.details.charges.loading')}
      {charges.status === 'error' && (
        <span className="flex flex-col items-start gap-1">
          {/* the text and the reasons of the tab "Costs", which reads the same request */}
          <span role="alert" data-code={charges.code}>
            {t('billing.load-failed', { reason: reason(charges.code) })}
          </span>
          <button
            type="button"
            className="min-h-11 rounded border border-gray-400 px-4"
            onClick={() => setReload((n) => n + 1)}
            data-testid="task.details.charges.reload"
          >
            {t('billing.reload')}
          </button>
        </span>
      )}
      {charges.status === 'ready' && (
        <Link
          className="inline-flex min-h-11 min-w-11 items-center text-blue-800 underline"
          to={chargesLink(orgId, taskId)}
          data-testid="task.details.charges.link"
        >
          {formatUsd(charges.micro, locale)}
        </Link>
      )}
    </Item>
  );
}

/**
 * What the task has consumed at one glance (ADR-477): the USD equivalent at market prices, tokens, the comparison
 * value, the CPU core time, the memory peak ("not measured" when never measured) and the runtime of its sessions, as a
 * link to the tab "Consumption" with the breakdown; read like the tab (`useConsumption`), left out when the hub refuses
 * it with `forbidden` or `not_found`.
 */
function ConsumptionGlance({ row }: { readonly row: TaskRow }) {
  const { t, locale } = useI18n();
  const reason = useReason();
  const [read, again] = useConsumption(row.task_id, row.state_at, row.state === 'working');
  if (read.status === 'error' && HIDDEN.has(read.code)) return null;
  return (
    <Item label={t('consumption.glance.label')} testId="task.details.consumption" state={read.status}>
      {read.status === 'loading' && t('consumption.loading')}
      {read.status === 'error' && (
        <span className="flex flex-col items-start gap-1">
          <span role="alert" data-code={read.code}>
            {t('consumption.load-failed', { reason: reason(read.code) })}
          </span>
          <button
            type="button"
            className="min-h-11 rounded border border-gray-400 px-4"
            onClick={again}
            data-testid="task.details.consumption.reload"
          >
            {t('consumption.reload')}
          </button>
        </span>
      )}
      {read.status === 'ready' && (
        <Link
          className="inline-flex min-h-11 items-center text-blue-800 underline"
          to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=consumption`}
          data-testid="task.details.consumption.link"
        >
          {t('consumption.glance', {
            equivalent: formatUsd(read.found.total.equivalent.totalMicroUsd, locale),
            tokens: formatNumber(read.found.total.tokens, locale),
            value: formatUsd(read.found.total.valueMicroUsd, locale),
            cpu:
              read.found.total.cpu === null
                ? t('consumption.not-measured')
                : t('consumption.glance.core', { core: formatDuration(read.found.total.cpu.coreSeconds) }),
            memory:
              read.found.total.memory === null
                ? t('consumption.not-measured')
                : formatBytes(read.found.total.memory.peakBytes, locale),
            runtime: formatRuntime(read.found.total.runtimeMs),
          })}
        </Link>
      )}
    </Item>
  );
}

/** Number, title, workgroup, creation, last change, the agent's state, the charges and what the task has consumed
 * (`ConsumptionGlance`; module comment). */
function Summary({ row, directory }: { readonly row: TaskRow; readonly directory: Directory }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const id = useId();
  const title = useTitle(row);
  const owner = useOwner(row);
  const now = useNow(false);
  const record = useStore((state) => state.attention.rows[row.task_id] ?? null, app.store);
  const agent = useAgentState(record, row);
  const changed = lastChange(row);
  const time = (value: string) => formatEventTime(parseTime(value), { locale, timeZone: localTimeZone(), now });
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
          {directory.workgroups.get(row.wg_id) ?? t('names.workgroup.unknown')}
        </Item>
        <Item label={t('task.details.agent')} testId="task.details.agent" state={agent}>
          {/* the one state in the words of the start page's card (06-web.md section 4.0) */}
          <AgentStateLine attention={record} task={row} now={now} testId="task.details.agent" />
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
        <ConsumptionGlance row={row} />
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
  const wg = row?.wg_id ?? '';
  const unlock = useStore(
    useMemo(() => selectUnlock(orgId, wg), [orgId, wg]),
    app.store,
  );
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
      <TaskModel row={row} writer={writer && row.state !== 'closed'} />
      {/* the links are sealed: the section appears (and reads them) once the workgroup's key is there; until then the
          page's one "being unlocked" line above the tab says so - no second status line */}
      {unlock === null && (
        <section
          className="flex min-w-0 flex-col gap-2 rounded border border-gray-200 p-3"
          aria-labelledby={pullsId}
          data-testid="task.details.pulls"
        >
          <h2 id={pullsId} className="font-semibold">
            {t('pulls.tab')}
          </h2>
          <LinkList org={orgId} wg={row.wg_id} task={taskId} writer={writer} />
        </section>
      )}
    </div>
  );
}
