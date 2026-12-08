// "Link a Telegram account": the device request `telegram.link` to the device of the hosted orchestrator's main session
// (`core/credentials/telegram.ts`). Without a hosted orchestrator on a device that is running, connecting or paused
// (`LINK_PHASES`) the flow says so and points to the page "Orchestrator". Otherwise it shows the code and the deep link to the bot, and follows the request
// (`useRequestView`, `checkProgress`): the expiry the hub keeps for the request (`expires_at` of its view, once read),
// `done` (the runner wrote the record with the account; the section reads it again), expired (wrong codes never end the
// request: the device counts them per Telegram sender) or another failure with its reason.
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { checkProgress } from '../../../../core/credentials/login';
import { deepLink, linkDevice, newLinkCode, startLink } from '../../../../core/credentials/telegram';
import { formatEventTime } from '../../../../core/i18n';
import { type PreparedRequest, type RequestView, requestErrorCode } from '../../../../core/requests/client';
import { useNow } from '../../../countdown/useNow';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { BUTTON } from '../credentials/DevicePicker';
import { useRequestView } from '../credentials/useRequestView';
import { useReason } from '../github/reason';

const ID = 'tglink';

type Phase =
  | { readonly kind: 'checking' }
  | { readonly kind: 'missing' }
  | { readonly kind: 'request'; readonly prepared: PreparedRequest; readonly code: string }
  | { readonly kind: 'error'; readonly code: string };

function Outcome({
  view,
  readError,
  onLinked,
}: {
  readonly view: RequestView | null;
  readonly readError: string | null;
  readonly onLinked: () => void;
}) {
  const { t } = useI18n();
  const reason = useReason();
  const progress = view === null ? { step: 'waiting' as const } : checkProgress(view);
  const done = progress.step === 'done';
  useEffect(() => {
    if (done) onLinked();
  }, [done, onLinked]);
  if (progress.step === 'waiting')
    return (
      <p aria-live="polite" data-testid={`${ID}.waiting`} data-read-error={readError ?? ''}>
        {readError === null
          ? t('telegram-bot.link.waiting')
          : t('telegram-bot.link.read-failed', { reason: reason(readError) })}
      </p>
    );
  if (progress.step === 'done')
    return (
      <p role="status" data-testid={`${ID}.done`}>
        {t('telegram-bot.link.done')}
      </p>
    );
  const text =
    progress.code === 'timeout'
      ? t('telegram-bot.link.expired')
      : t('telegram-bot.link.failed', { reason: reason(progress.code) });
  return (
    <p role="alert" data-testid={`${ID}.failed`} data-code={progress.code}>
      {text}
    </p>
  );
}

/** The code, the deep link, the hub's expiry of the request and its outcome. */
function LinkRequest({
  prepared,
  code,
  username,
  onLinked,
}: {
  readonly prepared: PreparedRequest;
  readonly code: string;
  readonly username: string | null;
  readonly onLinked: () => void;
}) {
  const { t, locale } = useI18n();
  const now = useNow(false);
  const { view, readError } = useRequestView(prepared);
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return (
    <>
      <p data-testid={`${ID}.code`}>{t('telegram-bot.link.code', { code })}</p>
      {username === null ? (
        <p data-testid={`${ID}.no-username`}>{t('telegram-bot.link.no-username')}</p>
      ) : (
        <a
          className="self-start text-blue-700 underline"
          href={deepLink(username, code)}
          target="_blank"
          rel="noopener noreferrer"
          data-testid={`${ID}.deep`}
        >
          {t('telegram-bot.link.deep')}
        </a>
      )}
      {view !== null && (
        <p data-testid={`${ID}.expires`} data-at={view.expiresAt}>
          {t('telegram-bot.link.expires', { time: formatEventTime(view.expiresAt, { locale, timeZone, now }) })}
        </p>
      )}
      <Outcome view={view} readError={readError} onLinked={onLinked} />
    </>
  );
}

export function TelegramLink({
  username,
  onLinked,
  onClose,
}: {
  readonly username: string | null;
  readonly onLinked: () => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [phase, setPhase] = useState<Phase>({ kind: 'checking' });
  useEffect(() => {
    let live = true;
    const begin = async (): Promise<Phase> => {
      const found = await linkDevice(app.tasks);
      if ('missing' in found) return { kind: 'missing' };
      const code = newLinkCode();
      return { kind: 'request', prepared: await startLink(app.tasks, found.device, code), code };
    };
    begin().then(
      (next) => live && setPhase(next),
      (error: unknown) => live && setPhase({ kind: 'error', code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app]);
  return (
    <section className="flex flex-col gap-3 rounded border border-gray-300 p-4" data-testid={ID}>
      {phase.kind === 'checking' && <p data-testid={`${ID}.checking`}>{t('telegram-bot.link.checking')}</p>}
      {phase.kind === 'missing' && (
        <>
          <p data-testid={`${ID}.missing`}>{t('telegram-bot.link.no-orchestrator')}</p>
          <Link className="self-start text-blue-700 underline" to="/orchestrator" data-testid={`${ID}.orchestrator`}>
            {t('telegram-bot.link.open-orchestrator')}
          </Link>
        </>
      )}
      {phase.kind === 'error' && (
        <p role="alert" data-testid={`${ID}.failed`} data-code={phase.code}>
          {t('telegram-bot.link.failed', { reason: reason(phase.code) })}
        </p>
      )}
      {phase.kind === 'request' && (
        <LinkRequest prepared={phase.prepared} code={phase.code} username={username} onLinked={onLinked} />
      )}
      <button type="button" className={BUTTON} onClick={onClose} data-testid={`${ID}.close`}>
        {t('telegram-bot.link.close')}
      </button>
    </section>
  );
}
