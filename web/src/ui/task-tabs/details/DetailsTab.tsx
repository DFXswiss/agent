// Tab "Details" of a task (06-web.md section 5.2b): the task itself as a ticket – everything the platform knows about
// the task as an object, not its terminal, chat or sessions. On top its number, title, workgroup, who created it and
// when, its last change, the one state of its agent (`AgentStateLine`, the same words as the card of the start page
// and the head of the task: "Result ready – waiting for you", "Agent is working", …) and the total of its charges
// (`GET /v1/tasks/{task}/charges`, shown only when the hub lets the user read them, the failure in the words of the
// tab "Costs"); below them the ticket fields with "Edit" and the status choice for writers (`TaskFields`: the same
// form and requests as before, no write path of its own) and the link to the tab "Pull requests" (the linked pull
// requests are shown there only, rule E-61, ADR-642), and what the task has consumed at one glance as a link to the
// tab "Consumption" (`ConsumptionGlance`, ADR-477); the total of the charges is the link to the tab "Costs"; and
// the task's model, changed by the task's owner (a writer of an open task) with the picker of the form "New task"
// (`TaskModel`, ADR-641; the model the main session runs on is shown once, in the head of the conversation); for a
// task whose monitor exists, the monitor block with pause and resume for writers (`TaskMonitor`, ADR-940 P4); how
// the task is handled, changed by a writer of an open task (`TaskHandling`, ADR-1012); last the milestones the task
// belongs to as links (`TaskMilestones`, ADR-1049 section 9, while the hub has them on). While the head of the page
// shows the task at a glance (`screens/task/glance/`), the summary leaves out what the head shows (number, title,
// workgroup, the agent's state, creator and creation; 06-web.md section 12.3b), and the consumption line leaves out the
// runtime and the total of the charges is left out (the head shows them as "Runtime" and "Cost so far",
// `charges.ts`). Creation and last change are
// relative times with the exact local time on demand (calm pages C7: never milliseconds).
// Readers see everything read-only. It is the first tab and the default: the plain link
// of a task opens it (the owner's decision of 2026-12-02, ADR-105 addendum); the task list links here (`?tab=details`)
// as well, "Claude Code" and "Chat" follow it. The fields stack in one column on a phone
// and wrap long values, so the tab never scrolls sideways.
import { type ReactNode, useId } from 'react';
import { Link } from 'react-router-dom';
import { formatRuntime, formatUsd } from '../../../core/billing/billing';
import { parseTime } from '../../../core/encoding/time';
import { formatNumber } from '../../../core/i18n';
import { TimeLabel } from '../../calm/TimeLabel';
import '../../../core/i18n/lazy/consumption';
import { formatBytes, formatDuration } from '../../../core/monitoring/units';
import { useConsumption } from '../consumption/ConsumptionTab';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Directory } from '../../../core/tasks/directory';
import { lastChange } from '../../../core/tasks/details';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { TaskMilestones } from '../../milestones/TaskMilestones';
import { knownPersonName } from '../../names/names';
import type { TaskTabProps } from '../../registries/task-tabs';
import { AgentStateLine } from '../../screens/home/AgentStateLine';
import { useGlanceShown } from '../../screens/task/glance/context';
import { TaskFields } from '../../screens/task/TaskFields';
import { useDirectory, useOrgView, useOwner, useTitle } from '../../screens/tasks/hooks';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/tasks';
import { TaskHandling } from './TaskHandling';
import { TaskModel } from './TaskModel';
import { AgentCard } from './AgentCard';
import { TaskLabels } from '../../screens/task/TaskLabels';
import { TaskMonitor } from './TaskMonitor';
import { chargesLink, HIDDEN, useTaskCharges } from './charges';
import { WorkDetails } from '../../screens/task/work/WorkDetails';
import { useWorkOn } from '../../work/hooks';
import { useTaskLabel } from '../../work/TaskName';
import '../../../core/i18n/lazy/tickets';
import {
  BUTTON,
  CARD,
  CARD_HEAD,
  CARD_TITLE,
  COLUMNS,
  FACT_LABEL,
  FACT_VALUE,
  FACTS,
  LINK,
} from '../../screens/task/look';

/** One field of the summary: its label and value. */
function Item({
  label,
  testId,
  state,
  children,
}: {
  readonly label: string;
  readonly testId: string;
  readonly state?: string | undefined;
  readonly children: ReactNode;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <dt className={FACT_LABEL}>{label}</dt>
      <dd className={FACT_VALUE} data-testid={testId} data-state={state}>
        {children}
      </dd>
    </div>
  );
}

/**
 * The total of the task's charges with a link to the tab "Costs" (module comment, `charges.ts`), with "Reload" after a
 * failure.
 */
function ChargesTotal({ row }: { readonly row: TaskRow }) {
  const { t, locale } = useI18n();
  const reason = useReason();
  const { task_id: taskId, org_id: orgId } = row;
  const [charges, again] = useTaskCharges(row);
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
          <button type="button" className={BUTTON} onClick={again} data-testid="task.details.charges.reload">
            {t('billing.reload')}
          </button>
        </span>
      )}
      {charges.status === 'ready' && (
        <Link
          className="inline-flex min-h-11 min-w-11 items-center text-blue-800 hover:underline"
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
  // the head with the task at a glance shows the runtime: not again here
  const glance = useGlanceShown();
  if (read.status === 'error' && HIDDEN.has(read.code)) return null;
  return (
    <Item label={t('consumption.glance.label')} testId="task.details.consumption" state={read.status}>
      {read.status === 'loading' && t('consumption.loading')}
      {read.status === 'error' && (
        <span className="flex flex-col items-start gap-1">
          <span role="alert" data-code={read.code}>
            {t('consumption.load-failed', { reason: reason(read.code) })}
          </span>
          <button type="button" className={BUTTON} onClick={again} data-testid="task.details.consumption.reload">
            {t('consumption.reload')}
          </button>
        </span>
      )}
      {read.status === 'ready' && (
        <Link
          className="inline-flex min-h-11 items-center text-blue-800 hover:underline"
          to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=consumption`}
          data-testid="task.details.consumption.link"
        >
          {t(glance ? 'consumption.glance.rest' : 'consumption.glance', {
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
 * (`ConsumptionGlance`; module comment). `work`: the tab in two columns (work management, WM-08), whose detail column
 * names the creator, and the number of a task it names by its handle, and whose status shows the agent's state beside
 * it - not again here. */
function Summary({
  row,
  directory,
  work = false,
}: {
  readonly row: TaskRow;
  readonly directory: Directory;
  readonly work?: boolean;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const title = useTitle(row);
  const owner = useOwner(row);
  const now = useNow(false);
  const record = useStore((state) => state.attention.rows[row.task_id] ?? null, app.store);
  const agent = record?.agent_state;
  const changed = lastChange(row);
  // the head of the page shows the task at a glance: its fields are not repeated here (06-web.md section 12.3b)
  const glance = useGlanceShown();
  // in two columns the detail column names a task without a key by its handle `#<number>`: not again here
  const label = useTaskLabel(row);
  const handled = work && label !== null && label.kind === 'handle';
  return (
    <section className={CARD} aria-labelledby={id} data-testid="task.details.summary">
      <div className={CARD_HEAD}>
        <h2 id={id} className={CARD_TITLE}>
          {t('task.details.activity')}
        </h2>
      </div>
      {/* one value below the other on a phone, two side by side from `sm`, three in the wide left column */}
      <dl className={`${FACTS} px-4 pb-4 [@container_(min-width:1100px)]:grid-cols-3`}>
        {!glance && (
          <>
            {!handled && (
              <Item label={t('task.details.number')} testId="task.details.number">
                {row.number === undefined ? t('tickets.panel.none') : `#${row.number}`}
              </Item>
            )}
            <Item label={t('task.details.title')} testId="task.details.title" state={title.status}>
              {title.status === 'verified' && title.text}
              {title.status === 'missing' && t('tasks.title.loading')}
              {title.status === 'unverifiable' && t('tasks.title.unverifiable', { code: title.code })}
            </Item>
            <Item label={t('task.details.workgroup')} testId="task.details.workgroup">
              {directory.workgroups.get(row.wg_id) ?? t('names.workgroup.unknown')}
            </Item>
            {!work && (
              <Item label={t('task.details.agent')} testId="task.details.agent" state={agent}>
                {/* the one state in the words of the start page's card (06-web.md section 4.0) */}
                <AgentStateLine attention={record} now={now} testId="task.details.agent" />
              </Item>
            )}
            {!work && (
              <Item label={t('task.details.created-by')} testId="task.details.created-by">
                {knownPersonName(t, directory, owner) ?? t('tasks.owner.unknown')}
              </Item>
            )}
            <Item label={t('task.details.created')} testId="task.details.created">
              <TimeLabel at={parseTime(row.created_at)} testId="task.details.created.time" />
            </Item>
          </>
        )}
        <Item label={t('task.details.changed')} testId="task.details.changed">
          {/* the hub's `last_change_at`; an older hub sends none */}
          {changed === null ? (
            t('tickets.panel.none')
          ) : (
            <TimeLabel at={parseTime(changed)} testId="task.details.changed.time" />
          )}
        </Item>
        {/* with the glance the head shows the charges total as "Cost so far" */}
        {!glance && <ChargesTotal row={row} />}
        <ConsumptionGlance row={row} />
      </dl>
    </section>
  );
}

export function DetailsTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const row = useStore((state) => state.tasks.tasks[taskId], app.store);
  const { state, userId } = useOrgView(orgId);
  const directory = useDirectory(orgId, state !== null);
  const work = useWorkOn();
  if (row === undefined)
    return (
      <p className="text-sm text-gray-600" data-testid="task.details.loading">
        {t('task.loading')}
      </p>
    );
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const open = writer && row.state !== 'closed';
  // the side column of the design (the prototype's `pages/task.js`): the card "Agent" - the model, how the task is
  // handled (ADR-1012; only while the hub has the feature on), its main session and its monitor - and the card "Labels"
  const rest = (
    <>
      <AgentCard
        row={row}
        model={<TaskModel row={row} writer={open} />}
        handling={<TaskHandling row={row} writer={open} />}
        monitor={<TaskMonitor row={row} writer={open} />}
      />
      <TaskLabels row={row} writer={writer} />
      {/* the linked pull requests are the tab "Pull requests", their one place on the task page (rule E-61, ADR-642):
          here the way to it */}
      <Link
        className={`${LINK} self-start text-sm`}
        to={`/o/${encodeURIComponent(orgId)}/t/${encodeURIComponent(taskId)}?tab=pulls`}
        data-testid="task.details.pulls"
      >
        {t('pulls.tab')}
      </Link>
      {/* the milestones the task belongs to, as links to their one place (ADR-1049 section 9) */}
      <TaskMilestones org={orgId} task={taskId} />
    </>
  );
  // work management on: the tab in two columns (ADR-906 section 10; WM-08), with the same parts
  if (work) return <WorkTab row={row} writer={writer} directory={directory} rest={rest} />;
  // the design's two columns from 1100 px of content (the prototype's `pages/task.js`): the task itself ("About this
  // task") and its activity on the left, its agent, its labels and the ways to its other places on the right; one
  // column below
  return (
    <div className={COLUMNS} data-testid="task.details" data-writer={writer}>
      <div className="grid min-w-0 content-start gap-6">
        <TaskFields row={row} writer={writer} directory={directory} about />
        <Summary row={row} directory={directory} />
      </div>
      <div className="grid min-w-0 content-start gap-6">{rest}</div>
    </div>
  );
}

/** The tab in two columns while work management is on (`screens/task/work/WorkDetails.tsx`). */
function WorkTab({
  row,
  writer,
  directory,
  rest,
}: {
  readonly row: TaskRow;
  readonly writer: boolean;
  readonly directory: Directory;
  readonly rest: ReactNode;
}) {
  const { app } = useAppEnv();
  const now = useNow(false);
  const record = useStore((state) => state.attention.rows[row.task_id] ?? null, app.store);
  return (
    <WorkDetails
      row={row}
      writer={writer}
      directory={directory}
      agent={<AgentStateLine attention={record} now={now} testId="task.details.agent" />}
      fields={(after) => <TaskFields row={row} writer={writer} directory={directory} content={after} about />}
      summary={<Summary row={row} directory={directory} work />}
      rest={rest}
    />
  );
}
