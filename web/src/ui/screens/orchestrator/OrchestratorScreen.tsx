// The page behind the menu entry "Orchestrator" (ADR-320 section 1): it shows only the progress ("Starting the
// orchestrator…" and the current step) while `startHosted` finds or creates the user's hosted orchestrator, waits for
// its session and approves it in the background (no dialog, no further passkey gesture: the unlocked identity of this
// browser session is the approval). Then it opens the task page of the orchestrator on its tab "Claude Code"
// (`?tab=terminal`, ADR-105: starting an agent opens it). A refusal shows its message and "Try again". The route needs the unlocked identity
// (`shell/guard.ts`): an expired sign-in signs in again and comes back here.
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { type Step, startHosted } from '../../../core/agents/hosted';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import '../../../core/i18n/lazy/hosted';

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export function OrchestratorScreen() {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const navigate = useNavigate();
  const [step, setStep] = useState<Step>('find');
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
      title: t('hosted.task.title'),
      label: t('hosted.label'),
    };
    startHosted(env, (next) => live.current && setStep(next)).then(
      (started) =>
        live.current &&
        // the orchestrator's session was started: its task opens on "Claude Code" (the plain link opens "Details")
        navigate(`/o/${encodeURIComponent(started.orgId)}/t/${encodeURIComponent(started.taskId)}?tab=terminal`, {
          replace: true,
        }),
      (caught: unknown) => live.current && setFailed(errorCode(caught)),
    );
    return () => {
      live.current = false;
    };
  }, [app, attempt, navigate, t]);

  const retry = useCallback(() => {
    setFailed(null);
    setAttempt((count) => count + 1);
  }, []);
  return (
    <main className="mx-auto flex w-full max-w-xl flex-col gap-4 p-4" data-testid="hosted.screen">
      <h1 className="text-xl font-semibold" data-testid="hosted.title">
        {t('hosted.title')}
      </h1>
      {failed === null ? (
        <div role="status" className="flex flex-col gap-1" data-testid="hosted.progress" data-step={step}>
          <p className="font-medium">{t('hosted.starting')}</p>
          <p className="text-sm text-gray-700" data-testid="hosted.step">
            {t(`hosted.step.${step}`)}
          </p>
        </div>
      ) : (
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
      )}
    </main>
  );
}
