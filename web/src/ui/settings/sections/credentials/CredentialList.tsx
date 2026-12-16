// The stored credentials (06-web.md section 8.2): kind, version, last change and what may be shown of it (GitHub login,
// subscription e-mail, mailbox address and host, the API URL and the number of released workgroups of the DFX debug
// sign-in, the KAS login – never a token, key, password, signature or wallet address), unverifiable records with their
// code, and "Delete" with a confirmation (`DELETE /v1/me/credentials/{kind}`; devices purge their caches). An expired
// subscription token says why the platform cannot renew it and offers "Log in again", the section's login. The Telegram
// bot is named only, with a link to its one place, the section "Telegram" on "Connections", which disconnects it.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { type CredentialKind, deleteCredential, type Summary } from '../../../../core/credentials/records';
import { formatEventTime } from '../../../../core/i18n';
import { requestErrorCode } from '../../../../core/requests/client';
import type { CredentialEntry } from '../../../../core/store/slices/credentials';
import { useI18n } from '../../../i18n';
import { Dialog } from '../../../screens/members/Dialog';
import { useNow } from '../../../countdown/useNow';
import { useAppEnv } from '../../../shell/context';
import { pagePath, sectionAnchor } from '../../pages';
import { useReason } from '../github/reason';
import { section as telegram } from '../telegram';
import { BUTTON, PRIMARY } from './DevicePicker';
import { useUnverifiable } from './unverifiable';
// the texts of the Telegram bot's row (`telegram-bot.list.*`) load with the list, not with the first load
import '../../../../core/i18n/lazy/telegram-bot';
import '../../../../core/i18n/lazy/credentials';

/** The one place of the Telegram bot: the section "Telegram" on its page (a page without an organization). */
const TELEGRAM_PLACE = `${pagePath(telegram.page, null)}#${sectionAnchor(telegram.id)}`;

function useDetail(): (summary: Summary) => string | null {
  const { t } = useI18n();
  return (summary) => {
    switch (summary.kind) {
      case 'github':
        return t('credentials.list.github', { login: summary.login });
      case 'claude_subscription':
        // never without the account: a record whose origin names no address (a setup token) says so
        return summary.email === null
          ? t('credentials.list.email.unknown')
          : t('credentials.list.email', { email: summary.email });
      case 'mailbox':
        return t('credentials.list.mailbox', { email: summary.email, host: summary.host });
      case 'dfx_debug':
        return t('credentials.list.dfx_debug', { url: summary.apiUrl, workgroups: String(summary.wgs.length) });
      case 'anthropic_api_key':
        return null;
      case 'personal_rules':
        return t('credentials.list.rules', { characters: summary.characters });
      case 'kas':
        return t('credentials.list.kas', { login: summary.login });
      case 'cloudflare_pages':
        return t('credentials.list.cloudflare_pages', {
          projects: summary.projects.join(', '),
          workgroups: String(summary.wgs.length),
        });
      case 'telegram_bot':
        // the Telegram bot shows nothing here: its one place is the section "Telegram" (rule E-61)
        return null;
      case 'openai_api_key':
        return null;
      case 'openai_subscription':
        // the second agent program's login: only its expiry (`ProgramExpiry`), like the first program's token
        return null;
    }
  };
}

/** Expiry of the second agent program's subscription login (the owner decision of 2026-12-14: its records are handled
 *  like the first program's); an expired token is highlighted, as `SubscriptionOrigin` does it. */
function ProgramExpiry({
  summary,
  now,
}: {
  readonly summary: Extract<Summary, { kind: 'openai_subscription' }>;
  readonly now: number;
}) {
  const { t, locale } = useI18n();
  if (summary.expiresAt === null) return null;
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const expires = Date.parse(summary.expiresAt);
  const expired = expires <= now;
  const time = formatEventTime(expires, { locale, timeZone, now });
  return (
    <span
      className={expired ? 'font-semibold text-red-800' : 'text-sm text-gray-700'}
      role={expired ? 'alert' : undefined}
      data-testid="credentials.item.openai_subscription.expiry"
      data-expired={expired}
    >
      {t(expired ? 'credentials.list.expired' : 'credentials.list.expires', { time })}
    </span>
  );
}

/** Origin ("long-lived token" / "from the Claude Code login", ADR-056 section 7) and expiry of a subscription token;
 *  an expired token is highlighted, with why the platform cannot renew it and the button "Log in again", which opens
 *  the login of the section (`onRenew`, the flow of "Connect again"). */
function SubscriptionOrigin({
  summary,
  now,
  onRenew,
}: {
  readonly summary: Extract<Summary, { kind: 'claude_subscription' }>;
  readonly now: number;
  readonly onRenew: () => void;
}) {
  const { t, locale } = useI18n();
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const expires = summary.expiresAt === null ? null : Date.parse(summary.expiresAt);
  const expired = expires !== null && expires <= now;
  return (
    <>
      <span data-testid="credentials.item.claude_subscription.origin" data-origin={summary.origin}>
        {t(`credentials.list.origin.${summary.origin}`)}
      </span>
      {expires !== null &&
        (expired ? (
          <>
            <span
              className="font-semibold text-red-800"
              role="alert"
              data-testid="credentials.item.claude_subscription.expiry"
              data-expired
            >
              {t('credentials.list.expired', { time: formatEventTime(expires, { locale, timeZone, now }) })}
            </span>
            <span className="text-sm text-gray-700" data-testid="credentials.item.claude_subscription.why">
              {t(`credentials.list.renew.why.${summary.origin}`)}
            </span>
            <button
              type="button"
              className={`${PRIMARY} self-start`}
              onClick={onRenew}
              data-testid="credentials.item.claude_subscription.renew"
            >
              {t('credentials.list.renew')}
            </button>
          </>
        ) : (
          <span
            className="text-sm text-gray-700"
            data-testid="credentials.item.claude_subscription.expiry"
            data-expired={false}
          >
            {t('credentials.list.expires', { time: formatEventTime(expires, { locale, timeZone, now }) })}
          </span>
        ))}
    </>
  );
}

export function CredentialList({
  entries,
  onChanged,
  onRenew,
}: {
  readonly entries: readonly CredentialEntry[];
  readonly onChanged: () => void;
  /** "Log in again" of an expired subscription token: opens the section's login. */
  readonly onRenew: () => void;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const reason = useReason();
  const detail = useDetail();
  const why = useUnverifiable();
  // "nicht prüfbar" with the code (`useUnverifiable`: for a record whose author is no writer any more the repair of the
  // error catalog); any other code keeps the plain instruction, except for the Telegram bot: its row has no "Delete",
  // so its text only says that the record is not used - the link next to it already points to its one place, the
  // section "Telegram", which connects it again or disconnects it (the row names that place once)
  const unverifiable = (kind: CredentialKind, code: string): string =>
    code === 'author_not_writer' || kind === 'telegram_bot'
      ? why(code, t('telegram-bot.list.unused'))
      : t('credentials.list.unverifiable', { code });
  const [deleting, setDeleting] = useState<CredentialKind | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const now = useNow(false);
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const confirm = async (kind: CredentialKind) => {
    setBusy(true);
    setFailure(null);
    try {
      await deleteCredential(app.tasks, kind);
      setDeleting(null);
      onChanged();
    } catch (error) {
      setFailure(requestErrorCode(error));
    } finally {
      setBusy(false);
    }
  };
  if (entries.length === 0) return <p data-testid="credentials.empty">{t('credentials.list.empty')}</p>;
  return (
    <>
      <ul className="flex flex-col divide-y divide-gray-200" data-testid="credentials.list">
        {entries.map((entry) => {
          const shown = entry.summary === null ? null : detail(entry.summary);
          return (
            <li
              key={entry.kind}
              className="flex flex-wrap items-center gap-3 py-2"
              data-testid={`credentials.item.${entry.kind}`}
              data-status={entry.status}
            >
              <div className="flex min-w-0 flex-1 flex-col">
                <span className="font-medium">{t(`credentials-shell.kind.${entry.kind}`)}</span>
                {shown !== null && <span data-testid={`credentials.item.${entry.kind}.detail`}>{shown}</span>}
                {entry.summary?.kind === 'claude_subscription' && (
                  <SubscriptionOrigin summary={entry.summary} now={now} onRenew={onRenew} />
                )}
                {entry.summary?.kind === 'openai_subscription' && <ProgramExpiry summary={entry.summary} now={now} />}
                {entry.status === 'unverifiable' && (
                  <span
                    role="alert"
                    className="text-sm text-red-800"
                    data-testid={`credentials.item.${entry.kind}.code`}
                  >
                    {unverifiable(entry.kind, String(entry.code))}
                  </span>
                )}
                <span className="text-sm text-gray-600" data-testid={`credentials.item.${entry.kind}.version`}>
                  {t('credentials.list.version', {
                    version: entry.version,
                    time: formatEventTime(Date.parse(entry.updatedAt), { locale, timeZone, now }),
                  })}
                </span>
              </div>
              {entry.kind === 'telegram_bot' ? (
                // the bot's one place is the section "Telegram", which disconnects it: a link there, no second control
                <Link
                  className="text-blue-700 underline"
                  to={TELEGRAM_PLACE}
                  data-testid="credentials.item.telegram_bot.manage"
                >
                  {t('telegram-bot.list.manage')}
                </Link>
              ) : (
                <button
                  type="button"
                  className={BUTTON}
                  onClick={() => setDeleting(entry.kind)}
                  data-testid={`credentials.item.${entry.kind}.delete`}
                >
                  {t('credentials.list.delete')}
                </button>
              )}
            </li>
          );
        })}
      </ul>
      {deleting !== null && (
        <Dialog
          title={t('credentials.delete.title', { kind: t(`credentials-shell.kind.${deleting}`) })}
          testId="credentials.delete.dialog"
          busy={busy}
          onClose={() => setDeleting(null)}
        >
          <p>{t('credentials.delete.body')}</p>
          {failure !== null && (
            <p role="alert" data-testid="credentials.delete.failed" data-code={failure}>
              {t('credentials.delete.failed', { reason: reason(failure) })}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="min-h-11 rounded bg-red-700 px-4 text-white"
              onClick={() => void confirm(deleting)}
              disabled={busy}
              data-testid="credentials.delete.confirm"
            >
              {t('credentials.list.delete')}
            </button>
            <button
              type="button"
              className={BUTTON}
              onClick={() => setDeleting(null)}
              disabled={busy}
              data-testid="credentials.delete.cancel"
            >
              {t('credentials.cancel')}
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}
