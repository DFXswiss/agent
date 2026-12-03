// The page behind the menu entry "Orchestrator" (ADR-320 section 1, ADR-432 section 7): the list of the user's hosted
// orchestrators (the numbered name, the sealed title when it differs, state, device, last use; `loadHosted`, with a hint
// when the hub cut the list) - opening the page reads the list and does nothing else.
// "New orchestrator" creates one more, "Open" starts the chosen one: both show only the progress ("Starting the
// orchestrator…" and the current step) while `startHosted` creates or finds it, waits for its session and approves it
// in the background (no dialog, no further passkey gesture: the unlocked identity of this browser session is the
// approval), then open the task page of the orchestrator, whose default tab is the Claude Code view (ADR-105). A refusal
// shows its message, "Try again" (for the same task once it was created) and "Back to the list". "Close" asks first and
// then closes only that orchestrator's task (`closeHosted`). The route needs the unlocked identity (`shell/guard.ts`):
// an expired sign-in signs in again and comes back here.
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  closeHosted,
  type Hosted,
  type HostedList,
  loadHosted,
  numberedTitle,
  type Step,
  startHosted,
} from '../../../core/agents/hosted';
import { formatEventTime } from '../../../core/i18n';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { useTaskTitle } from '../../pulls/hooks';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import { useDeviceNames } from '../devices/labels';
import { Dialog } from '../members/Dialog';
import '../../../core/i18n/lazy/hosted';

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

const BUTTON = 'min-h-11 rounded border border-gray-400 px-4';
const PRIMARY = 'min-h-11 self-start rounded bg-gray-900 px-4 text-white';
const DANGER = 'min-h-11 rounded bg-red-700 px-4 text-white disabled:opacity-60';

/** A start of "New orchestrator" (`target` null until its task exists) or "Open" (its task). */
interface Start {
  readonly target: string | null;
  readonly step: Step;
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
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const time = (at: number) => formatEventTime(at, { locale, timeZone, now });
  const device = entry.session?.deviceId ?? null;
  const used = entry.agent?.lastUsedAt ?? null;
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
        <span className="text-sm text-gray-600" data-testid="hosted.item.last-used">
          {used === null ? t('hosted.never-used') : t('hosted.last-used', { time: time(used) })}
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
    (target: string | null) => {
      // a start runs until it ends or the page is left ("Back to the list" is offered only after it ended)
      const current = () => live.current;
      setStart({ target, step: target === null ? 'create' : 'find', failed: null });
      const env = {
        tasks: app.tasks,
        confirm: { ...app.tasks, prefs: app.prefs },
        userId: app.userId!,
        rootKey: app.rootKey,
        now: Date.now,
        sleep,
        live: current,
        prompt: t('hosted.task.prompt'),
        title: t('hosted.task.title'),
        label: t('hosted.label'),
      };
      startHosted(env, target, (step, task) => current() && setStart({ target: task, step, failed: null })).then(
        (started) =>
          current() && navigate(`/o/${encodeURIComponent(started.orgId)}/t/${encodeURIComponent(started.taskId)}`),
        (caught: unknown) =>
          current() && setStart((last) => ({ target: last!.target, step: last!.step, failed: errorCode(caught) })),
      );
    },
    [app, navigate, t],
  );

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
    return (
      <main className="mx-auto flex w-full max-w-xl flex-col gap-4 p-4" data-testid="hosted.screen">
        <h1 className="text-xl font-semibold" data-testid="hosted.title">
          {t('hosted.title')}
        </h1>
        {start.failed === null ? (
          <div role="status" className="flex flex-col gap-1" data-testid="hosted.progress" data-step={start.step}>
            <p className="font-medium">{t('hosted.starting')}</p>
            <p className="text-sm text-gray-700" data-testid="hosted.step">
              {t(`hosted.step.${start.step}`)}
            </p>
          </div>
        ) : (
          <div role="alert" className="flex flex-col gap-2" data-testid="hosted.error" data-code={start.failed}>
            <p className="font-semibold">{error(start.failed).title}</p>
            <p>{error(start.failed).body}</p>
            <div className="flex flex-wrap gap-2">
              <button type="button" className={PRIMARY} onClick={() => begin(start.target)} data-testid="hosted.retry">
                {t('hosted.retry')}
              </button>
              <button type="button" className={BUTTON} onClick={back} data-testid="hosted.back">
                {t('hosted.back')}
              </button>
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
