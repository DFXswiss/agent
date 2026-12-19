// "Link a Telegram account": the device request `telegram.link` to the device of the hosted orchestrator's main session
// (`core/credentials/telegram.ts`), sent from the click on the button, or the note that all accounts are linked.
// Without a hosted orchestrator on a device that is running, connecting or paused (`LINK_PHASES`) the flow says so and
// points to the page "Orchestrator". Otherwise it shows the code and the deep link to the bot - only with `username`,
// which the section passes only while the hub reports the bot `ok` (the record's username is what the user typed, not
// checked by `getMe`); without it the text to send the code by hand - and follows the request
// (`useRequestView`, `checkProgress`): the expiry the hub keeps for the request (`expires_at` of its view, once read)
// as the countdown of GitHub's device code (`CodeExpiry`, only while the request is open), `done` (the runner wrote the
// record with the account; the section reads it again), expired (wrong codes never end the request: the device counts
// them per Telegram sender) or another failure with its reason. "Close" (offered once the start has its outcome) leads
// back to the button; while the request is still open it first sends its follow-up `{cancel: true}` (`cancelLink`, best
// effort), so the device drops the code and it links nothing any more.
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { checkProgress } from '../../../../core/credentials/login';
import { MAX_ACCOUNTS } from '../../../../core/credentials/telegram-body';
import { cancelLink, deepLink, linkDevice, newLinkCode, startLink } from '../../../../core/credentials/telegram';
import { type PreparedRequest, type RequestView, requestErrorCode } from '../../../../core/requests/client';
import { CodeExpiry } from '../../../countdown/CodeExpiry';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useRequestView } from '../credentials/useRequestView';
import { useReason } from '../github/reason';
import '../../../../core/i18n/lazy/credentials';

const ID = 'tglink';

type Phase =
  | { readonly kind: 'idle' }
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
          : t('credentials.read-failed', { reason: reason(readError) })}
      </p>
    );
  if (progress.step === 'done')
    return (
      <p role="status" data-testid={`${ID}.done`}>
        {t('telegram-bot.link.done')}
      </p>
    );
  // the expired code says what the countdown said at its end (`CodeExpiry`'s text of the area `countdown`)
  const text =
    progress.code === 'timeout'
      ? t('countdown.code.expired')
      : t('telegram-bot.link.failed', { reason: reason(progress.code) });
  return (
    <p role="alert" data-testid={`${ID}.failed`} data-code={progress.code}>
      {text}
    </p>
  );
}

function CloseButton({ onClick }: { readonly onClick: () => void }) {
  const { t } = useI18n();
  return (
    <button type="button" className={BUTTON} onClick={onClick} data-testid={`${ID}.close`}>
      {t('credentials.close')}
    </button>
  );
}

/** The code, the deep link, the hub's expiry of the request, its outcome and "Close", which ends a request that is still
 *  open (`cancelLink`, best effort: a refusal is ignored, the device's expiry ends it anyway). */
function LinkRequest({
  prepared,
  code,
  username,
  onLinked,
  onClose,
}: {
  readonly prepared: PreparedRequest;
  readonly code: string;
  readonly username: string | null;
  readonly onLinked: () => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { view, readError } = useRequestView(prepared);
  const waiting = view === null || checkProgress(view).step === 'waiting';
  // the countdown belongs to the open request only: once it ended, its step says so (an expired code once)
  const open = view !== null && waiting;
  const close = () => {
    // not read yet or still waiting: the device still holds the code, so it would still link
    if (waiting) void cancelLink(app.tasks, prepared).catch(() => undefined);
    onClose();
  };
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
      {open && <CodeExpiry expiresAt={view.expiresAt} testId={ID} />}
      <Outcome view={view} readError={readError} onLinked={onLinked} />
      <CloseButton onClick={close} />
    </>
  );
}

export function TelegramLink({
  username,
  full,
  onLinked,
}: {
  readonly username: string | null;
  /** All `MAX_ACCOUNTS` accounts are linked: no new link is offered (an open flow stays until it is closed). */
  readonly full: boolean;
  readonly onLinked: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [phase, setPhase] = useState<Phase>({ kind: 'idle' });
  // the request is sent from the user's click, never from an effect; "Close" is offered once the start has its
  // outcome, so no earlier start can answer into a later one
  const start = async () => {
    setPhase({ kind: 'checking' });
    try {
      const found = await linkDevice(app.tasks);
      if ('missing' in found) {
        setPhase({ kind: 'missing' });
        return;
      }
      const code = newLinkCode();
      setPhase({ kind: 'request', prepared: await startLink(app.tasks, found.device, code), code });
    } catch (error) {
      setPhase({ kind: 'error', code: requestErrorCode(error) });
    }
  };
  if (phase.kind === 'idle')
    return full ? (
      <p data-testid="telegram.accounts.full">{t('telegram-bot.accounts.full', { count: MAX_ACCOUNTS })}</p>
    ) : (
      <button type="button" className={PRIMARY} onClick={() => void start()} data-testid="telegram.link">
        {t('telegram-bot.link.start')}
      </button>
    );
  return (
    <section className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4" data-testid={ID}>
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
        <LinkRequest
          prepared={phase.prepared}
          code={phase.code}
          username={username}
          onLinked={onLinked}
          onClose={() => setPhase({ kind: 'idle' })}
        />
      )}
      {(phase.kind === 'missing' || phase.kind === 'error') && (
        <CloseButton onClick={() => setPhase({ kind: 'idle' })} />
      )}
    </section>
  );
}
