// The page behind the menu entry "Orchestrator" (ADR-320 sections 1 and 1a, ADR-763): the user's one hosted
// orchestrator, always the same one. Opening the page starts it (`startHosted`): it finds it, or creates it on first
// use, continues a paused, ended or closed one, waits for its session and approves it in the background (no dialog, no
// further passkey gesture: the unlocked identity of this browser session is the approval), then shows the orchestrator
// as the DFX Work design draws it: the card "Orchestrators" with the one orchestrator, then its conversation (the
// task's chat); "Claude Code" opens the task page on that tab (`?tab=terminal`), as does every address naming a tab. The page
// belongs to no organization (the owner's order of 2026-12-16): the orchestrator's task lies in the user's private
// organization, but opening and using it never makes that organization the active one - its live channel runs while
// the page shows it (`AppSession.show`), the org switcher stays where the user had it, "Back" leads to the start page of
// the active org, a click on a link of the page to the orchestrator's own task stays at this address (`ownTaskTarget`),
// and an old link to the task below the private org leads here (`shell/layout.tsx`). There is no list
// and no "New orchestrator": the hub refuses a second hosted orchestrator of the user.
// While it starts, the page shows the orchestrator's state as the hub computes it (`status` of
// `GET /v1/me/orchestrator`: starting with its real step and since when, paused with the reason in plain words, since
// when and when it continues, ended, closed, being approved, running). A start that is held (paused and not resumable
// now, still paused after the resume prompt, or a state that lasts longer than a start) shows the status and follows it
// live (`HELD_POLL_MS`): once its phase changes, it becomes resumable, or a held reconnect (`claim_missing`) ends within
// `connecting` (the hub revoked the agent: the new start pairs), the page goes on by itself, and "Continue now"
// stands where a resume is possible; a prompt that already waits for the orchestrator is named and never sent again;
// when the hub names another one meanwhile, the held start ends with the stop `changed`. A refusal shows its message and
// "Try again", which starts again: whatever an earlier try stored, the hub names the one (get or create, never two). A
// wait that ended without what it waited for (`stopOf`: the session's keys or claim did not come in time, the claim
// failed, the hub names another one, the confirmation outlasted the pairing, this browser's own steps after the hub
// accepted the confirmation did not end in time) says exactly that, never "the platform is not reachable". The tabs of
// this browser start one at a time (`navigator.locks`): a second tab says that another tab starts the orchestrator.
// The route needs the unlocked identity (`shell/guard.ts`): an expired sign-in signs in again and comes back here.
import { type MouseEvent, type ReactNode, useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import {
  type Held,
  type HostedLocks,
  type HostedStatus,
  loadHosted,
  reconnecting,
  type Step,
  type Stop,
  startHosted,
  stopOf,
} from '../../../core/agents/hosted';
import { formatClock, localTimeZone } from '../../../core/i18n/format';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import { HOSTED_PATH, ownTaskTarget, shownOf } from '../../../core/agents/hosted-task';
import { inward } from '../../../core/org/unique-name';
import { useStore } from '../../hooks/useStore';
import { programOf } from '../../../core/tasks/combination';
import { loadTask } from '../../../core/tasks/send';
import { useCombinationText } from '../../composer/AgentChoice';
import { APP_START, startTarget } from '../login/StartRedirect';
import { TaskScreen } from '../task/TaskScreen';
import '../../../core/i18n/lazy/hosted';
import { PAGE, PAGE_TITLE } from '../../calm/Page';
import type { RingKind } from '../../calm/ring';
import { StateLabel } from '../../calm/StateLabel';
import { CARD, CARD_BODY, CARD_HEAD, CARD_TITLE, COUNT, PRIMARY, QUIET } from '../task/look';
import { ChatTab } from '../../task-tabs/chat/ChatTab';

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
/** The page's Web Locks (absent in a browser without them: each tab starts on its own). */
const pageLocks = (): HostedLocks | undefined => (navigator as { locks?: HostedLocks }).locks;
/** How often a held page reads the orchestrator's status again. */
export const HELD_POLL_MS = 15_000;
/** The step of the start that names the agent program. */
const AGENT_STARTING = 'agent_starting';
/** The pause reasons of a session that the error catalog (`core/i18n/errors.*.json`) has no words for; they have their
 * own (`hosted.reason.<reason>`). Every other reason - each session failure reason and each scheduling reason of a
 * task - is said with the error catalog's words (`error(code)`, as the session and countdown views say them); a code
 * it does not know is named by its code there. `claim_missing` is the hub's reason of `connecting` while the session's
 * new VM takes the orchestrator over by itself (ADR-320 section 4): the page waits then and never pairs anew.
 * `claim_lost`: that did not succeed and the hub revoked the agent, so the page pairs anew. */
export const OWN_REASONS: ReadonlySet<string> = new Set([
  'model_switched',
  'vm_lost',
  'device_restart',
  'claim_missing',
  'claim_lost',
]);

/** The reason of a status in plain words (`OWN_REASONS`, else the error catalog's title and text). */
function useReasonText(): (reason: string) => string {
  const { t, error } = useI18n();
  return (reason) => {
    if (OWN_REASONS.has(reason)) return t(`hosted.reason.${reason}`);
    const message = error(reason);
    return `${message.title}: ${message.body}`;
  };
}

/** Whether the held page goes on by itself: the status changed its phase, it became resumable before the page sent
 * a prompt (after one, "Continue now" is the person's choice), or a reconnect (`reconnecting`) that outlasted the start
 * ended within `connecting` - the hub revoked the agent, so the new start pairs (11-agent-access.md, step 3). */
export function goesOn(held: Held, next: HostedStatus): boolean {
  return (
    next.phase !== held.held.phase ||
    (next.resumable && !held.resumed) ||
    (reconnecting(held.held) && !reconnecting(next))
  );
}

/** The hub's status in words. `program`: the name of the agent program the orchestrator's task runs, null until the page
 *  has read the task (then the step says "the agent program"). */
function StatusLines({ status, program }: { readonly status: HostedStatus; readonly program: string | null }) {
  const { t, locale } = useI18n();
  const now = useNow(false);
  const options = { locale, timeZone: localTimeZone(), now };
  const reasonText = useReasonText();
  return (
    <>
      <p className="font-medium" data-testid="hosted.phase" data-phase={status.phase}>
        {t(`hosted.phase.${status.phase}`)}
      </p>
      {status.step !== null && (
        <p className="text-sm text-gray-700" data-testid="hosted.state.step" data-step={status.step}>
          {status.step === AGENT_STARTING && program === null
            ? t('hosted.session.agent_starting.unknown')
            : t(`hosted.session.${status.step}`, { program: program ?? '' })}
        </p>
      )}
      {status.reason !== null && (
        <p className="text-sm text-gray-700" data-testid="hosted.reason" data-reason={status.reason}>
          {reasonText(status.reason)}
        </p>
      )}
      {status.promptWaiting && (
        <p className="text-sm text-gray-700" data-testid="hosted.prompt-waiting">
          {t('hosted.prompt.waiting')}
        </p>
      )}
      <p className="text-sm text-gray-700" data-testid="hosted.since">
        {t('hosted.since', { time: formatClock(status.since, options) })}
      </p>
      {status.until !== null && (
        <p className="text-sm text-gray-700" data-testid="hosted.until">
          {t('hosted.until', { time: formatClock(status.until, options) })}
        </p>
      )}
    </>
  );
}

/** A link of the task page to its own default tab (no `tab`) names "Details", so it stays on the task page: the page's
 *  own address without a tab is the orchestrator with its conversation. */
export function withTab(to: string): string {
  const url = new URL(to, 'https://app.invalid');
  if (url.searchParams.has('tab')) return to;
  url.searchParams.set('tab', 'details');
  return `${url.pathname}${url.search}${url.hash}`;
}

/** Whether `href` is this page's own address (`/orchestrator`, with any search). */
const isHostedPath = (href: string): boolean => new URL(href, 'https://app.invalid').pathname === HOSTED_PATH;

/** The state of the page: the start, or the running orchestrator. */
type PageState = 'starting' | 'waiting' | 'failed' | 'running';

/** The ring of the page's state word. */
const STATE_RING: Readonly<Record<PageState, RingKind>> = {
  running: 'ok',
  starting: 'work',
  waiting: 'wait',
  failed: 'bad',
};

/** The start of the orchestrator: its task once it is known, the step, the hub's status once it was read and the
 * `Held` that ended it without a running orchestrator. */
interface Start {
  readonly target: string | null;
  readonly step: Step;
  readonly status: HostedStatus | null;
  readonly held: Held | null;
  readonly failed: string | null;
  /** What a wait that ended without its result waited for (`stopOf`), with `failed`. */
  readonly stopped: Stop | null;
  /** The running orchestrator the page shows, once the start ended with it. */
  readonly ready: { readonly orgId: string; readonly taskId: string } | null;
}

const FIRST: Start = { target: null, step: 'find', status: null, held: null, failed: null, stopped: null, ready: null };

export function OrchestratorScreen() {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const [start, setStart] = useState<Start>(FIRST);
  // counts the starts: a start is current until it ends, the page is left or a newer one begins
  const generation = useRef(0);

  // one start; the page shows FIRST until its first step is reported
  const run = useCallback(() => {
    generation.current += 1;
    const mine = generation.current;
    const current = () => generation.current === mine;
    const env = {
      tasks: app.tasks,
      confirm: { ...app.tasks, prefs: app.prefs },
      prefs: app.prefs,
      userId: app.userId!,
      rootKey: app.rootKey,
      now: Date.now,
      sleep,
      live: current,
      prompt: t('hosted.task.prompt'),
      resume: t('hosted.task.resume'),
      title: t('hosted.task.title'),
      label: t('hosted.label'),
      locks: pageLocks(),
    };
    startHosted(env, (step, task, status) => {
      if (current()) setStart({ target: task, step, status, held: null, failed: null, stopped: null, ready: null });
    }).then(
      (outcome) => {
        if (!current()) return;
        if ('held' in outcome) {
          setStart((last) => ({ ...last, held: outcome }));
          return;
        }
        // the orchestrator's session runs: the page shows it with its conversation, at the address of no organization
        // (an address that names a tab of its task, as an old link to the task, shows the task page there)
        setStart((last) => ({ ...last, ready: { orgId: outcome.orgId, taskId: outcome.taskId } }));
      },
      (caught: unknown) =>
        current() && setStart((last) => ({ ...last, failed: errorCode(caught), stopped: stopOf(caught) })),
    );
  }, [app, t]);
  // a further start ("Try again", "Continue now", a held start that goes on) begins from the first step
  const begin = useCallback(() => {
    setStart(FIRST);
    run();
  }, [run]);
  // opening the page opens the one orchestrator; leaving it ends the start
  useEffect(() => {
    run();
    return () => {
      generation.current += 1; // no start of this page is current any more
    };
  }, [run]);

  const held = start.held;
  const target = start.target;
  // a held start follows the status of its orchestrator live and goes on by itself once it can
  useEffect(() => {
    if (held === null || target === null) return undefined;
    let active = true;
    const timer = setInterval(() => {
      loadHosted(app.tasks.client).then(
        (found) => {
          // a read that ends after the held start did (page left, gone on) changes nothing
          if (!active) return;
          if (found === null || found.taskId !== target) {
            // the hub names no orchestrator or another one: nothing is left to follow
            setStart((last) => ({ ...last, held: null, failed: 'unavailable', stopped: 'changed' }));
            return;
          }
          if (goesOn(held, found.status)) begin();
          else setStart((last) => ({ ...last, held: { ...held, held: found.status } }));
        },
        () => undefined, // a failed read changes nothing: the next one follows
      );
    }, HELD_POLL_MS);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [app, held, target, begin]);

  // the running orchestrator's organization runs its live channel while the page shows it, without becoming the
  // active one: the org switcher and every section of the active org stay where the user had them
  // after the redirect of an old link the shell's showing goes on from the first render (`shownOf`), so no stream of
  // the selected org starts in between
  const [redirected] = useState(() => shownOf(location.state));
  const shownOrg = start.ready?.orgId ?? redirected;
  useEffect(() => (shownOrg === null ? undefined : app.show(shownOrg)), [app, shownOrg]);
  // "Back" of its terminal tab: the start page of the org selected in this tab, never the orchestrator's private org
  const active = useStore((state) => state.session.activeOrg, app.store);
  const back = active === null ? APP_START : startTarget(active);
  // the link to its terminal tab bears the name of the agent program it runs, as the tab does, and so does the step in
  // which that program starts; the orchestrator's status names no program, so the page reads the task for that step
  // (until the task is known, both say "agent program" without a name)
  const { program } = useCombinationText();
  const task = start.ready?.taskId ?? target;
  const shownRow = useStore((state) => (task === null ? null : (state.tasks.tasks[task] ?? null)), app.store);
  const code = shownRow === null ? null : programOf(shownRow);
  const agent = code === null ? null : program(code);
  const shown = held?.held ?? start.status;
  const unnamed = shownRow === null && shown?.step === AGENT_STARTING ? task : null;
  useEffect(() => {
    if (unnamed !== null) loadTask(app.tasks, unnamed).catch(() => undefined);
  }, [app, unnamed]);

  // the design's orchestrator page (the prototype): the head with the state and its action, the card "Orchestrators"
  // with the one orchestrator as a summary (no list to choose from), then the conversation - or, while it starts, the
  // card of its start
  const frame = (state: PageState, action: ReactNode, below: ReactNode) => {
    const label = (testId: string) => (
      <StateLabel label={t(`hosted.state.${state}`)} ring={STATE_RING[state]} code={state} testId={testId} />
    );
    return (
      <main className={PAGE} data-testid="hosted.screen" data-state={state}>
        <header className="flex min-w-0 flex-wrap items-center gap-4 md:-mb-2" data-testid="hosted.head">
          <h1 className={`${PAGE_TITLE} mr-auto`} data-testid="hosted.title">
            {t('hosted.title')}
          </h1>
          <div className="flex min-w-0 flex-wrap items-center gap-4">
            {label('hosted.state')}
            {action}
          </div>
        </header>
        <section className={CARD} aria-labelledby="hosted-list" data-testid="hosted.orchestrators">
          <div className={CARD_HEAD}>
            <h2 id="hosted-list" className={CARD_TITLE}>
              {t('hosted.list')}
            </h2>
            <span className={COUNT}>1</span>
          </div>
          <div className="flex min-w-0 flex-col gap-2 px-2 pb-4">
            <p className="flex min-h-11 min-w-0 items-center gap-2 rounded-lg px-2" data-testid="hosted.summary">
              <b className="min-w-0 flex-1 truncate font-semibold">{t('hosted.task.title')}</b>
              {label('hosted.summary.state')}
            </p>
          </div>
        </section>
        {below}
      </main>
    );
  };

  if (start.ready !== null) {
    const { orgId, taskId } = start.ready;
    // an address that names a tab of the task ("Claude Code", an operation, an old link to the task) shows the task
    // page there; the page itself is the design's: the orchestrator and its conversation (the task's chat)
    const tabbed = new URLSearchParams(location.search).has('tab');
    // a plain click on a link to the orchestrator's own task (an operation, a tab, a figure of its page) stays here:
    // the same view at this address, without leaving the page, its start or its channel
    const stay = (event: MouseEvent<HTMLDivElement>) => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const anchor = (event.target as Element).closest('a[href]');
      if (anchor === null || anchor.hasAttribute('target')) return;
      // the link shows the org's unique name where it has one; the app's own addresses carry the ID
      const href = inward(app.store.getState().me.profile, anchor.getAttribute('href')!);
      // the task page's own tab bar links to this address itself; its first tab drops `tab`
      const to = ownTaskTarget(href, orgId, taskId) ?? (tabbed && isHostedPath(href) ? href : null);
      if (to === null) return;
      event.preventDefault();
      navigate(withTab(to));
    };
    return (
      <div className="contents" onClickCapture={stay} data-testid="hosted.task-frame">
        {tabbed ? (
          <TaskScreen taskId={taskId} back={back} />
        ) : (
          frame(
            'running',
            <Link className={QUIET} to={{ search: '?tab=terminal' }} replace data-testid="hosted.terminal">
              {agent === null ? t('hosted.terminal.unknown') : t('hosted.terminal', { program: agent })}
            </Link>,
            <div className="min-w-0" data-testid="hosted.conversation">
              <ChatTab orgId={orgId} taskId={taskId} />
            </div>,
          )
        )}
      </div>
    );
  }
  // the state of the page in one word with its ring (the design's head): starting, waiting for the person or the
  // platform, or failed
  const state: PageState = start.failed !== null ? 'failed' : start.held !== null ? 'waiting' : 'starting';
  const action =
    start.failed !== null ? (
      <button type="button" className={PRIMARY} onClick={begin} data-testid="hosted.retry">
        {t('hosted.retry')}
      </button>
    ) : (
      start.held?.held.resumable === true && (
        <button type="button" className={PRIMARY} onClick={begin} data-testid="hosted.resume">
          {t('hosted.resume')}
        </button>
      )
    );
  return frame(
    state,
    action,
    <section className={CARD} aria-labelledby="hosted-start" data-testid="hosted.start">
      <div className={CARD_HEAD}>
        <h2 id="hosted-start" className={CARD_TITLE}>
          {t('hosted.label')}
        </h2>
      </div>
      <div className={CARD_BODY}>
        {start.failed === null ? (
          <div
            role="status"
            className="flex flex-col gap-1"
            data-testid={start.held === null ? 'hosted.progress' : 'hosted.held'}
            data-step={start.step}
          >
            {start.held === null && (
              <p className="text-sm text-gray-700" data-testid="hosted.step">
                {t(`hosted.step.${start.step}`)}
              </p>
            )}
            {shown !== null && <StatusLines status={shown} program={agent} />}
          </div>
        ) : (
          <div
            role={start.stopped === null ? 'alert' : 'status'}
            className="flex flex-col gap-2 text-sm"
            data-testid="hosted.error"
            data-code={start.failed}
            data-stop={start.stopped ?? undefined}
          >
            <p className="font-semibold">
              {start.stopped === null ? error(start.failed).title : t(`hosted.stop.${start.stopped}.title`)}
            </p>
            <p className="text-gray-700">
              {start.stopped === null ? error(start.failed).body : t(`hosted.stop.${start.stopped}.body`)}
            </p>
          </div>
        )}
      </div>
    </section>,
  );
}
