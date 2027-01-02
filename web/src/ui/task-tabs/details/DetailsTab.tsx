// Tab "Details" of a task (06-web.md section 5.2b): the task itself as a ticket – everything the platform knows about
// the task as an object, not its terminal, chat or sessions; its number, title and workgroup are the page's head. On
// the left the ticket fields with "Edit" and the status choice for writers (`TaskFields`, "About this task": the same
// form and requests as before, no write path of its own) and the card "Activity": who created the task and when, its
// last change, its runtime, with the task at a glance its last step as a link to its operation (`GlanceLastStep`),
// the total of its charges (`GET /v1/tasks/{task}/charges`, shown only when the hub lets the user read them, the
// failure in the words of the tab "Costs"; the link to the tab "Costs") and what the task has consumed at one glance
// as a link to the tab "Consumption" (`ConsumptionGlance`, ADR-477). On the right the card "Agent": the task's main
// agent with "Rename" and the one state of the task (`AgentStateLine`, the same words as the card of the start page:
// "Result ready – waiting for you", "Agent is working", …), the task's model, changed by the task's owner (a writer of
// an open task) with the picker of the form "New task" (`TaskModel`, ADR-641; the model the main session runs on is
// shown once, in the head of the conversation), how the task is handled (`TaskHandling`, ADR-1012), its main session
// with the subagents at work, for a task whose monitor exists the monitor block with pause and resume for writers
// (`TaskMonitor`, ADR-940 P4), and what the agent is set to (combination, GitHub identity, rights profile, working
// modes; `TaskAgentParts.tsx`); then the card "Merge after Review 1" with the admin's release of the task's pull requests
// (`merges/MergeAfter.tsx`, ADR-1153), the card "Labels" and the milestones the task belongs to as links
// (`TaskMilestones`, ADR-1049 section 9, while the hub has them on), and the card "To-dos" of the task's to-do list
// (`TaskTodos`, pull-request-records.md, while the hub has `task_todos` on). The linked pull requests are the head's sub-line
// and the tab "Pull requests" (rule E-61, ADR-642). Creation and last change are
// relative times with the exact local time on demand (calm pages C7: never milliseconds).
// Readers see everything read-only. It is the first tab and the default: the plain link
// of a task opens it (the owner's decision of 2026-12-02, ADR-105 addendum); the task list links here (`?tab=details`)
// as well, "Claude Code" and "Chat" follow it. The fields stack in one column on a phone
// and wrap long values, so the tab never scrolls sideways.
import { type ReactNode, useId } from 'react';
import { Link } from 'react-router-dom';
import { formatUsd } from '../../../core/billing/billing';
import { parseTime } from '../../../core/encoding/time';
import { formatNumber } from '../../../core/i18n';
import { TimeLabel } from '../../calm/TimeLabel';
import '../../../core/i18n/lazy/consumption';
import { formatBytes, formatDuration } from '../../../core/monitoring/units';
import { useConsumption } from '../consumption/ConsumptionTab';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Directory } from '../../../core/tasks/directory';
import { lastChange } from '../../../core/tasks/details';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { TaskMergeAfter } from '../../merges/MergeAfter';
import { TaskMilestones } from '../../milestones/TaskMilestones';
import { TaskTodos } from '../../records/TaskTodos';
import { knownPersonName } from '../../names/names';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useGlanceNow } from '../../screens/task/glance/context';
import { GlanceLastStep } from '../../screens/task/glance/TaskGlance';
import { TaskAgentLines, TaskAgentSettings, useTaskRuntime } from '../../screens/task/TaskAgentParts';
import { TaskFields } from '../../screens/task/TaskFields';
import { useDirectory, useOrgView, useOwner } from '../../screens/tasks/hooks';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/glance';
import '../../../core/i18n/lazy/tasks';
import { TaskCompaction } from './TaskCompaction';
import { TaskHandling } from './TaskHandling';
import { TaskModel } from './TaskModel';
import { AgentCard } from './AgentCard';
import { TaskLabels } from '../../screens/task/TaskLabels';
import { TaskMonitor } from './TaskMonitor';
import { chargesLink, HIDDEN, useTaskCharges } from './charges';
import { WorkDetails } from '../../screens/task/work/WorkDetails';
import { useWorkOn } from '../../work/hooks';
import '../../../core/i18n/lazy/tickets';
import { Card } from '../../calm/Card';
import { BUTTON, COLUMNS, FACT_LABEL, FACT_VALUE, FACTS } from '../../screens/task/look';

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
 * What the task has consumed at one glance (ADR-477), as the design's figure: its tokens as the link to the tab
 * "Consumption" with the breakdown (where the USD equivalent and the comparison value stand), below it quiet and
 * monospace the CPU core time, the memory peak ("not measured" when never measured) and the number of its sessions;
 * read like the tab (`useConsumption`), left out when the hub refuses it with `forbidden` or `not_found`.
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
          <button type="button" className={BUTTON} onClick={again} data-testid="task.details.consumption.reload">
            {t('consumption.reload')}
          </button>
        </span>
      )}
      {read.status === 'ready' && (
        // the design's figure: the tokens as the link, the core time, the memory peak and the sessions quiet below it
        <span className="flex min-w-0 flex-col items-start gap-1">
          <Link
            className="inline-flex min-h-11 items-center text-blue-800 hover:underline md:min-h-0"
            to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=consumption`}
            data-testid="task.details.consumption.link"
          >
            {t('consumption.glance.tokens', { tokens: formatNumber(read.found.total.tokens, locale) })}
          </Link>
          <span className="font-mono text-xs text-gray-500" data-testid="task.details.consumption.quiet">
            {[
              read.found.total.cpu === null
                ? t('consumption.glance.cpu.none')
                : t('consumption.glance.core', { core: formatDuration(read.found.total.cpu.coreSeconds) }),
              read.found.total.memory === null
                ? t('consumption.glance.memory.none')
                : t('consumption.glance.peak', { memory: formatBytes(read.found.total.memory.peakBytes, locale) }),
              t(read.found.total.sessions === 1 ? 'consumption.glance.sessions.one' : 'consumption.glance.sessions', {
                count: formatNumber(read.found.total.sessions, locale),
              }),
            ].join(' · ')}
          </span>
        </span>
      )}
    </Item>
  );
}

/** Who created the task and when, its last change, its runtime, its last step (with the glance), the charges and what
 * the task has consumed (`ConsumptionGlance`; module comment) - the card "Activity" of the design. Its number,
 * workgroup and title are the page's head, the agent's state is the card "Agent". `work`: the tab in two columns (work
 * management, WM-08), whose detail column names the creator - not again here. */
function Summary({
  row,
  directory,
  work = false,
}: {
  readonly row: TaskRow;
  readonly directory: Directory;
  readonly work?: boolean;
}) {
  const { t } = useI18n();
  const id = useId();
  const owner = useOwner(row);
  const changed = lastChange(row);
  const runtime = useTaskRuntime(row);
  const glance = useGlanceNow();
  return (
    <Card title={t('task.details.activity')} titleId={id} headBelow={16} testId="task.details.summary">
      {/* one value below the other on a phone, two side by side from `sm`, three in the wide left column */}
      <dl className={`${FACTS} px-4 pb-4 [@container_(min-width:1100px)]:grid-cols-3`}>
        {!work && (
          <Item label={t('task.details.created-by')} testId="task.details.created-by">
            {knownPersonName(t, directory, owner) ?? t('tasks.owner.unknown')}
          </Item>
        )}
        <Item label={t('task.details.created')} testId="task.details.created">
          <TimeLabel at={parseTime(row.created_at)} testId="task.details.created.time" />
        </Item>
        <Item label={t('task.details.changed')} testId="task.details.changed">
          {/* the hub's `last_change_at`; an older hub sends none */}
          {changed === null ? (
            t('tickets.panel.none')
          ) : (
            <TimeLabel at={parseTime(changed)} testId="task.details.changed.time" />
          )}
        </Item>
        {runtime !== null && (
          <Item label={t('glance.runtime')} testId="task.runtime">
            <span className="font-mono text-xs">{runtime}</span>
          </Item>
        )}
        {glance !== null && (
          <Item label={t('glance.step')} testId="task.details.step">
            <GlanceLastStep row={row} glance={glance} />
          </Item>
        )}
        <ChargesTotal row={row} />
        <ConsumptionGlance row={row} />
      </dl>
    </Card>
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
  // the side column of the design (the prototype's `pages/task.js`): the card "Agent" - the agent with its state line,
  // the model, how the task is handled (ADR-1012; only while the hub has the feature on), when its main session
  // compacts its conversation (ADR-5798), that session, its
  // monitor and what the agent is set to (`TaskAgentParts.tsx`) - and the card "Labels"; the linked pull requests are
  // the head's sub-line and the tab "Pull requests" (rule E-61, ADR-642)
  const rest = (
    <>
      <AgentCard
        row={row}
        agent={<TaskAgentLines row={row} writer={writer} />}
        model={<TaskModel row={row} writer={open} />}
        handling={<TaskHandling row={row} writer={open} />}
        compaction={<TaskCompaction row={row} />}
        monitor={<TaskMonitor row={row} writer={open} />}
        settings={<TaskAgentSettings row={row} writer={writer} directory={directory} />}
      />
      {/* whether an admin released the task's pull requests to merge after Review 1 (ADR-1153) */}
      <TaskMergeAfter row={row} />
      <TaskLabels row={row} writer={writer} />
      {/* the milestones the task belongs to, as links to their one place (ADR-1049 section 9) */}
      <TaskMilestones org={orgId} task={taskId} />
      {/* the task's to-dos, while the hub has the switch `task_todos` on (pull-request-records.md) */}
      <TaskTodos org={orgId} wg={row.wg_id} task={taskId} writer={writer} />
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
        <TaskFields row={row} writer={writer} directory={directory} />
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
  return (
    <WorkDetails
      row={row}
      writer={writer}
      directory={directory}
      fields={(after, facts) => (
        <TaskFields row={row} writer={writer} directory={directory} content={after} facts={facts} />
      )}
      summary={<Summary row={row} directory={directory} work />}
      rest={rest}
    />
  );
}
