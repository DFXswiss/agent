// The page behind the menu entry "Orchestrator" (ADR-320 sections 1 and 1a): it shows the orchestrator's state as the
// hub computes it (`status` of `GET /v1/me/orchestrator`: starting with its real step and since when, paused with the
// reason in plain words, since when and when it continues, ended, being approved, running) while `startHosted` finds
// or creates the user's hosted orchestrator, continues a paused or ended one, waits for its session and approves it in
// the background (no dialog, no further passkey gesture: the unlocked identity of this browser session is the
// approval). Then it opens the task page of the orchestrator on its tab "Claude Code" (`?tab=terminal`, ADR-105:
// starting an agent opens it). A start that is held (paused, not resumable now; or still paused after the resume
// prompt) shows the status and follows it live (`HELD_POLL_MS`): once it can go on the page goes on by itself, and
// "Continue now" stands where a resume is possible. A refusal shows its message and "Try again". The route needs the
// unlocked identity (`shell/guard.ts`): an expired sign-in signs in again and comes back here.
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { type Held, type HostedStatus, loadHosted, type Step, startHosted } from '../../../core/agents/hosted';
import { formatClock, formatEventTime, localTimeZone } from '../../../core/i18n/format';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import '../../../core/i18n/lazy/hosted';

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
/** How often a held page reads the orchestrator's status again. */
export const HELD_POLL_MS = 15_000;
/** The reasons with words of their own (`hosted.reason.<reason>`); every other one is named by its code. */
const REASONS = new Set([
  'model_quota_exhausted',
  'credit_exhausted',
  'budget_exceeded',
  'capacity_exhausted',
  'no_device',
  'device_offline',
  'agent_exited',
  'model_access_unavailable',
]);

/** Whether the held page goes on by itself: the status left the pause, or the pause became resumable and the resume
 * prompt was not sent yet. */
export function goesOn(held: Held, next: HostedStatus): boolean {
  return next.phase !== 'paused' || (next.resumable && !held.resumed);
}

function StatusLines({ status }: { readonly status: HostedStatus }) {
  const { t, locale } = useI18n();
  const now = useNow(false);
  const options = { locale, timeZone: localTimeZone(), now };
  const reason = status.reason === null ? null : REASONS.has(status.reason) ? status.reason : 'other';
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
      {reason !== null && (
        <p className="text-sm text-gray-700" data-testid="hosted.reason" data-reason={status.reason}>
          {t(`hosted.reason.${reason}`, { code: String(status.reason) })}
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

export function OrchestratorScreen() {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const navigate = useNavigate();
  const [step, setStep] = useState<Step>('find');
  const [status, setStatus] = useState<HostedStatus | null>(null);
  const [held, setHeld] = useState<Held | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const live = useRef(true);

  useEffect(() => {
    live.current = true;
    const env = {
      tasks: app.tasks,
      confirm: { ...app.tasks, prefs: app.prefs },
      userId: app.userId!,
      rootKey: app.rootKey,
      now: Date.now,
      sleep,
      live: () => live.current,
      prompt: t('hosted.task.prompt'),
      resume: t('hosted.task.resume'),
      title: t('hosted.task.title'),
      label: t('hosted.label'),
    };
    startHosted(env, (next, current) => {
      if (!live.current) return;
      setStep(next);
      setStatus(current);
    }).then(
      (outcome) => {
        if (!live.current) return;
        if ('held' in outcome) {
          setHeld(outcome);
          return;
        }
        // the orchestrator's session runs: its task opens on "Claude Code" (the plain link opens "Details")
        navigate(`/o/${encodeURIComponent(outcome.orgId)}/t/${encodeURIComponent(outcome.taskId)}?tab=terminal`, {
          replace: true,
        });
      },
      (caught: unknown) => live.current && setFailed(errorCode(caught)),
    );
    return () => {
      live.current = false;
    };
  }, [app, attempt, navigate, t]);

  const retry = useCallback(() => {
    setFailed(null);
    setHeld(null);
    setStatus(null);
    setAttempt((count) => count + 1);
  }, []);

  // a held page follows the status live and goes on by itself once it can
  useEffect(() => {
    if (held === null) return undefined;
    let active = true;
    const timer = setInterval(() => {
      loadHosted(app.tasks.client).then(
        (found) => {
          if (!active || found === null) return;
          if (goesOn(held, found.status)) retry();
          else setHeld({ ...held, held: found.status });
        },
        () => undefined, // a failed read changes nothing: the next one follows
      );
    }, HELD_POLL_MS);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [app, held, retry]);

  const shown = held?.held ?? status;
  return (
    <main className="mx-auto flex w-full max-w-xl flex-col gap-4 p-4" data-testid="hosted.screen">
      <h1 className="text-xl font-semibold" data-testid="hosted.title">
        {t('hosted.title')}
      </h1>
      {failed !== null ? (
        <div role="alert" className="flex flex-col gap-2" data-testid="hosted.error" data-code={failed}>
          <p className="font-semibold">{error(failed).title}</p>
          <p>{error(failed).body}</p>
          <button
            type="button"
            className="min-h-11 self-start rounded bg-gray-900 px-4 text-white"
            onClick={retry}
            data-testid="hosted.retry"
          >
            {t('hosted.retry')}
          </button>
        </div>
      ) : (
        <div
          role="status"
          className="flex flex-col gap-1"
          data-testid={held === null ? 'hosted.progress' : 'hosted.held'}
          data-step={step}
        >
          {held === null && (
            <p className="text-sm text-gray-700" data-testid="hosted.step">
              {t(`hosted.step.${step}`)}
            </p>
          )}
          {shown !== null && <StatusLines status={shown} />}
          {held !== null && held.held.resumable && (
            <button
              type="button"
              className="mt-2 min-h-11 self-start rounded bg-gray-900 px-4 text-white"
              onClick={retry}
              data-testid="hosted.resume"
            >
              {t('hosted.resume')}
            </button>
          )}
        </div>
      )}
    </main>
  );
}
