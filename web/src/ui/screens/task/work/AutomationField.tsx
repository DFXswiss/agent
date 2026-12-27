// The automation of a task in the detail column (ADR-906 sections 8 and 10; work package WM-15b), a section of
// `DETAIL_SECTIONS` for the people of the task's workgroup (a support person reads none of work management: no section,
// invariant 16).
//
// - **The offer**: the newest offer of a rule to start an agent on the task (`core/work/task-automation.ts`: an open
//   offer is always the newest), with the rule by its sealed name. An open offer names whom it was made to; that person
//   (an offer to nobody: any writer) gets "Start an agent" and "Dismiss". "Start an agent" opens the start form of the
//   task page's "Start agent" (the prompt preset with the title and the description, editable): the agent is started
//   first and the offer answered `taken` only after that (decision 3 of the coordinator for WM-15b and WM-15c, ADR-906
//   "Built by WM-15a"), so no offer is taken without an agent started there. When the start is chosen and again after
//   the device step, right before the prompt goes, the offer and the task are read again: an offer no longer open or no
//   longer this reader's, or a task on which the hub no longer offers `start_agent` (it does only while the task has no
//   main session), sends nothing and closes the form, which also closes once a read of the section says so - so no
//   prompt goes to an agent started before that last read; the hub's prompts route has no condition of its own for it,
//   so the window of that one read remains. A start
//   whose answer was lost (`answerInDoubt`) is never said as failed and never sent again: the page says that the agent
//   may have been started and reads the task and the section again. Where the task's main session was created after
//   the offer (the hub's `main_session_id` and the session's `created_at`), "Answer as taken" is offered, also after a
//   reload. Where the hub does not offer `start_agent` on the task otherwise, only "Dismiss" is offered and the section
//   says that no agent can be started there now. An answered or lapsed offer is one line: who took or dismissed it, or
//   that it lapsed; a refused answer says what the offer now shows.
// - **The runs**: the newest `TASK_RUNS_SHOWN` runs of every rule on the task, newest first, each with its rule by name
//   (a link to the rule's page), its outcome in words, its step in a chain and its time; "Show all runs on this task"
//   leads to the full list (`RuleRunsScreen.tsx`, calm pages C3 and C4) where the hub names a further page - it names no
//   total of a task's runs, so the link carries no number and the page counts none (invariant 7).
// - **The reads**: the offer and the runs side by side at every visit, again after every answer, with every live
//   change of the task's row, on every notification of the reader about the task's automation (an offer or a run
//   changes no field of the row), after every reconnect or resync of the live channel, when the page is visible again
//   or the window gets the focus again, and every minute while it is visible (a rule acts after the change that
//   triggered it); one read at a time per task; what was read stays while it is read again,
//   and a failed read is said with "Read again", above what was read before. The names of the rules are read to the
//   start once the section shows a rule; a failed read of them is said once, the rules then stand as "Rule without a
//   name". Every answer is followed by a read of the section, and a refusal is said in words and read again, since the
//   offer changed meanwhile.
import { type RefObject, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { taskAction } from '../../../../core/tasks/details';
import { answerInDoubt, loadTask, PROMPT_MAX, sendErrorCode } from '../../../../core/tasks/send';
import { EMPTY_META, selectMeta, startAgent, startPrompt } from '../../../../core/tasks/tickets';
import { type Paged, readRuleNames, ruleProfile, type Run } from '../../../../core/work/automation';
import {
  agentStartedAfter,
  answerOffer,
  automationSignal,
  mayAnswer,
  type Offer,
  offerRefusal,
  readNewestOffer,
  readTaskRuns,
  TASK_RUNS_SHOWN,
} from '../../../../core/work/task-automation';
import { LiveRegion } from '../../../a11y/LiveRegion';
import { useFocusAfter } from '../../../a11y/focusAfter';
import { TimeLabel } from '../../../calm/TimeLabel';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { useStore } from '../../../hooks/useStore';
import { Info, InfoRow } from '../../../calm/Info';
import { useI18n } from '../../../i18n';
import { personName } from '../../../names/names';
import { useAppEnv } from '../../../shell/context';
import { PendingMark, RefusalBox } from '../../../work/DragDrop';
import { outcomeWord, ruleLabel } from '../../automation/words';
import { useOrgView } from '../../tasks/hooks';
import { GLANCE_REFRESH_MS } from '../glance/useGlance';
import type { DetailSectionProps } from './DetailColumn';
import { DetailItem, useSaid } from './parts';
import '../../../../core/i18n/lazy/automation';

const BUTTON =
  'inline-flex min-h-11 items-center rounded-lg border border-theme-border px-4 text-sm font-medium text-theme-text hover:bg-theme-surface-muted focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus disabled:opacity-50 md:min-h-8';
const LINK = 'min-h-11 text-sm text-theme-accent-text underline [overflow-wrap:anywhere] md:min-h-0';

/** The check before a start found the offer or the task changed: nothing is sent. */
class OfferChanged extends Error {}

/** The check before a start could not be read (`failure`, the error of the read): nothing is sent. */
class CheckFailed extends Error {
  readonly failure: unknown;

  constructor(failure: unknown) {
    super('check failed');
    this.failure = failure;
  }
}

/** What the section read: the newest offer and the first page of the runs. */
export interface TaskAutomation {
  readonly offer: Offer | null;
  readonly runs: Paged<Run>;
}

/** The section's read: the last answer (kept while it is read again) and the state of the read on its way; only a failed
 *  one has a code. */
export type AutomationRead = { readonly data: TaskAutomation | null } & (
  { readonly status: 'loading' | 'ready'; readonly code: null } | { readonly status: 'error'; readonly code: string }
);

/** The address of a rule's page (the automation pages of WM-15a). */
export const rulePagePath = (org: string, rule: string): string =>
  `/o/${encodeURIComponent(org)}/settings/automation/rules/${encodeURIComponent(rule)}`;

/** The address of the full list of a task's runs. */
export const taskRunsPath = (org: string, task: string): string =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}/rule-runs`;

/**
 * The offer and the first runs of `task`, both read side by side, at once and again whenever `live`, the reader's
 * newest notification about the task's automation (`automationSignal`) or a round of `again` changes, after every
 * reconnect or resync of the live channel, when the page is visible again or the window gets the focus again, and every
 * `GLANCE_REFRESH_MS` while it is visible (`useFreshReload` with `focus`; the glance uses the same hook and interval
 * without `focus`): a rule acts after the change that triggered it, and an offer or a run changes no field of the
 * task's row. At
 * most one read runs per task; what changes meanwhile asks for one more, started when it answers (as the tab "History"
 * reads), so reads never pile up and each answer is the newest.
 */
export function useTaskAutomation(task: string, live: string, enabled: boolean) {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  const signal = useStore((state) => automationSignal(state.notifications.rows, task), app.store);
  // the key names the request; the read is on its way while the last answer is of another key (as `useVisitRead`)
  const key = `${task}\n${live}\n${signal}\n${round}`;
  const [answer, setAnswer] = useState<{
    readonly task: string;
    readonly key: string;
    readonly data: TaskAutomation | null;
    readonly code: string | null;
  } | null>(null);
  const flight = useRef<{ readonly task: string; running: boolean; again: boolean; key: string } | null>(null);
  useEffect(() => {
    if (!enabled) return;
    if (flight.current?.task !== task) flight.current = { task, running: false, again: false, key };
    const run = flight.current;
    run.key = key;
    if (run.running) {
      run.again = true;
      return;
    }
    const read = (asked: string) => {
      run.running = true;
      void Promise.all([readNewestOffer(app.tasks, task), readTaskRuns(app.tasks, task, TASK_RUNS_SHOWN)])
        .then(
          ([offer, runs]) => ({ data: { offer, runs } as TaskAutomation, code: null }),
          (failure: unknown) => ({ data: null, code: sendErrorCode(failure) }),
        )
        .then((next) => {
          run.running = false;
          if (flight.current !== run) return;
          setAnswer((was) => ({
            task,
            key: asked,
            data: next.data ?? (was?.task === task ? was.data : null),
            code: next.code,
          }));
          if (run.again) {
            run.again = false;
            read(run.key);
          }
        });
    };
    read(key);
  }, [app, task, key, enabled]);
  useFreshReload(app.store, () => setRound((was) => was + 1), GLANCE_REFRESH_MS, { focus: true });
  // an answer of another task is never shown, also not as the earlier answer
  const mine = answer?.task === task ? answer : null;
  let read: AutomationRead;
  if (mine === null || mine.key !== key) read = { data: mine?.data ?? null, status: 'loading', code: null };
  else if (mine.code !== null) read = { data: mine.data, status: 'error', code: mine.code };
  else read = { data: mine.data, status: 'ready', code: null };
  return { read, again: () => setRound((was) => was + 1) };
}

/**
 * The names of the rules `rules` are read to the start once one is shown, by a member of the organization (the reader of
 * its sealed events, invariant 16); answers each rule's label and the failure of the read, if it failed.
 */
export function useRuleNames(org: string, rules: readonly string[], member: boolean) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const any = rules.length > 0;
  // the failure is kept with the organization it was of, so another organization's read starts without it
  const [failure, setFailure] = useState<{ readonly org: string; readonly code: string } | null>(null);
  useEffect(() => {
    if (!any || !member) return;
    let current = true;
    readRuleNames(app.tasks, org).catch((error: unknown) => current && setFailure({ org, code: sendErrorCode(error) }));
    return () => {
      current = false;
    };
  }, [app, org, any, member]);
  const failed = any && member && failure?.org === org ? failure.code : null;
  const scope = useStore((state) => state.events[org], app.store);
  const label = (rule: string): string => ruleLabel(t, member ? ruleProfile(scope, rule) : undefined);
  return { label, failed };
}

export function AutomationSection({ row, writer, directory }: DetailSectionProps) {
  const { t } = useI18n();
  const { state, userId } = useOrgView(row.org_id);
  // the people of the task's workgroup read its automation; a support person reads without being a member
  const member = state !== null && userId !== null && state.member(userId) !== null;
  const reads = member && state!.wgAccess(userId!, row.wg_id) !== null;
  const live = `${row.last_activity_at ?? ''} ${row.status} ${row.state}`;
  const { read, again } = useTaskAutomation(row.task_id, live, reads);
  const section = useRef<HTMLDivElement>(null);
  const rules = useMemo(() => {
    const data = read.data;
    if (data === null) return [];
    return [...new Set([...(data.offer === null ? [] : [data.offer.rule]), ...data.runs.items.map((run) => run.rule)])];
  }, [read.data]);
  const names = useRuleNames(row.org_id, rules, member);
  if (!reads) return null;
  const data = read.data;
  return (
    <DetailItem label={t('automation.task.label')} testId="task.automation" wide focusRef={section}>
      <div className="flex min-w-0 flex-col gap-2">
        {read.status === 'loading' && data === null && (
          // the place of the line is kept while the hub answers (calm pages: nothing jumps)
          <span className="min-h-6 text-sm text-theme-text-muted" data-testid="task.automation.loading">
            {t('automation.task.loading')}
          </span>
        )}
        {read.status === 'error' && (
          <span
            className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text"
            data-testid="task.automation.failed"
            data-code={read.code}
          >
            <FailureText code={read.code} />
            <button
              type="button"
              className="min-h-11 rounded border border-theme-border px-2 text-theme-text md:min-h-8"
              onClick={() => {
                // "Read again" goes while the section is read again: the section itself keeps the focus
                section.current!.focus();
                again();
              }}
              data-testid="task.automation.retry"
            >
              {t('automation.task.retry')}
            </button>
          </span>
        )}
        {names.failed !== null && <NamesFailed code={names.failed} />}
        {data !== null && (
          <>
            {data.offer !== null && (
              <OfferPart
                key={data.offer.id}
                row={row}
                offer={data.offer}
                writer={writer}
                me={userId}
                ruleName={names.label(data.offer.rule)}
                person={(user) => personName(t, directory, user)}
                onAnswered={again}
                section={section}
              />
            )}
            <RunsPart row={row} runs={data.runs} label={names.label} />
          </>
        )}
      </div>
    </DetailItem>
  );
}

function FailureText({ code }: { readonly code: string }) {
  const { t, error } = useI18n();
  return <span>{t('automation.task.failed', { reason: error(code).title })}</span>;
}

function NamesFailed({ code }: { readonly code: string }) {
  const { t, error } = useI18n();
  return (
    <span className="text-sm text-theme-text-muted" data-testid="task.automation.names-failed" data-code={code}>
      {t('automation.task.names.failed', { reason: error(code).title })}
    </span>
  );
}

/** The newest runs and the way to the full list (module comment). */
function RunsPart({
  row,
  runs,
  label,
}: {
  readonly row: DetailSectionProps['row'];
  readonly runs: Paged<Run>;
  readonly label: (rule: string) => string;
}) {
  const { t } = useI18n();
  if (runs.items.length === 0) {
    return (
      <span className="text-sm text-theme-text-muted" data-testid="task.automation.none">
        {t('automation.task.none')}
      </span>
    );
  }
  return (
    <span className="flex min-w-0 flex-col gap-1" data-testid="task.automation.runs">
      <ul className="flex min-w-0 flex-col gap-1" aria-label={t('automation.task.runs.title')}>
        {runs.items.map((run) => (
          <li key={run.id} className="min-w-0" data-testid="task.automation.run" data-outcome={run.outcome}>
            <RunLine org={row.org_id} run={run} name={label(run.rule)} />
          </li>
        ))}
      </ul>
      {runs.next !== null && (
        <Link to={taskRunsPath(row.org_id, row.task_id)} className={LINK} data-testid="task.automation.runs.all">
          {t('automation.task.runs.all')}
        </Link>
      )}
    </span>
  );
}

/** One run: its rule as the link to the rule's page, its outcome, its step in a chain and its time. */
export function RunLine({ org, run, name }: { readonly org: string; readonly run: Run; readonly name: string }) {
  const { t } = useI18n();
  return (
    <span className="flex min-w-0 flex-wrap items-baseline gap-x-2 text-sm">
      <Link to={rulePagePath(org, run.rule)} className={LINK} data-testid="task.automation.run.rule">
        {t('automation.task.run.rule', { name })}
      </Link>
      <span className="text-theme-text" data-testid="task.automation.run.outcome">
        {outcomeWord(t, run.outcome)}
      </span>
      {run.depth > 0 && (
        <span className="text-xs text-theme-text-muted" data-testid="task.automation.run.depth">
          {t('automation.run.depth', { depth: run.depth })}
        </span>
      )}
      <TimeLabel at={Date.parse(run.at)} testId="task.automation.run.at" />
    </span>
  );
}

type Refusal = { readonly text: string; readonly reason: string };

/** The offer with its answers (module comment). */
function OfferPart({
  row,
  offer,
  writer,
  me,
  ruleName,
  person,
  onAnswered,
  section,
}: {
  readonly row: DetailSectionProps['row'];
  readonly offer: Offer;
  readonly writer: boolean;
  readonly me: string | null;
  readonly ruleName: string;
  readonly person: (user: string) => string;
  readonly onAnswered: () => void;
  readonly section: RefObject<HTMLDivElement>;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const focusAfter = useFocusAfter();
  const select = useMemo(() => selectMeta(row.wg_id, row.task_id), [row.wg_id, row.task_id]);
  const meta = useStore(select, app.store) ?? EMPTY_META;
  const [prompt, setPrompt] = useState<string | null>(null);
  const [pending, setPending] = useState<'start' | 'dismiss' | null>(null);
  // the agent was started here and its offer is still to be answered `taken` (the answer failed): only that answer is
  // offered
  const [started, setStarted] = useState(false);
  // the offer this view answered: while the section still shows it open (its read again is on the way), no answer is
  // offered again
  const [answered, setAnswered] = useState<string | null>(null);
  const [failure, setFailure] = useState<Refusal | null>(null);
  const [said, say] = useSaid();
  const opener = useRef<HTMLButtonElement>(null);
  const answers = mayAnswer(offer, me, writer);
  const canStart = taskAction(row, 'start_agent');
  // an agent was started on the task after the offer, as the hub tells it (also after a reload that lost `started`)
  const sessions = useStore((state) => state.tasks.sessions, app.store);
  const startedAfter = !started && agentStartedAfter(offer, row, sessions);
  // the start form stands only while the offer is open, this reader answers it and the hub offers a start: a read of the
  // section or of the task that says otherwise closes it (React's state adjusted while rendering, no effect)
  const done = answered === offer.id;
  const mayOpen = offer.state === 'open' && answers && canStart && !started && !startedAfter && !done;
  if (prompt !== null && !mayOpen && pending === null) setPrompt(null);

  const rule = { name: ruleName };
  // the hub names who answered a taken or dismissed offer; "someone" only for an answer out of that rule
  const who = (user: string | null) => (user === null ? t('automation.task.person.unknown') : person(user));
  /** The line of an offer in the state the hub names. */
  const line = (found: Offer): string => {
    if (found.state === 'open') return t('automation.task.offer.open', rule);
    if (found.state === 'lapsed') return t('automation.task.offer.lapsed', rule);
    return t(`automation.task.offer.${found.state}`, { ...rule, person: who(found.answeredBy) });
  };

  /** A refusal `answered` says what the offer now shows, read again; the general sentence where that read fails or no
   *  longer names this offer answered. */
  const answeredNow = async (): Promise<string> => {
    const found = await readNewestOffer(app.tasks, row.task_id).catch(() => null);
    return found !== null && found.id === offer.id && found.state !== 'open'
      ? t('automation.task.refused.answered-now', { now: line(found) })
      : t('automation.task.refused.answered');
  };

  const refused = async (failed: unknown, starting: boolean): Promise<Refusal> => {
    const kind = offerRefusal(failed);
    if (starting && kind === 'failed') {
      return {
        text: t('automation.task.offer.answer-failed', { reason: error(sendErrorCode(failed)).title }),
        reason: kind,
      };
    }
    if (kind === 'answered') return { text: await answeredNow(), reason: kind };
    const text =
      kind === 'failed'
        ? t('automation.task.refused.failed', { reason: error(sendErrorCode(failed)).title })
        : t(`automation.task.refused.${kind}`);
    return { text, reason: kind };
  };

  /** Answers `taken` for an agent started on the task; a refusal other than a lost answer reads the section again. */
  const answerTaken = async () => {
    try {
      await answerOffer(app.tasks, row.task_id, offer.id, 'taken');
      setAnswered(offer.id);
      setStarted(false);
      say(t('automation.task.offer.taken-done'));
      onAnswered();
    } catch (failed) {
      const found = await refused(failed, true);
      setFailure(found);
      say(found.text);
      // the offer changed meanwhile (answered, lapsed, gone, not this reader's): the section shows it as it is now
      if (found.reason !== 'failed') {
        setStarted(false);
        onAnswered();
      }
    }
  };

  /** Ends a start without an agent started by this form: the refusal said, the form closed where `close`. */
  const stop = (found: Refusal, close: boolean) => {
    if (close) setPrompt(null);
    setFailure(found);
    say(found.text);
    setPending(null);
    if (close) focusAfter(() => section.current);
  };

  /** The offer is still open and this reader's, and the hub still offers a start on the task (`start_agent`, only while
   *  the task has no main session): the task as read, or null where the offer or the task changed. A failed read
   *  throws `CheckFailed`. */
  const check = async (): Promise<TaskRow | null> => {
    let newest: Offer | null;
    let fresh: TaskRow;
    try {
      [newest, fresh] = await Promise.all([readNewestOffer(app.tasks, row.task_id), loadTask(app.tasks, row.task_id)]);
    } catch (failed) {
      throw new CheckFailed(failed);
    }
    return newest?.id === offer.id && mayAnswer(newest, me, writer) && taskAction(fresh, 'start_agent') ? fresh : null;
  };

  const start = async (text: string) => {
    if (pending !== null) return;
    setFailure(null);
    setPending('start');
    say(t('automation.task.offer.starting'));
    // checked twice: at once, so a changed offer closes the form before the device step, and again right before the
    // prompt goes (`onPosting`, after the device step, which may take seconds) - so no prompt goes to an agent another
    // tab, another person or an earlier start of this one started meanwhile; the hub's prompts route has no condition
    // of its own for that, so a window of one read remains between that check and the request
    let posted = false;
    try {
      const fresh = await check();
      if (fresh === null) throw new OfferChanged();
      await startAgent(app.tasks, fresh, text, undefined, async () => {
        if ((await check()) === null) throw new OfferChanged();
        posted = true;
      });
    } catch (failed) {
      if (failed instanceof CheckFailed) {
        const reason = error(sendErrorCode(failed.failure)).title;
        stop({ text: t('automation.task.offer.check-failed', { reason }), reason: 'check' }, false);
        return;
      }
      if (failed instanceof OfferChanged) {
        stop({ text: t('automation.task.offer.changed'), reason: 'changed' }, true);
        onAnswered();
        return;
      }
      if (answerInDoubt(failed, posted)) {
        // the prompt went and its answer was lost: the agent may have been started, so the page never says that the
        // start failed and never sends it again from this form; the task and the section are read again
        stop({ text: t('automation.task.offer.start-doubt'), reason: 'doubt' }, true);
        await loadTask(app.tasks, row.task_id).catch(() => null);
        onAnswered();
        return;
      }
      const reason = error(sendErrorCode(failed)).title;
      stop({ text: t('automation.task.offer.start-failed', { reason }), reason: 'start' }, false);
      return;
    }
    setPrompt(null);
    setStarted(true);
    await answerTaken();
    setPending(null);
    focusAfter(() => section.current);
  };

  const dismiss = async () => {
    if (pending !== null) return;
    setFailure(null);
    setPending('dismiss');
    say(t('automation.task.offer.dismissing'));
    try {
      await answerOffer(app.tasks, row.task_id, offer.id, 'dismissed');
      setAnswered(offer.id);
      say(t('automation.task.offer.dismissed-done'));
    } catch (failed) {
      const found = await refused(failed, false);
      setFailure(found);
      say(found.text);
    } finally {
      setPending(null);
      // the buttons go with the answer: the section keeps the focus, never the body
      focusAfter(() => section.current);
      onAnswered();
    }
  };

  const retryAnswer = async () => {
    if (pending !== null) return;
    setFailure(null);
    setPending('start');
    await answerTaken();
    setPending(null);
    focusAfter(() => section.current);
  };

  return (
    <span className="flex min-w-0 flex-col gap-2" data-testid="task.automation.offer" data-state={offer.state}>
      <span className="text-sm text-theme-text [overflow-wrap:anywhere]" data-testid="task.automation.offer.text">
        {line(offer)} {/* when it was made, or answered (lapsed) */}
        <TimeLabel at={Date.parse(offer.answeredAt ?? offer.createdAt)} testId="task.automation.offer.at" />
      </span>
      {offer.state === 'open' && (
        <span className="text-sm text-theme-text-muted" data-testid="task.automation.offer.to">
          {offer.offeredTo === null
            ? t('automation.task.offer.to-writers')
            : t('automation.task.offer.to', { person: person(offer.offeredTo) })}
        </span>
      )}
      {offer.state === 'open' && answers && !started && !done && prompt === null && (
        <>
          {startedAfter && (
            <span className="text-sm text-theme-text-muted" data-testid="task.automation.offer.started-after">
              {t('automation.task.offer.started-after')}
            </span>
          )}
          {!canStart && !startedAfter && (
            <span className="text-sm text-theme-text-muted" data-testid="task.automation.offer.has-agent">
              {t('automation.task.offer.has-agent')}
            </span>
          )}
          <span className="flex flex-wrap items-center gap-2">
            {startedAfter && (
              <button
                type="button"
                className={BUTTON}
                aria-disabled={pending !== null || undefined}
                onClick={() => void retryAnswer()}
                data-testid="task.automation.offer.answer-taken"
              >
                {t('automation.task.offer.answer-taken')}
              </button>
            )}
            {canStart && !startedAfter && (
              <button
                ref={opener}
                type="button"
                className={BUTTON}
                aria-disabled={pending !== null || undefined}
                onClick={() => {
                  if (pending !== null) return;
                  setFailure(null);
                  setPrompt(startPrompt({ title: meta.title, description: meta.description }));
                  focusAfter(() => document.getElementById(id));
                }}
                data-testid="task.automation.offer.start"
              >
                {t('automation.task.offer.start')}
              </button>
            )}
            <button
              type="button"
              className={BUTTON}
              aria-disabled={pending !== null || undefined}
              onClick={() => void dismiss()}
              data-testid="task.automation.offer.dismiss"
            >
              {t('automation.task.offer.dismiss')}
            </button>
            {pending !== null && <PendingMark testId="task.automation.offer.pending" />}
          </span>
        </>
      )}
      {prompt !== null && (
        <form
          className="flex min-w-0 flex-col gap-2 rounded border border-theme-border p-2"
          onSubmit={(event) => {
            event.preventDefault();
            void start(prompt);
          }}
          data-testid="task.automation.offer.form"
        >
          <InfoRow
            info={
              <Info topic={t('automation.task.offer.prompt')} testId="task.automation.offer.info">
                {t('automation.task.offer.prompt.info')}
              </Info>
            }
          >
            <label htmlFor={id} className="text-sm font-medium text-theme-text">
              {t('automation.task.offer.prompt')}
            </label>
          </InfoRow>
          <textarea
            id={id}
            className="min-h-28 w-full rounded-[10px] border border-theme-border bg-theme-surface p-4 text-sm text-theme-text"
            value={prompt}
            maxLength={PROMPT_MAX}
            readOnly={pending !== null}
            onChange={(event) => setPrompt(event.target.value)}
            data-testid="task.automation.offer.prompt"
          />
          <span className="flex flex-wrap items-center gap-2">
            <button
              type="submit"
              className={BUTTON}
              disabled={prompt.trim() === ''}
              aria-disabled={pending !== null || undefined}
              data-testid="task.automation.offer.submit"
            >
              {t('automation.task.offer.submit')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={pending !== null}
              onClick={() => {
                setPrompt(null);
                setFailure(null);
                focusAfter(() => opener.current);
              }}
              data-testid="task.automation.offer.cancel"
            >
              {t('automation.task.offer.cancel')}
            </button>
            {pending !== null && <PendingMark testId="task.automation.offer.pending" />}
          </span>
        </form>
      )}
      {started && pending === null && (
        <span>
          <button
            type="button"
            className={BUTTON}
            onClick={() => void retryAnswer()}
            data-testid="task.automation.offer.answer-retry"
          >
            {t('automation.task.offer.answer-retry')}
          </button>
        </span>
      )}
      {failure !== null && (
        <RefusalBox
          text={failure.text}
          reason={failure.reason}
          onDismiss={() => {
            setFailure(null);
            focusAfter(() => section.current);
          }}
          testId="task.automation.offer.refused"
        />
      )}
      <LiveRegion text={said.text} round={said.round} testId="task.automation.offer.live" />
    </span>
  );
}
