// "Link a Telegram account": the device request `telegram.link` to the device of the hosted orchestrator's main session
// (`core/credentials/telegram.ts`). Without a running or paused hosted orchestrator the flow says so and points to the
// page "Orchestrator". Otherwise it shows the code, the deep link to the bot and the expiry, and follows the request
// (`useRequestView`, `checkProgress`): `done` (the runner wrote the record with the account; the section reads it
// again), expired, too many wrong codes (`code_invalid`) or another failure.
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { checkProgress } from '../../../../core/credentials/login';
import { deepLink, LINK_TTL_MS, linkDevice, newLinkCode, startLink } from '../../../../core/credentials/telegram';
import { formatEventTime } from '../../../../core/i18n';
import { type PreparedRequest, requestErrorCode } from '../../../../core/requests/client';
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
  | { readonly kind: 'request'; readonly prepared: PreparedRequest; readonly code: string; readonly until: number }
  | { readonly kind: 'error'; readonly code: string };

function Outcome({ prepared, onLinked }: { readonly prepared: PreparedRequest; readonly onLinked: () => void }) {
  const { t } = useI18n();
  const reason = useReason();
  const { view, readError } = useRequestView(prepared);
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
      : progress.code === 'code_invalid'
        ? t('telegram-bot.link.invalid')
        : t('telegram-bot.link.failed', { reason: reason(progress.code) });
  return (
    <p role="alert" data-testid={`${ID}.failed`} data-code={progress.code}>
      {text}
    </p>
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
  const { t, locale } = useI18n();
  const reason = useReason();
  const now = useNow(false);
  const [phase, setPhase] = useState<Phase>({ kind: 'checking' });
  useEffect(() => {
    let live = true;
    const begin = async (): Promise<Phase> => {
      const found = await linkDevice(app.tasks);
      if ('missing' in found) return { kind: 'missing' };
      const code = newLinkCode();
      const until = app.tasks.now() + LINK_TTL_MS;
      return { kind: 'request', prepared: await startLink(app.tasks, found.device, code), code, until };
    };
    begin().then(
      (next) => live && setPhase(next),
      (error: unknown) => live && setPhase({ kind: 'error', code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app]);
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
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
        <>
          <p data-testid={`${ID}.code`}>{t('telegram-bot.link.code', { code: phase.code })}</p>
          {username === null ? (
            <p data-testid={`${ID}.no-username`}>{t('telegram-bot.link.no-username')}</p>
          ) : (
            <a
              className="self-start text-blue-700 underline"
              href={deepLink(username, phase.code)}
              target="_blank"
              rel="noopener noreferrer"
              data-testid={`${ID}.deep`}
            >
              {t('telegram-bot.link.deep')}
            </a>
          )}
          <p data-testid={`${ID}.expires`}>
            {t('telegram-bot.link.expires', { time: formatEventTime(phase.until, { locale, timeZone, now }) })}
          </p>
          <Outcome prepared={phase.prepared} onLinked={onLinked} />
        </>
      )}
      <button type="button" className={BUTTON} onClick={onClose} data-testid={`${ID}.close`}>
        {t('telegram-bot.link.close')}
      </button>
    </section>
  );
}
