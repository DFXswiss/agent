// The head of the task page with the task at a glance (`GET /v1/tasks/{task}/glance`, contracts/changes/TASK-GLANCE.md;
// the owner's wish of 2026-12-14: "a modern, clear presentation of the task and its current state"). Without scrolling
// and without the chat it answers, in this order:
//
// 1. what the task is: where it belongs (organization, workgroup, its number), its title, who started it and when;
// 2. whether it needs a decision: a waiting question or approval is the most prominent part of the page, with its
//    answer field or "Approve" / "Decline" right there for writers (the controls of the start page, `Actions`; readers
//    see the question and whom it waits for);
// 3. what it does now: the one state word of the glance (working, waiting, done, failed) with an icon, since when,
//    the hub's precise state line (`AgentStateLine`) and the last step as a link to the operation;
// 4. its figures: runtime, cost so far (what the task really cost: the total of its charges, the link to the tab
//    "Costs"; a calm word while it is read or not available, never another figure), the model as a link to its one
//    place (`ModelLink`: the head of the conversation, or the tab "Details" before a main session) and the subagents
//    at work;
// 5. its pull requests (`GlancePulls`) with their state and conflict state, the first ten and "Show all {n}" to their
//    full list; while the head is shown it is the one place of both for the pull requests it lists (`GlanceListed`).
//
// Every value is the hub's (the glance, the task row and the attention record in the store); the client derives no
// state. The chat, the operations and every other tab stay below, unchanged (calm pages: the overview first, the
// details on request). A glance read that failed after an earlier one says so with "Try again".
import { type ReactNode, useId } from 'react';
import { Link } from 'react-router-dom';
import { formatUsd } from '../../../../core/billing/billing';
import { exactTime } from '../../../../core/calm/time';
import { modelName } from '../../../../core/chat/claude';
import { parseTime } from '../../../../core/encoding/time';
import { localTimeZone } from '../../../../core/i18n';
import '../../../../core/i18n/lazy/glance';
import { formatDuration } from '../../../../core/monitoring/units';
import { runtimeRuns, runtimeSeconds } from '../../../../core/sessions/runtime';
import type { AttentionRow } from '../../../../core/store/slices/attention';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import type { Directory } from '../../../../core/tasks/directory';
import type { Glance, GlanceState } from '../../../../core/tasks/glance';
import { CLOCK_MS, TimeLabel } from '../../../calm/TimeLabel';
import type { Tone } from '../../../calm/tone';
import { operationLink, useTypeLabel } from '../../../chat-items/operation/Card';
import { useNow } from '../../../countdown/useNow';
import { useI18n } from '../../../i18n';
import { knownPersonName } from '../../../names/names';
import { chargesLink, useTaskCharges } from '../../../task-tabs/details/charges';
import { RUNTIME_TICK_MS } from '../../../task-tabs/sessions/SessionsTab';
import { Actions, Question } from '../../home/Actions';
import { AgentStateLine } from '../../home/AgentStateLine';
import { useOwner } from '../../tasks/hooks';
import { durationLabel } from '../../tasks/TaskItem';
import { GlancePulls } from './GlancePulls';
import { type IconName, Pill } from './marks';
import { RingMark } from '../../../calm/ring';
import { BUTTON } from '../look';

const STATE_MARK: Readonly<Record<GlanceState, readonly [Tone, IconName]>> = {
  working: ['busy', 'run'],
  waiting: ['warn', 'pause'],
  done: ['good', 'check'],
  failed: ['bad', 'cross'],
};

/** The question of an `answer` / `approve` record (the only ones with a text of the agent). */
const ASKING = new Set(['answer', 'approve']);

/** "for 12 min": how long the task is in its state; the exact local time on demand, by keyboard and touch (C7). */
function Since({ at }: { readonly at: string }) {
  const { t, locale } = useI18n();
  const now = useNow(true, CLOCK_MS);
  const id = useId();
  const since = parseTime(at);
  return (
    <details className="group text-sm text-gray-600" data-testid="glance.since">
      <summary
        className="inline-flex min-h-11 cursor-pointer list-none items-center rounded underline decoration-gray-400 decoration-dotted underline-offset-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
        aria-describedby={id}
      >
        {t('glance.since', { duration: durationLabel(locale, now - since) })}
      </summary>
      <span id={id} className="text-gray-600" data-testid="glance.since.exact">
        {t('glance.since.exact', { time: exactTime(since, { locale, timeZone: localTimeZone() }) })}
      </span>
    </details>
  );
}

/** One figure of the task: its label and value. */
function Figure({
  label,
  testId,
  children,
}: {
  readonly label: string;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <dt className="text-xs text-gray-500">{label}</dt>
      <dd className="min-w-0 text-sm text-gray-900 [overflow-wrap:anywhere]" data-testid={testId}>
        {children}
      </dd>
    </div>
  );
}

/** What the task really cost: the total of its charges as a link to the tab "Costs", else a calm word (`charges.ts`). */
function Cost({ row }: { readonly row: TaskRow }) {
  const { t, locale } = useI18n();
  const [charges] = useTaskCharges(row);
  return (
    <span data-testid="glance.cost.value" data-state={charges.status}>
      {charges.status === 'ready' ? (
        <Link
          className="inline-flex min-h-11 min-w-11 items-center font-medium text-blue-800 hover:underline"
          to={chargesLink(row.org_id, row.task_id)}
          data-testid="glance.cost.link"
        >
          {formatUsd(charges.micro, locale)}
        </Link>
      ) : (
        <span className="font-normal text-gray-600">
          {t(charges.status === 'loading' ? 'glance.cost.loading' : 'glance.cost.none')}
        </span>
      )}
    </span>
  );
}

/**
 * The model as a link to its one place (06-web.md section 12.3b: "at most a link to it, whose label may be the one
 * figure of the place it leads to", as "Cost so far" is): the model of the main session, linked to the head of the
 * conversation (the tab "Chat"); without a main session the model chosen for the task, linked to the tab "Details".
 */
function ModelLink({ row, glance }: { readonly row: TaskRow; readonly glance: Glance }) {
  const { t } = useI18n();
  const session = row.main_session_id !== null;
  const base = `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`;
  return (
    <Link
      className="inline-flex min-h-11 min-w-11 items-center font-medium text-blue-800 hover:underline"
      to={session ? `${base}?tab=chat` : `${base}?tab=details`}
      data-testid="glance.model.link"
      data-place={session ? 'chat' : 'details'}
    >
      {glance.model_id === null ? t('glance.model.default') : modelName(glance.model_id)}
    </Link>
  );
}

function Figures({ row, glance }: { readonly row: TaskRow; readonly glance: Glance }) {
  const { t } = useI18n();
  const now = useNow(runtimeRuns(row), RUNTIME_TICK_MS);
  const seconds = runtimeSeconds(row, now);
  const { active, total } = glance.subagents;
  return (
    <dl
      className="grid grid-cols-2 gap-x-6 gap-y-4 border-t border-gray-200 pt-4 sm:grid-cols-4"
      aria-label={t('glance.facts')}
      data-testid="glance.facts"
    >
      <Figure label={t('glance.runtime')} testId="glance.runtime">
        {seconds === null ? t('glance.runtime.none') : formatDuration(seconds)}
      </Figure>
      <Figure label={t('glance.cost')} testId="glance.cost">
        <Cost row={row} />
      </Figure>
      <Figure label={t('glance.model')} testId="glance.model">
        <ModelLink row={row} glance={glance} />
      </Figure>
      <Figure label={t('glance.subagents')} testId="glance.subagents">
        <span data-active={active} data-total={total}>
          {total === 0 ? t('glance.subagents.none') : t('glance.subagents.value', { active, total })}
        </span>
      </Figure>
    </dl>
  );
}

/** The newest operation of the task, as a link to it on the tab "Operations". */
function LastStep({ row, glance }: { readonly row: TaskRow; readonly glance: Glance }) {
  const { t } = useI18n();
  const typeLabel = useTypeLabel();
  const step = glance.last_step;
  return (
    <p className="flex min-w-0 flex-wrap items-center gap-x-2 text-sm text-gray-700" data-testid="glance.step">
      <span className="text-gray-600">{t('glance.step')}</span>
      {step === null ? (
        <span data-testid="glance.step.none">{t('glance.step.none')}</span>
      ) : (
        <>
          <Link
            className="inline-flex min-h-11 items-center font-medium text-blue-800 hover:underline"
            to={operationLink(row.org_id, row.task_id, step.operation_id)}
            data-testid="glance.step.link"
            data-type={step.type}
          >
            {typeLabel(step.type)}
          </Link>
          <span data-testid="glance.step.state" data-state={step.state}>
            {t(`operations.state.${step.state}`)}
          </span>
          <TimeLabel at={parseTime(step.at)} testId="glance.step.at" />
        </>
      )}
    </p>
  );
}

export interface WaitingProps {
  readonly row: TaskRow;
  readonly glance: Glance;
  /** The task's attention record: the store's (live), else the glance's. */
  readonly attention: AttentionRow | null;
  readonly userId: string | null;
  readonly writer: boolean;
  /** The user may assign a computer to the task's workgroup. */
  readonly assign: boolean;
  readonly directory: Directory;
}

/** What the task waits for, with its next step right there (module comment, point 2). */
function Waiting({ row, glance, attention, userId, writer, assign, directory }: WaitingProps) {
  const { t } = useI18n();
  const id = useId();
  const waiting = glance.waiting!;
  const action = waiting.action;
  const waitsFor = attention?.waits_for ?? null;
  const person =
    waitsFor === null
      ? null
      : waitsFor === userId
        ? t('glance.waiting.you')
        : t('glance.waiting.for', { name: knownPersonName(t, directory, waitsFor) ?? t('tasks.owner.unknown') });
  const controls = writer && attention !== null && attention.next_action !== null;
  return (
    <section
      className="flex min-w-0 flex-col gap-4 rounded-xl border border-gray-200 bg-white p-4"
      aria-labelledby={id}
      data-testid="glance.waiting"
      data-action={action ?? ''}
      data-reason={waiting.reason}
    >
      <div className="flex min-w-0 items-start gap-2">
        {/* the design's one status marker: the waiting ring before the question (no disc, no colour surface) */}
        <span className="flex h-7 shrink-0 items-center" aria-hidden="true">
          <RingMark kind="wait" />
        </span>
        <div className="flex min-w-0 flex-col gap-1">
          {/* the kind of the part, for a screen reader before its title (no line above a heading) */}
          <p className="sr-only">{t('glance.waiting.label')}</p>
          <h2
            id={id}
            className="text-lg font-bold tracking-tight text-gray-900 [overflow-wrap:anywhere]"
            data-testid="glance.waiting.title"
          >
            {t(`glance.waiting.title.${action ?? 'other'}`)}
          </h2>
          <p className="flex flex-wrap items-center gap-x-1 text-sm text-gray-600">
            {person !== null && (
              <span data-testid="glance.waiting.person">
                {person}
                {' · '}
              </span>
            )}
            <span>{t('glance.waiting.since')}</span>
            <TimeLabel at={parseTime(waiting.since)} testId="glance.waiting.since" />
          </p>
        </div>
      </div>
      {controls ? (
        <div className="-mx-2">
          <Actions
            key={attention.seq}
            org={row.org_id}
            task={row}
            row={attention}
            action={attention.next_action!}
            assign={assign}
            owner={row.owner_id === userId}
          />
        </div>
      ) : (
        attention !== null && action !== null && ASKING.has(action) && <Question task={row} row={attention} />
      )}
    </section>
  );
}

/** The state of the task now (module comment, point 3) with its figures. */
function State({
  row,
  glance,
  attention,
  failed,
  again,
}: {
  readonly row: TaskRow;
  readonly glance: Glance;
  readonly attention: AttentionRow | null;
  readonly failed: string | null;
  readonly again: () => void;
}) {
  const { t, error } = useI18n();
  const id = useId();
  const now = useNow(false);
  const [tone, icon] = STATE_MARK[glance.state];
  return (
    <section
      className="flex min-w-0 flex-col gap-4 rounded-xl border border-gray-200 bg-white p-4"
      aria-labelledby={id}
      data-testid="glance.state"
      data-state={glance.state}
    >
      <h2 id={id} className="sr-only">
        {t('glance.state.heading')}
      </h2>
      <div className="flex min-w-0 flex-col gap-2">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <Pill tone={tone} icon={icon} large testId="glance.state.word" code={glance.state}>
            {t(`glance.state.${glance.state}`)}
          </Pill>
          <Since at={glance.state_since} />
        </div>
        {/* the hub's precise words of the state ("Result ready – waiting for you", "Failed · …") */}
        <span className="text-sm text-gray-700" data-testid="task.state" data-state={row.state}>
          <AgentStateLine attention={attention} now={now} testId="task.agent" />
        </span>
        <LastStep row={row} glance={glance} />
      </div>
      <Figures row={row} glance={glance} />
      {failed !== null && (
        <div
          className="flex flex-wrap items-center gap-2 text-sm"
          role="alert"
          data-testid="glance.failed"
          data-code={failed}
        >
          <span className="text-red-800">{t('glance.refresh.failed', { reason: error(failed).title })}</span>
          <button type="button" className={BUTTON} onClick={again} data-testid="glance.retry">
            {t('glance.refresh.retry')}
          </button>
        </div>
      )}
    </section>
  );
}

export interface TaskGlanceProps extends WaitingProps {
  readonly failed: string | null;
  readonly again: () => void;
  /** The title (the page's `h1`), as the page reads it. */
  readonly heading: ReactNode;
  /** Below the title: "Renamed by session", the task's agent. */
  readonly under: ReactNode;
  /** Beside the title: the task menu for writers. */
  readonly menu: ReactNode;
  /** Below the state: the rest of the head as it was (placement, agent, identity, modes). */
  readonly rest: ReactNode;
}

/** The head of the task page (module comment). */
export function TaskGlance(props: TaskGlanceProps) {
  const { row, glance, attention, failed, again, heading, under, menu, rest, directory } = props;
  const { t } = useI18n();
  // the starter from the verified log, as the tab "Details" names it (never the hub's claim alone)
  const owner = knownPersonName(t, directory, useOwner(row)) ?? t('tasks.owner.unknown');
  const workgroup = directory.workgroups.get(row.wg_id) ?? t('names.workgroup.unknown');
  return (
    <div className="flex min-w-0 flex-col gap-6" data-testid="glance" data-state={glance.state}>
      <header className="grid min-w-0 grid-cols-1 items-start gap-4 md:grid-cols-[minmax(0,1fr)_auto]">
        <div className="flex min-w-0 flex-col gap-2">
          <nav aria-label={t('glance.where')}>
            <ol className="flex flex-wrap items-center gap-x-2 text-sm text-gray-600" data-testid="glance.where">
              <li data-testid="glance.org">{directory.orgName ?? t('glance.org.unknown')}</li>
              <li aria-hidden="true">/</li>
              <li>
                <Link
                  className="inline-flex min-h-11 items-center font-medium text-blue-800 hover:underline"
                  to={`/o/${encodeURIComponent(row.org_id)}/w/${encodeURIComponent(row.wg_id)}`}
                  data-testid="glance.workgroup"
                >
                  {workgroup}
                </Link>
              </li>
              {row.number !== undefined && (
                <>
                  <li aria-hidden="true">/</li>
                  <li className="font-mono text-xs" data-testid="glance.key">
                    {t('glance.key', { number: row.number })}
                  </li>
                </>
              )}
            </ol>
          </nav>
          <h1
            className="text-[26px] font-bold leading-8 tracking-tight text-gray-900 [overflow-wrap:anywhere]"
            data-testid="task.title"
          >
            {heading}
          </h1>
          <p className="flex flex-wrap items-center gap-x-1 text-sm text-gray-600" data-testid="glance.started">
            {/* a long name without a space breaks inside: the page never scrolls sideways on a phone (06-web.md 12.3c, C12) */}
            <span className="min-w-0 [overflow-wrap:anywhere]" data-testid="glance.owner">
              {t('glance.started', { name: owner })}
            </span>
            <span aria-hidden="true">·</span>
            <TimeLabel at={parseTime(row.created_at)} testId="glance.created" />
          </p>
          {under}
        </div>
        {menu}
      </header>
      {glance.waiting !== null && <Waiting {...props} />}
      <State row={row} glance={glance} attention={attention} failed={failed} again={again} />
      <GlancePulls org={row.org_id} task={row.task_id} pulls={glance.pulls} total={glance.pulls_total} />
      {rest}
    </div>
  );
}
