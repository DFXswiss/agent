// The page behind the menu entry "Orchestrator" (ADR-320 sections 1 and 1a, ADR-432 section 7): the list of the user's
// hosted orchestrators (the numbered name, the sealed title when it differs, state, device, created; `loadHosted`, with
// a hint when the hub cut the list; the last use of each one's agent stands in the settings list "Connected agents",
// the one place for it, ADR-642) - opening the page reads the list and does nothing else.
// "New orchestrator" creates one more, "Open" starts the chosen one: both show the orchestrator's state as the hub
// computes it (`status` of `GET /v1/me/orchestrator`: starting with its real step and since when, paused with the
// reason in plain words, since when and when it continues, ended, being approved, running) while `startHosted` creates
// or finds it, continues a paused or ended one, waits for its session and approves it in the background (no dialog, no
// further passkey gesture: the unlocked identity of this browser session is the approval), then open the task page of
// the orchestrator on its tab "Claude Code" (`?tab=terminal`, ADR-105: starting an agent opens it). A start that is
// held (paused and not resumable now, still paused after the resume prompt, or a state that lasts longer than a start)
// shows the status and follows it live (`HELD_POLL_MS`): once its phase changes, or it becomes resumable, the page goes
// on by itself, and "Continue now" stands where a resume is possible; a prompt that already waits for the orchestrator
// is named and never sent again; an orchestrator that left the list meanwhile (closed elsewhere) ends the held start
// with `unavailable`. A refusal shows its message, "Try again" (for the same task once it was prepared: after a failed
// creation the start asks the hub first whether it stored the task and creates a new one only when it did not) and
// "Back to the list", which a held start offers as well. "Close" asks first and then closes only that orchestrator's
// task (`closeHosted`). The route needs the unlocked identity (`shell/guard.ts`): an expired sign-in signs in again and
// comes back here.
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  closeHosted,
  type Held,
  type Hosted,
  type HostedList,
  type HostedStatus,
  loadHosted,
  numberedTitle,
  type Step,
  startHosted,
} from '../../../core/agents/hosted';
import { formatClock, formatEventTime, localTimeZone } from '../../../core/i18n/format';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { useTaskTitle } from '../../pulls/hooks';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import { useDeviceNames } from '../devices/labels';
import { Dialog } from '../members/Dialog';
import '../../../core/i18n/lazy/hosted';

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
/** How often a held page reads the orchestrator's status again. */
export const HELD_POLL_MS = 15_000;
/** The pause reasons of a session that the error catalog (`core/i18n/errors.*.json`) has no words for; they have their
 * own (`hosted.reason.<reason>`). Every other reason - each session failure reason and each scheduling reason of a
 * task - is said with the error catalog's words (`error(code)`, as the session and countdown views say them); a code
 * it does not know is named by its code there. */
export const OWN_REASONS: ReadonlySet<string> = new Set(['model_switched', 'vm_lost', 'device_restart']);

/** The reason of a status in plain words (`OWN_REASONS`, else the error catalog's title and text). */
function useReasonText(): (reason: string) => string {
  const { t, error } = useI18n();
  return (reason) => {
    if (OWN_REASONS.has(reason)) return t(`hosted.reason.${reason}`);
    const message = error(reason);
    return `${message.title}: ${message.body}`;
  };
}

/** Whether the held page goes on by itself: the status changed its phase, or it became resumable before the page sent
 * a prompt (after one, "Continue now" is the person's choice). */
export function goesOn(held: Held, next: HostedStatus): boolean {
  return next.phase !== held.held.phase || (next.resumable && !held.resumed);
}

function StatusLines({ status }: { readonly status: HostedStatus }) {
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
          {t(`hosted.session.${status.step}`)}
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
        {t('hosted.since', { time: formatEventTime(status.since, options) })}
      </p>
      {status.until !== null && (
        <p className="text-sm text-gray-700" data-testid="hosted.until">
          {t('hosted.until', { time: formatClock(status.until, options) })}
        </p>
      )}
    </>
  );
}

const BUTTON = 'min-h-11 rounded border border-gray-400 px-4';
const PRIMARY = 'min-h-11 self-start rounded bg-gray-900 px-4 text-white';
const DANGER = 'min-h-11 rounded bg-red-700 px-4 text-white disabled:opacity-60';

/** A start of "New orchestrator" (`target` null until its task exists) or "Open" (its task), with the hub's status of
 * the orchestrator once it was read and the `Held` that ended it without a running orchestrator. */
interface Start {
  readonly target: string | null;
  readonly step: Step;
  readonly status: HostedStatus | null;
  readonly held: Held | null;
  readonly failed: string | null;
}

function Entry({
  entry,
  onOpen,
  onClose,
}: {
  readonly entry: Hosted;
  readonly onOpen: () => void;
  readonly onClose: () => void;
}) {
  const { t, locale } = useI18n();
  const title = useTaskTitle(entry.taskId);
  const deviceName = useDeviceNames([entry.orgId]);
  const now = useNow(false);
  const time = (at: number) => formatEventTime(at, { locale, timeZone: localTimeZone(), now });
  const device = entry.session?.deviceId ?? null;
  const name = numberedTitle(t('hosted.task.title'), entry.number);
  const sealed = title.status === 'verified' && title.text !== name ? title.text : null;
  return (
    <li className="flex flex-col gap-2 py-3" data-testid="hosted.item" data-task={entry.taskId}>
      <div className="flex flex-col gap-1">
        <span className="font-semibold break-words" data-testid="hosted.item.title">
          {name}
        </span>
        {sealed !== null && (
          <span className="text-sm break-words text-gray-700" data-testid="hosted.item.sealed-title">
            {sealed}
          </span>
        )}
        <span className="text-sm" data-testid="hosted.item.state" data-state={entry.taskState}>
          {t(`hosted.state.${entry.taskState}`)}
        </span>
        <span className="text-sm text-gray-700" data-testid="hosted.item.device">
          {device === null ? t('hosted.device.none') : t('hosted.device', { device: deviceName(device) })}
        </span>
        <span className="text-sm text-gray-600" data-testid="hosted.item.created">
          {t('hosted.created', { time: time(entry.createdAt) })}
        </span>
      </div>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={PRIMARY} onClick={onOpen} data-testid="hosted.item.open">
          {t('hosted.open')}
        </button>
        <button type="button" className={BUTTON} onClick={onClose} data-testid="hosted.item.close">
          {t('hosted.close')}
        </button>
      </div>
    </li>
  );
}

export function OrchestratorScreen() {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const navigate = useNavigate();
  const [list, setList] = useState<HostedList | null>(null);
  const [loadFailed, setLoadFailed] = useState<string | null>(null);
  const [start, setStart] = useState<Start | null>(null);
  const [closing, setClosing] = useState<Hosted | null>(null);
  const [busy, setBusy] = useState(false);
  const [closeFailed, setCloseFailed] = useState<string | null>(null);
  const live = useRef(true);

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  const load = useCallback(() => {
    loadHosted(app.tasks.client).then(
      (found) => {
        if (!live.current) return;
        setLoadFailed(null);
        setList(found);
      },
      (caught: unknown) => live.current && setLoadFailed(errorCode(caught)),
    );
  }, [app]);
  useEffect(load, [load]);

  const begin = useCallback(
    (target: string | null, unsure = false) => {
      // a start runs until it ends or the page is left ("Back to the list" is offered once it ended or is held);
      // `unsure`: the creation of `target` failed, so the start first asks the hub whether it stored the task
      const current = () => live.current;
      // an unsure start stays at `create` until the hub was asked, so a retry that fails before that asks again
      const step = target === null || unsure ? 'create' : 'find';
      setStart({ target, step, status: null, held: null, failed: null });
      const env = {
        tasks: app.tasks,
        confirm: { ...app.tasks, prefs: app.prefs },
        userId: app.userId!,
        rootKey: app.rootKey,
        now: Date.now,
        sleep,
        live: current,
        prompt: t('hosted.task.prompt'),
        resume: t('hosted.task.resume'),
        title: t('hosted.task.title'),
        label: t('hosted.label'),
      };
      startHosted(
        env,
        target,
        (step, task, status) => {
          if (current()) setStart({ target: task, step, status, held: null, failed: null });
        },
        unsure,
      ).then(
        (outcome) => {
          if (!current()) return;
          if ('held' in outcome) {
            setStart((last) => ({ ...last!, held: outcome }));
            return;
          }
          // the orchestrator's session runs: its task opens on "Claude Code" (the plain link opens "Details")
          navigate(`/o/${encodeURIComponent(outcome.orgId)}/t/${encodeURIComponent(outcome.taskId)}?tab=terminal`);
        },
        (caught: unknown) => current() && setStart((last) => ({ ...last!, failed: errorCode(caught) })),
      );
    },
    [app, navigate, t],
  );

  const held = start?.held ?? null;
  const target = start?.target ?? null;
  // a held start follows the status of its orchestrator live and goes on by itself once it can
  useEffect(() => {
    if (held === null || target === null) return undefined;
    let active = true;
    const timer = setInterval(() => {
      loadHosted(app.tasks.client).then(
        (found) => {
          // a read that ends after the held start did (page left, back to the list, gone on) changes nothing
          if (!active) return;
          const entry = found.entries.find((item) => item.taskId === target);
          if (entry === undefined) {
            // closed elsewhere, or no longer among the listed ones: nothing is left to follow
            setStart((last) => ({ ...last!, held: null, failed: 'unavailable' }));
            return;
          }
          if (goesOn(held, entry.status)) begin(target);
          else setStart((last) => ({ ...last!, held: { ...held, held: entry.status } }));
        },
        () => undefined, // a failed read changes nothing: the next one follows
      );
    }, HELD_POLL_MS);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [app, held, target, begin]);

  const back = useCallback(() => {
    setStart(null);
    load();
  }, [load]);

  const confirmClose = async () => {
    setBusy(true);
    setCloseFailed(null);
    try {
      await closeHosted(app.tasks, closing!.taskId);
      setClosing(null);
      load();
    } catch (caught) {
      setCloseFailed(errorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  const cancelClose = () => {
    setClosing(null);
    setCloseFailed(null);
  };

  if (start !== null) {
    const shown = start.held?.held ?? start.status;
    const backButton = (
      <button type="button" className={BUTTON} onClick={back} data-testid="hosted.back">
        {t('hosted.back')}
      </button>
    );
    return (
      <main className="mx-auto flex w-full max-w-xl flex-col gap-4 p-4" data-testid="hosted.screen">
        <h1 className="text-xl font-semibold" data-testid="hosted.title">
          {t('hosted.title')}
        </h1>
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
            {shown !== null && <StatusLines status={shown} />}
            {start.held !== null && (
              <div className="mt-2 flex flex-wrap gap-2">
                {start.held.held.resumable && (
                  <button
                    type="button"
                    className={PRIMARY}
                    onClick={() => begin(start.target)}
                    data-testid="hosted.resume"
                  >
                    {t('hosted.resume')}
                  </button>
                )}
                {backButton}
              </div>
            )}
          </div>
        ) : (
          <div role="alert" className="flex flex-col gap-2" data-testid="hosted.error" data-code={start.failed}>
            <p className="font-semibold">{error(start.failed).title}</p>
            <p>{error(start.failed).body}</p>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={PRIMARY}
                // a start that failed while creating: the hub may or may not have stored its task
                onClick={() => begin(start.target, start.step === 'create')}
                data-testid="hosted.retry"
              >
                {t('hosted.retry')}
              </button>
              {backButton}
            </div>
          </div>
        )}
      </main>
    );
  }

  return (
    <main className="mx-auto flex w-full max-w-xl flex-col gap-4 p-4" data-testid="hosted.screen">
      <h1 className="text-xl font-semibold" data-testid="hosted.title">
        {t('hosted.title')}
      </h1>
      <p className="text-sm text-gray-700">{t('hosted.about')}</p>
      <button type="button" className={PRIMARY} onClick={() => begin(null)} data-testid="hosted.new">
        {t('hosted.new')}
      </button>
      {loadFailed !== null ? (
        <div role="alert" className="flex flex-wrap items-center gap-2" data-testid="hosted.load-failed">
          <span>{t('hosted.load-failed')}</span>
          <button type="button" className="min-h-11 underline" onClick={load} data-testid="hosted.reload">
            {t('hosted.retry')}
          </button>
        </div>
      ) : list === null ? (
        <p data-testid="hosted.loading">{t('hosted.loading')}</p>
      ) : list.entries.length === 0 ? (
        <p data-testid="hosted.empty">{t('hosted.empty')}</p>
      ) : (
        <ul className="flex flex-col divide-y divide-gray-200" data-testid="hosted.list">
          {list.entries.map((entry) => (
            <Entry
              key={entry.taskId}
              entry={entry}
              onOpen={() => begin(entry.taskId)}
              onClose={() => setClosing(entry)}
            />
          ))}
        </ul>
      )}
      {list?.truncated === true && (
        <p role="status" className="text-sm text-gray-700" data-testid="hosted.truncated">
          {t('hosted.truncated')}
        </p>
      )}
      {closing !== null && (
        <Dialog title={t('hosted.close.title')} testId="hosted.close-dialog" busy={busy} onClose={cancelClose}>
          <p data-testid="hosted.close-dialog.body">{t('hosted.close.body')}</p>
          {busy && (
            <p role="status" data-testid="hosted.close-dialog.busy">
              {t('hosted.close.busy')}
            </p>
          )}
          {closeFailed !== null && (
            <p role="alert" className="text-red-800" data-testid="hosted.close-dialog.error" data-code={closeFailed}>
              {error(closeFailed).title}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={DANGER}
              disabled={busy}
              onClick={() => void confirmClose()}
              data-testid="hosted.close-dialog.confirm"
            >
              {t('hosted.close.confirm')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={cancelClose}
              data-testid="hosted.close-dialog.cancel"
            >
              {t('hosted.close.cancel')}
            </button>
          </div>
        </Dialog>
      )}
    </main>
  );
}
