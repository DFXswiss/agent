// The button "Bildschirm übernehmen" of an open platform browser (ADR-106 section 3a; 06-web.md section 5.4b), in the
// live view and on the chat card. Only the task's owner sees it, as only the owner may take the screen over
// (`agent_runner.vnc.requests.session_offer`), and it starts something only while the browser is open.
//
// One click asks the session's device for the screen, shows the one-time password ready to copy and opens Screen
// Sharing on the person's Mac through the link of `core/browser/takeover.ts`. When nothing took the link, the install
// command of the helper is named (`ui/window-link.ts`). The password stays until the device says that the connection
// ended; then the reason stands here, also after the browser closed, with the way to start again while it is open.
//
// `LoginTakeOver` is the same button beside the picture of a subscription login whose check for humans waits
// (06-web.md section 8.2): whoever started the login on this page may take it over, while the device offers its screen.
import './texts';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  offerLoginScreen,
  offerScreen,
  screenLink,
  screenPass,
  type TakeOverProgress,
  takeOverProgress,
} from '../../core/browser/takeover';
import type { VncEnd } from '../../core/requests/bodies';
import { type PreparedRequest, requestErrorCode } from '../../core/requests/client';
import { watchRequest } from '../../core/requests/watch';
import { CopyButton } from '../calm/CopyButton';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { followWithHandler, INSTALL_COMMAND } from '../window-link';

const PRIMARY = 'min-h-11 self-start rounded bg-blue-700 px-4 text-white disabled:opacity-50';
const SECONDARY = 'min-h-11 self-start rounded border border-gray-300 px-4 disabled:opacity-50';

export interface TakeOverProps {
  readonly session: string;
  /** The `browser_id` of the platform browser shown here, null without one. */
  readonly browser: string | null;
  /** Whether that browser is open. */
  readonly open: boolean;
}

type Sending = Promise<PreparedRequest>;

/** The newest take-over of each screen (`screenOf`) by store, from the click on: the chat replaces the card of a browser
 *  that closed, and the person must still see there why the connection ended. */
const HELD = new WeakMap<object, Map<string, Sending>>();

/** A browser of a session: the ID of a browser is unique on its device only. */
const screenOf = (session: string, browser: string | null): string => `${session} ${browser}`;

function hold(store: object, screen: string, sending: Sending): void {
  const held = HELD.get(store) ?? new Map<string, Sending>();
  HELD.set(store, held.set(screen, sending));
}

/** The requests whose viewer opened by itself already: a replaced card does not open it again. */
const OPENED = new WeakSet<PreparedRequest>();

/** The session's device when the signed-in person owns the session's task, else null. */
function useOwnDevice(session: string): string | null {
  const { app } = useAppEnv();
  return useStore((state) => {
    const row = state.tasks.sessions[session]?.row;
    const owner = row === undefined ? undefined : state.tasks.tasks[row.task_id]?.owner_id;
    return row !== undefined && owner !== undefined && owner === state.me.userId ? row.device_id : null;
  }, app.store);
}

/** The offered screen: opens the viewer once by itself, then on the button. */
function Offered({
  prepared,
  offer,
}: {
  readonly prepared: PreparedRequest;
  readonly offer: Extract<TakeOverProgress, { step: 'offered' }>;
}) {
  const request = prepared.id;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const { key, password } = offer;
  const [missing, setMissing] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const waiting = useRef<() => void>(() => undefined);
  const shown = useRef(true);
  const openViewer = useCallback(() => {
    waiting.current();
    screenPass(app.tasks, request).then(
      (pass) => {
        if (!shown.current) return;
        setFailed(null);
        waiting.current = followWithHandler(screenLink(request, pass, key), 'browser.takeover.link', (taken) =>
          setMissing(!taken),
        );
      },
      (error: unknown) => {
        if (shown.current) setFailed(requestErrorCode(error));
      },
    );
  }, [app, request, key]);
  useEffect(() => {
    shown.current = true;
    if (!OPENED.has(prepared)) {
      OPENED.add(prepared);
      openViewer();
    }
    return () => {
      shown.current = false;
      waiting.current();
    };
  }, [prepared, openViewer]);
  return (
    <div className="flex flex-col gap-2" data-testid="browser.takeover.offered">
      <p className="flex flex-wrap items-center gap-2">
        <span>{t('browser.takeover.password')}</span>
        <span className="font-mono text-xl font-semibold tracking-widest" data-testid="browser.takeover.password">
          {password}
        </span>
        <CopyButton
          text={password}
          label={t('browser.takeover.copy')}
          status={{ copied: t('browser.takeover.copied'), failed: t('browser.takeover.copy.failed') }}
          testId="browser.takeover.copy"
        />
      </p>
      <p className="text-sm text-gray-700">{t('browser.takeover.hint')}</p>
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="browser.takeover.link.failed" data-code={failed}>
          {t('browser.takeover.failed', { reason: reason(failed) })}
        </p>
      )}
      {missing && (
        <p role="status" className="text-sm text-gray-900" data-testid="browser.takeover.missing">
          {t('browser.takeover.missing', { command: INSTALL_COMMAND })}
        </p>
      )}
      <button type="button" className={SECONDARY} onClick={openViewer} data-testid="browser.takeover.reopen">
        {t('browser.takeover.reopen')}
      </button>
    </div>
  );
}

/** The take-over of the browser shown now: another session or browser starts anew, and one that closed (null) keeps
 *  the state of the browser before it, so the reason of its end stays visible. */
export function TakeOver({ session, browser, open }: TakeOverProps) {
  const { app } = useAppEnv();
  const [shown, setShown] = useState({ session, browser });
  if (session !== shown.session || (browser !== null && browser !== shown.browser)) setShown({ session, browser });
  const device = useOwnDevice(shown.session);
  if (device === null) return null;
  const screen = screenOf(shown.session, shown.browser);
  const ask = () => offerScreen(app.tasks, device, shown.session, shown.browser as string);
  return <Screen key={screen} screen={screen} open={open && browser !== null} ask={ask} />;
}

/** The screen of a login (its `claude.login` or `program.login` request). */
const loginScreenOf = (login: PreparedRequest): string => `login ${login.id}`;

/** Whether the screen of `login` was asked for on this page. The connection's end arrives apart from the login's own,
 *  so whoever shows such a login keeps it until the person closes it (`SubscriptionLogin`). */
export const loginTakenOver = (store: object, login: PreparedRequest): boolean =>
  HELD.get(store)?.has(loginScreenOf(login)) ?? false;

/** The take-over of the login `login` (its `claude.login` or `program.login` request) while its check for humans waits
 *  (`open`); the reason of its end stays after the check is gone. */
export function LoginTakeOver({ login, open }: { readonly login: PreparedRequest; readonly open: boolean }) {
  const { app } = useAppEnv();
  const ask = () => offerLoginScreen(app.tasks, login);
  const screen = loginScreenOf(login);
  return <Screen key={screen} screen={screen} open={open} ask={ask} login />;
}

/** The text that says why a connection ended; two reasons name what the screen belonged to. */
const endText = (reason: VncEnd, login: boolean) =>
  login && (reason === 'ended' || reason === 'unreachable')
    ? (`browser.takeover.login.${reason}` as const)
    : (`browser.takeover.ended.${reason}` as const);

/** The button of one screen (`screen` names it in `HELD`) and the state of its newest take-over; `ask` sends the
 *  request for it. */
function Screen({
  screen,
  open,
  ask,
  login = false,
}: {
  readonly screen: string;
  readonly open: boolean;
  readonly ask: () => Sending;
  readonly login?: boolean;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [sending, setSending] = useState<Sending | null>(() => HELD.get(app.store)?.get(screen) ?? null);
  const [prepared, setPrepared] = useState<PreparedRequest | null>(null);
  const [progress, setProgress] = useState<TakeOverProgress | null>(sending === null ? null : { step: 'waiting' });
  useEffect(() => {
    if (sending === null) return;
    let left = false;
    let stop: () => void = () => undefined;
    sending.then(
      (sent) => {
        if (left) return;
        setPrepared(sent);
        stop = watchRequest(app.tasks, sent, { onView: (view) => setProgress(takeOverProgress(view)) });
      },
      (error: unknown) => {
        if (!left) setProgress({ step: 'failed', code: requestErrorCode(error) });
      },
    );
    return () => {
      left = true;
      stop();
    };
  }, [app, sending]);
  const running = progress?.step === 'waiting' || progress?.step === 'offered';
  const start = () => {
    const asked = ask();
    hold(app.store, screen, asked);
    setProgress({ step: 'waiting' });
    setSending(asked);
  };
  if (!open && progress === null) return null;
  return (
    <div className="flex flex-col gap-2" data-testid="browser.takeover" data-step={progress?.step ?? 'idle'}>
      {progress?.step === 'waiting' && (
        <p role="status" className="text-sm" data-testid="browser.takeover.waiting">
          {t('browser.takeover.waiting')}
        </p>
      )}
      {progress?.step === 'offered' && prepared !== null && <Offered prepared={prepared} offer={progress} />}
      {progress?.step === 'ended' && (
        <p role="status" className="text-sm" data-testid="browser.takeover.ended" data-reason={progress.reason}>
          {t(endText(progress.reason, login), { command: INSTALL_COMMAND })}
        </p>
      )}
      {progress?.step === 'failed' && (
        <p
          role="alert"
          className="text-sm text-red-800"
          data-testid="browser.takeover.failed"
          data-code={progress.code}
        >
          {t('browser.takeover.failed', { reason: reason(progress.code) })}
        </p>
      )}
      {open && !running && (
        <button type="button" className={PRIMARY} onClick={start} data-testid="browser.takeover.start">
          {t(progress === null ? 'browser.takeover.start' : 'browser.takeover.again')}
        </button>
      )}
    </div>
  );
}
