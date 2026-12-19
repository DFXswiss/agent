// The task at a glance on the task page (`GET /v1/tasks/{task}/glance`, contracts/changes/TASK-GLANCE.md; the owner's
// wish of 2026-12-14: "a modern, clear presentation of the task and its current state"), placed as the DFX Work design
// places each part (the prototype's `pages/task.js`; 06-web.md section 5.1e):
//
// - the head stays the design's head - the title, the sub-line with the task's number, its workgroup and its pull
//   requests (`TaskHeadLine.tsx`, the glance's pull requests while it is read), and the state ring with the task menu;
// - whether it needs a decision: a waiting question or approval stands right below the head, before the tabs, with its
//   answer field or "Approve" / "Decline" for writers (the controls of the start page, `Actions`; readers see the
//   question and whom it waits for) - `GlanceWaiting`;
// - what it does now: the hub's state line in the card "Agent" and the last step as a link to its operation in the card
//   "Activity" of the tab "Details" (`GlanceLastStep`), the runtime and the cost so far there as well (its figures),
//   the model in the card "Agent" (`TaskModel`) and the subagents at work beside its main session (`GlanceSubagents`);
// - its pull requests as cards on the tab "Pull requests" (`GlancePulls`), the first ten and "Show all {n}".
//
// Every value is the hub's (the glance, the task row and the attention record in the store); the client derives no
// state. A glance read that failed after an earlier one says so below the head with "Try again" (`GlanceRefresh`).
import { useId } from 'react';
import { Link } from 'react-router-dom';
import { parseTime } from '../../../../core/encoding/time';
import '../../../../core/i18n/lazy/glance';
import type { AttentionRow } from '../../../../core/store/slices/attention';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import type { Directory } from '../../../../core/tasks/directory';
import type { Glance } from '../../../../core/tasks/glance';
import { TimeLabel } from '../../../calm/TimeLabel';
import { operationLink, useTypeLabel } from '../../../chat-items/operation/Card';
import { useI18n } from '../../../i18n';
import { knownPersonName } from '../../../names/names';
import { Actions, Question } from '../../home/Actions';
import { RingMark } from '../../../calm/ring';
import { CARD } from '../../../calm/Card';
import { BUTTON } from '../look';

/** The question of an `answer` / `approve` record (the only ones with a text of the agent). */
const ASKING = new Set(['answer', 'approve']);

/** The newest operation of the task, as a link to it on the tab "Operations" (module comment). */
export function GlanceLastStep({ row, glance }: { readonly row: TaskRow; readonly glance: Glance }) {
  const { t } = useI18n();
  const typeLabel = useTypeLabel();
  const step = glance.last_step;
  if (step === null) return <span data-testid="glance.step.none">{t('glance.step.none')}</span>;
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2" data-testid="glance.step">
      <Link
        className="inline-flex min-h-11 items-center font-medium text-blue-800 hover:underline md:min-h-0"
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
    </span>
  );
}

/** The subagents at work of the task, "3 of 5" (module comment); nothing while it has none. */
export function GlanceSubagents({ glance }: { readonly glance: Glance }) {
  const { t } = useI18n();
  const { active, total } = glance.subagents;
  if (total === 0) return null;
  return (
    <span className="text-sm text-gray-600" data-testid="glance.subagents" data-active={active} data-total={total}>
      {`${t('glance.subagents')} `}
      <span className="font-mono text-xs">{t('glance.subagents.value', { active, total })}</span>
    </span>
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

/** What the task waits for, with its next step right there (module comment); nothing while it waits for nobody. */
export function GlanceWaiting({ row, glance, attention, userId, writer, assign, directory }: WaitingProps) {
  const { t } = useI18n();
  const id = useId();
  const waiting = glance.waiting;
  if (waiting === null) return null;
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
      className={`${CARD} flex flex-col gap-4 p-4`}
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

/** A later read of the glance that failed: the page says that what it shows is not current, with "Try again". */
export function GlanceRefresh({ failed, again }: { readonly failed: string | null; readonly again: () => void }) {
  const { t, error } = useI18n();
  if (failed === null) return null;
  return (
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
  );
}
