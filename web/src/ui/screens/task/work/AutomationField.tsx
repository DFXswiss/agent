// The automation of a task in the detail column (ADR-906 sections 8 and 10; work package WM-15b), a section of
// `DETAIL_SECTIONS` for the people of the task's workgroup (a support person reads none of work management: no section,
// invariant 16).
//
// - **The offer**: the newest offer of a rule to start an agent on the task (`core/work/task-automation.ts`: an open
//   offer is always the newest), with the rule by its sealed name. An open offer names whom it was made to; that person
//   (an offer to nobody: any writer) gets "Start an agent" and "Dismiss". "Start an agent" opens the start form of the
//   task page's "Start agent" (the prompt preset with the title and the description, editable): the agent is started
//   first and the offer answered `taken` only after that (decision 3 of the coordinator for WM-15b and WM-15c, ADR-906
//   "Built by WM-15a"), so no offer is taken without an agent started there. Where the hub does not offer `start_agent`
//   on the task, only "Dismiss" is offered and the section says that no agent can be started there now. An answered or
//   lapsed offer is one line: who took or dismissed it, or that it lapsed.
// - **The runs**: the newest `TASK_RUNS_SHOWN` runs of every rule on the task, newest first, each with its rule by name
//   (a link to the rule's page), its outcome in words, its step in a chain and its time; "Show all runs on this task"
//   leads to the full list (`RuleRunsScreen.tsx`, calm pages C3 and C4) where the hub names a further page - it names no
//   total of a task's runs, so the link carries no number and the page counts none (invariant 7).
// - **The reads**: the offer and the runs side by side at every visit, again after every answer and with every live
//   change of the task (a rule acts after the change that triggered it); what was read stays while it is read again,
//   and a failed read is said with "Read again", above what was read before. The names of the rules are read to the
//   start once the section shows a rule; a failed read of them is said once, the rules then stand as "Rule without a
//   name". Every answer is followed by a read of the section, and a refusal is said in words and read again, since the
//   offer changed meanwhile.
import { type RefObject, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { taskAction } from '../../../../core/tasks/details';
import { PROMPT_MAX, sendErrorCode } from '../../../../core/tasks/send';
import { EMPTY_META, selectMeta, startAgent, startPrompt } from '../../../../core/tasks/tickets';
import { type Paged, readRuleNames, ruleProfile, type Run } from '../../../../core/work/automation';
import {
  answerOffer,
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
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { personName } from '../../../names/names';
import { useAppEnv } from '../../../shell/context';
import { PendingMark, RefusalBox } from '../../../work/DragDrop';
import { outcomeWord, ruleLabel } from '../../automation/words';
import { useOrgView } from '../../tasks/hooks';
import type { DetailSectionProps } from './DetailColumn';
import { DetailItem, useSaid } from './parts';
import '../../../../core/i18n/lazy/automation';

const BUTTON =
  'inline-flex min-h-11 items-center rounded-lg border border-theme-border px-4 text-sm font-medium text-theme-text hover:bg-theme-surface-muted focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus disabled:opacity-50 md:min-h-8';
const LINK = 'min-h-11 text-sm text-theme-accent-text underline [overflow-wrap:anywhere] md:min-h-0';

/** What the section read: the newest offer and the first page of the runs. */
export interface TaskAutomation {
  readonly offer: Offer | null;
  readonly runs: Paged<Run>;
}

/** The section's read: the last answer (kept while it is read again) and the state of the read on its way. */
export interface AutomationRead {
  readonly data: TaskAutomation | null;
  readonly status: 'loading' | 'ready' | 'error';
  readonly code: string | null;
}

/** The address of a rule's page (the automation pages of WM-15a). */
export const rulePagePath = (org: string, rule: string): string =>
  `/o/${encodeURIComponent(org)}/settings/automation/rules/${encodeURIComponent(rule)}`;

/** The address of the full list of a task's runs. */
export const taskRunsPath = (org: string, task: string): string =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}/rule-runs`;

/**
 * The offer and the first runs of `task`, both read side by side, at once and again whenever `live` or a round of
 * `again` changes; the answer of an older read never replaces a newer one.
 */
export function useTaskAutomation(task: string, live: string, enabled: boolean) {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  // the key names the request; the read is on its way while the last answer is of another key (as `useVisitRead`)
  const key = `${task}\n${live}\n${round}`;
  const [answer, setAnswer] = useState<{
    readonly task: string;
    readonly key: string;
    readonly data: TaskAutomation | null;
    readonly code: string | null;
  } | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let current = true;
    Promise.all([readNewestOffer(app.tasks, task), readTaskRuns(app.tasks, task, TASK_RUNS_SHOWN)]).then(
      ([offer, runs]) => current && setAnswer({ task, key, data: { offer, runs }, code: null }),
      (failure: unknown) =>
        current &&
        setAnswer((was) => ({
          task,
          key,
          data: was?.task === task ? was.data : null,
          code: sendErrorCode(failure),
        })),
    );
    return () => {
      current = false;
    };
  }, [app, task, key, enabled]);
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
            data-code={read.code ?? ''}
          >
            <FailureText code={read.code ?? 'unavailable'} />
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
  // the agent was started and its offer is still to be answered `taken` (the answer failed): only that answer is offered
  const [started, setStarted] = useState(false);
  const [failure, setFailure] = useState<Refusal | null>(null);
  const [said, say] = useSaid();
  const opener = useRef<HTMLButtonElement>(null);
  const answers = mayAnswer(offer, me, writer);
  const canStart = taskAction(row, 'start_agent');

  const refused = (failed: unknown, starting: boolean): Refusal => {
    const kind = offerRefusal(failed);
    if (starting && kind === 'failed') {
      return {
        text: t('automation.task.offer.answer-failed', { reason: error(sendErrorCode(failed)).title }),
        reason: kind,
      };
    }
    const text =
      kind === 'failed'
        ? t('automation.task.refused.failed', { reason: error(sendErrorCode(failed)).title })
        : t(`automation.task.refused.${kind}`);
    return { text, reason: kind };
  };

  /** Answers `taken` for the agent just started; a refusal other than a lost answer reads the section again. */
  const answerTaken = async () => {
    try {
      await answerOffer(app.tasks, row.task_id, offer.id, 'taken');
      setStarted(false);
      say(t('automation.task.offer.taken-done'));
      onAnswered();
    } catch (failed) {
      const found = refused(failed, true);
      setFailure(found);
      say(found.text);
      // the offer changed meanwhile (answered, lapsed, gone, not this reader's): the section shows it as it is now
      if (found.reason !== 'failed') {
        setStarted(false);
        onAnswered();
      }
    }
  };

  const start = async (text: string) => {
    if (pending !== null) return;
    setFailure(null);
    setPending('start');
    say(t('automation.task.offer.starting'));
    try {
      await startAgent(app.tasks, row, text);
    } catch (failed) {
      const found = {
        text: t('automation.task.offer.start-failed', { reason: error(sendErrorCode(failed)).title }),
        reason: 'start',
      };
      setFailure(found);
      say(found.text);
      setPending(null);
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
      say(t('automation.task.offer.dismissed-done'));
    } catch (failed) {
      const found = refused(failed, false);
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

  const rule = { name: ruleName };
  // the hub names who answered a taken or dismissed offer; "someone" only for an answer out of that rule
  const who = (user: string | null) => (user === null ? t('automation.task.person.unknown') : person(user));
  return (
    <span className="flex min-w-0 flex-col gap-2" data-testid="task.automation.offer" data-state={offer.state}>
      <span className="text-sm text-theme-text [overflow-wrap:anywhere]" data-testid="task.automation.offer.text">
        {offer.state === 'open' && t('automation.task.offer.open', rule)}
        {offer.state === 'taken' && t('automation.task.offer.taken', { ...rule, person: who(offer.answeredBy) })}
        {offer.state === 'dismissed' &&
          t('automation.task.offer.dismissed', { ...rule, person: who(offer.answeredBy) })}
        {offer.state === 'lapsed' && t('automation.task.offer.lapsed', rule)}{' '}
        {/* when it was made, or answered (lapsed) */}
        <TimeLabel at={Date.parse(offer.answeredAt ?? offer.createdAt)} testId="task.automation.offer.at" />
      </span>
      {offer.state === 'open' && (
        <span className="text-sm text-theme-text-muted" data-testid="task.automation.offer.to">
          {offer.offeredTo === null
            ? t('automation.task.offer.to-writers')
            : t('automation.task.offer.to', { person: person(offer.offeredTo) })}
        </span>
      )}
      {offer.state === 'open' && answers && !started && prompt === null && (
        <>
          {!canStart && (
            <span className="text-sm text-theme-text-muted" data-testid="task.automation.offer.has-agent">
              {t('automation.task.offer.has-agent')}
            </span>
          )}
          <span className="flex flex-wrap items-center gap-2">
            {canStart && (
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
          <p className="text-sm text-theme-text-body">{t('automation.task.offer.intro')}</p>
          <label htmlFor={id} className="text-sm font-medium text-theme-text">
            {t('automation.task.offer.prompt')}
          </label>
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
