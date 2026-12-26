// Settings section "Telegram": the user's own Telegram bot for the hosted orchestrator, its one place (rule E-61).
// - Without a bot: the notice that Telegram bot chats are not end-to-end encrypted, its confirmation and its button, in
//   English and German whatever the language of the interface (`NOTICE_LOCALES`), confirmed first, then the token (a
//   password field; its text lives only in this form until the sealing call and is cleared after it) and the optional
//   username for the deep link. `bot_in_use` (another account's bot) has its own sentence.
// - With a bot: its ID and username, the confirmed notice, the state the hub reports (`GET /v1/me/telegram`, shown as
//   it is; read again every `STATUS_POLL_MS` while it is `unchecked`), the linked Telegram accounts (user ID and link
//   time; each removable), "Link a Telegram account" (`TelegramLink`, with the deep link only while the state is `ok`:
//   `deepLinkName`) and "Disconnect the bot" with one confirmation. While the hub reports `token_revoked` or
//   `mismatch`, whose texts ask to connect the bot again, the same notice and token form follow the state: a new token
//   of the same bot keeps the linked accounts (`connectTelegram`).
// The record is opened and sealed in the browser under the user's `CK` (`core/credentials/telegram`); the token never
// reaches this view from the record.
import { useCallback, useEffect, useRef, useState } from 'react';
import '../../../../core/i18n/lazy/telegram-bot';
import { MAX_ACCOUNTS } from '../../../../core/credentials/telegram-body';
import { deleteCredential } from '../../../../core/credentials/records';
import {
  connectTelegram,
  KIND,
  loadTelegramStatus,
  parseToken,
  parseUsername,
  readTelegram,
  removeAccount,
  type TelegramRecord,
  type TelegramState,
  type TelegramStatus,
} from '../../../../core/credentials/telegram';
import { catalogs, formatClock, type Locale, translate } from '../../../../core/i18n';
import { requestErrorCode } from '../../../../core/requests/client';
import { Info, InfoRow } from '../../../calm/Info';
import { useNow } from '../../../countdown/useNow';
import { useI18n } from '../../../i18n';
import { Dialog } from '../../../screens/members/Dialog';
import { DialogActions } from '../../../responsive/Sheet';
import { useAppEnv } from '../../../shell/context';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useUnverifiable } from '../credentials/unverifiable';
import { useReason } from '../github/reason';
import { TelegramLink } from './TelegramLink';
import '../../../../core/i18n/lazy/credentials';

type Status =
  { readonly kind: 'ready'; readonly value: TelegramStatus | null } | { readonly kind: 'error'; readonly code: string };

interface Ready {
  readonly kind: 'ready';
  readonly record: TelegramRecord;
  readonly status: Status;
}

/** How often the hub's state of the bot is read again while it is `unchecked` (`TelegramView`). */
const STATUS_POLL_MS = 5_000;

/** The notice on end-to-end encryption and its confirmation are shown in English and German, whatever the language of
 *  the interface (ADR-706 section 5). */
const NOTICE_LOCALES: readonly Locale[] = ['en', 'de'];

/** The notice's title and text in one of the two fixed languages (`NOTICE_LOCALES`), written out once each: a `.map`
 *  over the languages would count as list markup (`tests/scripts/list-markup.test.ts`). The title runs in before the
 *  text, in bold with a colon of its own (ADR-796 C2: the notice stands in full in both languages). */
function NoticeText({ locale }: { readonly locale: Locale }) {
  return (
    <p lang={locale} data-testid={`telegram.notice.${locale}`}>
      <span className="font-medium after:content-[':']">
        {translate(catalogs, locale, 'telegram-bot.notice.title')}
      </span>{' '}
      {translate(catalogs, locale, 'telegram-bot.notice.body')}
    </p>
  );
}

/** The confirmation's sentence in one of the two fixed languages. */
function NoticeConfirm({ locale }: { readonly locale: Locale }) {
  return (
    <span lang={locale} data-testid={`telegram.notice.confirm.${locale}`}>
      {translate(catalogs, locale, 'telegram-bot.notice.confirm')}
    </span>
  );
}

type State =
  // the shown bot stays while it is read again, so an open link flow and its outcome stay visible
  | { readonly kind: 'loading'; readonly previous: Ready | null }
  | Ready
  | { readonly kind: 'error'; readonly code: string };

function useTime(): (ms: number) => string {
  const { locale } = useI18n();
  const now = useNow(false);
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return (ms) => formatClock(ms, { locale, timeZone, now });
}

/** The notice, its confirmation and the token form (module comment); `username` prefills the bot's username of the
 *  stored record when the same bot is connected again. */
function ConnectForm({
  onConnected,
  username: stored = null,
}: {
  readonly onConnected: () => void;
  readonly username?: string | null;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [understood, setUnderstood] = useState(false);
  const [confirmedAt, setConfirmedAt] = useState<number | null>(null);
  const [token, setToken] = useState('');
  const [username, setUsername] = useState(stored ?? '');
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  if (confirmedAt === null)
    return (
      <div className="flex flex-col gap-2 border-t border-gray-200 pt-4" data-testid="telegram.notice">
        {/* one element per language of `NOTICE_LOCALES`, written out (no list markup: tests/scripts/list-markup) */}
        <NoticeText locale="en" />
        <NoticeText locale="de" />
        <label className="flex items-start gap-2">
          <input
            type="checkbox"
            checked={understood}
            onChange={(event) => setUnderstood(event.target.checked)}
            data-testid="telegram.notice.confirm"
          />
          <span className="flex flex-col gap-1">
            <NoticeConfirm locale="en" />
            <NoticeConfirm locale="de" />
          </span>
        </label>
        <button
          type="button"
          className={PRIMARY}
          disabled={!understood}
          onClick={() => setConfirmedAt(app.tasks.now())}
          data-testid="telegram.notice.continue"
        >
          {NOTICE_LOCALES.map((locale) => translate(catalogs, locale, 'telegram-bot.notice.continue')).join(' / ')}
        </button>
      </div>
    );
  const tokenOk = parseToken(token) !== null;
  const usernameOk = parseUsername(username) !== false;
  const submit = async () => {
    setBusy(true);
    setFailure(null);
    try {
      await connectTelegram(app.tasks, { token, username, noticeConfirmedAt: confirmedAt });
      onConnected();
    } catch (error) {
      setFailure(requestErrorCode(error));
    } finally {
      // the token stays in this form only until the sealing call
      setToken('');
      setBusy(false);
    }
  };
  return (
    <form
      className="flex flex-col gap-2"
      data-testid="telegram.form"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      <label className="flex flex-col gap-1">
        <span>{t('telegram-bot.token.label')}</span>
        <input
          type="password"
          autoComplete="off"
          className="min-h-11 rounded-[10px] border border-gray-300 bg-white px-4 text-sm"
          value={token}
          onChange={(event) => setToken(event.target.value)}
          data-testid="telegram.token"
        />
      </label>
      {token !== '' && !tokenOk && (
        <p role="alert" className="text-sm text-red-800" data-testid="telegram.token.invalid">
          {t('telegram-bot.token.invalid')}
        </p>
      )}
      <label className="flex flex-col gap-1">
        <span>{t('telegram-bot.username.label')}</span>
        <input
          type="text"
          autoComplete="off"
          className="min-h-11 rounded-[10px] border border-gray-300 bg-white px-4 text-sm"
          value={username}
          onChange={(event) => setUsername(event.target.value)}
          data-testid="telegram.username"
        />
      </label>
      {!usernameOk && (
        <p role="alert" className="text-sm text-red-800" data-testid="telegram.username.invalid">
          {t('telegram-bot.username.invalid')}
        </p>
      )}
      {failure !== null && (
        <p role="alert" data-testid="telegram.connect.failed" data-code={failure}>
          {t('credentials.save-failed', {
            // `bot_in_use` is a reason of `id_conflict` (contracts/common.json), not a code of the error catalog
            reason: failure === 'bot_in_use' ? t('telegram-bot.bot-in-use') : reason(failure),
          })}
        </p>
      )}
      {busy && <p data-testid="telegram.connecting">{t('telegram-bot.connecting')}</p>}
      <button
        type="submit"
        className={PRIMARY}
        disabled={busy || !tokenOk || !usernameOk}
        data-testid="telegram.connect"
      >
        {t('telegram-bot.connect')}
      </button>
    </form>
  );
}

/** The states of the hub whose text asks the user to connect the bot again (a new token). */
const RECONNECT_STATES: readonly TelegramState[] = ['token_revoked', 'mismatch'];

/** Whether the hub's state of a bot whose record opens asks for a new token: the token form is shown with it. */
const reconnects = (status: Status): boolean =>
  status.kind === 'ready' && status.value !== null && RECONNECT_STATES.includes(status.value.state);

function StatusLine({ status }: { readonly status: Status }) {
  const { t } = useI18n();
  const reason = useReason();
  const time = useTime();
  if (status.kind === 'error')
    return (
      <p role="alert" data-testid="telegram.status.failed" data-code={status.code}>
        {t('telegram-bot.status.failed', { reason: reason(status.code) })}
      </p>
    );
  const value = status.value;
  if (value === null) return <p data-testid="telegram.status.none">{t('telegram-bot.status.none')}</p>;
  return (
    <div className="flex flex-col gap-1" data-testid="telegram.status" data-state={value.state}>
      <p data-testid="telegram.status.state">{t(`telegram-bot.status.${value.state}`)}</p>
      {value.stateAt !== null && (
        <p className="text-sm text-gray-600" data-testid="telegram.status.since">
          {t('telegram-bot.status.since', { time: time(value.stateAt) })}
        </p>
      )}
      <p className="text-sm" data-testid="telegram.status.refused">
        {t('telegram-bot.status.refused', { count: value.refused })}
      </p>
      <p className="text-sm" data-testid="telegram.status.blocked">
        {t('telegram-bot.status.blocked', { count: value.blocked })}
      </p>
    </div>
  );
}

/** The username the deep link of a link may use: the record's only while the hub reports the bot `ok`. The record's
 *  `bot_username` is what the user typed when connecting, never checked against `getMe`; while the device has not
 *  accepted the token (any other state, or none) the link offers the code to send by hand (ADR-706 section 7). */
const deepLinkName = (record: Extract<TelegramRecord, { status: 'verified' }>, status: Status): string | null =>
  status.kind === 'ready' && status.value?.state === 'ok' ? record.botUsername : null;

function Accounts({
  record,
  username,
  onChanged,
  loading,
}: {
  readonly record: Extract<TelegramRecord, { status: 'verified' }>;
  /** The bot's username for the deep link (`deepLinkName`), null for the code by hand. */
  readonly username: string | null;
  readonly onChanged: () => void;
  /** The section reads the record again: what it shows may be outdated, so no "Remove" starts a write on it. */
  readonly loading: boolean;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const time = useTime();
  const [failure, setFailure] = useState<string | null>(null);
  // the account whose removal runs: every "Remove" waits for it, so a second click starts no second write (the
  // `removing` of the task links, `TaskLinks`)
  const [removing, setRemoving] = useState<number | null>(null);
  const remove = async (userId: number) => {
    setRemoving(userId);
    setFailure(null);
    try {
      await removeAccount(app.tasks, userId);
      onChanged();
    } catch (error) {
      setFailure(requestErrorCode(error));
    } finally {
      setRemoving(null);
    }
  };
  return (
    <div className="flex flex-col gap-2" data-testid="telegram.accounts">
      <InfoRow
        info={
          <Info topic={t('telegram-bot.accounts.title')} testId="telegram.accounts.info">
            {t('telegram-bot.accounts.about')}
          </Info>
        }
      >
        <p className="font-medium">{t('telegram-bot.accounts.title')}</p>
      </InfoRow>
      {record.accounts.length === 0 ? (
        <p data-testid="telegram.accounts.empty">{t('telegram-bot.accounts.empty')}</p>
      ) : (
        <ul className="flex flex-col divide-y divide-gray-200">
          {record.accounts.map((item) => (
            <li
              key={item.userId}
              className="flex flex-wrap items-center gap-4 py-2"
              data-testid={`telegram.account.${item.userId}`}
            >
              <div className="flex min-w-0 flex-1 flex-col">
                <span>{t('telegram-bot.accounts.item', { id: String(item.userId) })}</span>
                <span className="text-sm text-gray-600">
                  {t('telegram-bot.accounts.linked', { time: time(item.linkedAt) })}
                </span>
              </div>
              <button
                type="button"
                className={BUTTON}
                disabled={removing !== null || loading}
                aria-busy={removing === item.userId}
                onClick={() => void remove(item.userId)}
                data-testid={`telegram.account.${item.userId}.remove`}
              >
                {t(removing === item.userId ? 'telegram-bot.accounts.removing' : 'telegram-bot.accounts.remove')}
              </button>
            </li>
          ))}
        </ul>
      )}
      {failure !== null && (
        <p role="alert" data-testid="telegram.accounts.failed" data-code={failure}>
          {t('credentials.save-failed', { reason: reason(failure) })}
        </p>
      )}
      <TelegramLink username={username} full={record.accounts.length >= MAX_ACCOUNTS} onLinked={onChanged} />
    </div>
  );
}

// `loading`: the section reads again; no Disconnect then, as no Remove (a click on what the section showed before could
// delete a bot connected meanwhile, for example in another tab), and an open confirmation closes
function Disconnect({ onDone, loading }: { readonly onDone: () => void; readonly loading: boolean }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  // a reload that starts while the confirmation is open (a link that ended meanwhile, for example) closes it: it asked
  // about what the section showed before the read (React's state adjusted during render, no effect)
  const [reading, setReading] = useState(loading);
  if (loading !== reading) {
    setReading(loading);
    if (loading && !busy) {
      setAsking(false);
      setFailure(null);
    }
  }
  const confirm = async () => {
    setBusy(true);
    setFailure(null);
    try {
      await deleteCredential(app.tasks, KIND);
      // closed before the reload, which keeps the section (and this dialog) on screen while it reads, as "Delete" of
      // the stored credentials does: no second confirmation of a delete that went through
      setAsking(false);
      onDone();
    } catch (error) {
      setFailure(requestErrorCode(error));
    } finally {
      setBusy(false);
    }
  };
  // the confirmation deletes the bot's credential record, as "Delete" of the stored credentials does
  // (`CredentialList`): the same modal `Dialog`
  return (
    <>
      <button
        type="button"
        className={BUTTON}
        disabled={loading}
        onClick={() => setAsking(true)}
        data-testid="telegram.disconnect"
      >
        {t('telegram-bot.disconnect')}
      </button>
      {asking && (
        <Dialog
          title={t('telegram-bot.disconnect')}
          testId="telegram.disconnect.confirm"
          busy={busy}
          onClose={() => setAsking(false)}
        >
          <p>{t('telegram-bot.disconnect.confirm')}</p>
          {failure !== null && (
            <p role="alert" data-testid="telegram.disconnect.failed" data-code={failure}>
              {t('credentials.delete.failed', { reason: reason(failure) })}
            </p>
          )}
          <DialogActions>
            <button
              type="button"
              className={BUTTON}
              onClick={() => setAsking(false)}
              disabled={busy}
              data-testid="telegram.disconnect.no"
            >
              {t('credentials.cancel')}
            </button>
            <button
              type="button"
              className={PRIMARY}
              onClick={() => void confirm()}
              disabled={busy || loading}
              data-testid="telegram.disconnect.yes"
            >
              {t('telegram-bot.disconnect.yes')}
            </button>
          </DialogActions>
        </Dialog>
      )}
    </>
  );
}

export function TelegramView() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const time = useTime();
  // the text the credential list shows for the same record (`author_not_writer` names its repair)
  const unverifiable = useUnverifiable();
  const [state, setState] = useState<State>({ kind: 'loading', previous: null });
  // a reload while one still reads keeps the section it shows (its flows and outcomes stay mounted)
  const reload = useCallback(
    () =>
      setState((current) => ({
        kind: 'loading',
        previous: current.kind === 'ready' ? current : current.kind === 'loading' ? current.previous : null,
      })),
    [],
  );
  useEffect(() => {
    if (state.kind !== 'loading') return;
    let live = true;
    const load = async (): Promise<Ready> => {
      const record = await readTelegram(app.tasks);
      if (record.status === 'none') return { kind: 'ready', record, status: { kind: 'ready', value: null } };
      let status: Status;
      try {
        status = { kind: 'ready', value: await loadTelegramStatus(app.tasks) };
      } catch (error) {
        status = { kind: 'error', code: requestErrorCode(error) };
      }
      return { kind: 'ready', record, status };
    };
    load().then(
      (next) => live && setState(next),
      (error: unknown) => live && setState({ kind: 'error', code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, state]);
  // the device checks a new token soon after the write: while the hub reports `unchecked`, its state is read again
  // every `STATUS_POLL_MS` (only the state, not the record), until any other state or answer, or the section goes
  const unchecked =
    state.kind === 'ready' && state.status.kind === 'ready' && state.status.value?.state === 'unchecked';
  // the section is on screen: an answer that comes after it went changes nothing
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  // the state read last: a read of the status applies only to the state it was asked for
  const latest = useRef<Ready | null>(null);
  useEffect(() => {
    latest.current = state.kind === 'ready' ? state : null;
  }, [state]);
  useEffect(() => {
    if (!unchecked) return;
    let asking = false;
    const timer = setInterval(() => {
      if (asking) return; // one read at a time
      asking = true;
      const asked = latest.current;
      loadTelegramStatus(app.tasks).then(
        (value) => {
          asking = false;
          if (!mounted.current) return;
          // a reload that started (or ended) meanwhile reads the state itself: its answer wins, this one is dropped
          setState((current) => (current === asked ? { ...current, status: { kind: 'ready', value } } : current));
        },
        () => {
          asking = false; // a failed read keeps the shown state; the next tick asks again
        },
      );
    }, STATUS_POLL_MS);
    return () => clearInterval(timer);
  }, [app, unchecked]);
  const shown = state.kind === 'ready' ? state : state.kind === 'loading' ? state.previous : null;
  const record: TelegramRecord | null = shown?.record ?? null;
  const status: Status | null = shown?.status ?? null;
  return (
    <section className="flex flex-col gap-4" data-testid="telegram.section">
      {state.kind === 'loading' && state.previous === null && (
        <p aria-live="polite" data-testid="telegram.reading">
          {t('telegram-bot.loading')}
        </p>
      )}
      {state.kind === 'error' && (
        <>
          <p role="alert" data-testid="telegram.failed" data-code={state.code}>
            {t('telegram-bot.load-failed', { reason: reason(state.code) })}
          </p>
          <button type="button" className={BUTTON} onClick={reload} data-testid="telegram.retry">
            {t('credentials.retry')}
          </button>
        </>
      )}
      {record?.status === 'none' && <ConnectForm onConnected={reload} />}
      {/* the token form and Disconnect stay for every code, also `author_not_writer`: the credential list keeps its
          "Delete" for such a record too (`CredentialList`), and a new token or a disconnect is the repair */}
      {record?.status === 'unverifiable' && status !== null && (
        <>
          <p role="alert" className="text-red-800" data-testid="telegram.unverifiable" data-code={record.code}>
            {unverifiable(record.code, `${t('telegram-bot.list.unused')} ${t('telegram-bot.unverifiable.action')}`)}
          </p>
          <StatusLine status={status} />
          <ConnectForm onConnected={reload} />
          <Disconnect onDone={reload} loading={state.kind === 'loading'} />
        </>
      )}
      {record?.status === 'verified' && status !== null && (
        <>
          <div className="flex flex-col" data-testid="telegram.bot" data-bot={record.botId}>
            <span className="font-medium">{t('telegram-bot.bot.id', { id: String(record.botId) })}</span>
            {record.botUsername !== null && (
              <span data-testid="telegram.bot.username">
                {t('telegram-bot.bot.username', { name: record.botUsername })}
              </span>
            )}
            <span className="text-sm text-gray-600" data-testid="telegram.bot.notice">
              {t('telegram-bot.bot.notice', { time: time(record.noticeConfirmedAt) })}
            </span>
          </div>
          <p className="font-medium">{t('telegram-bot.status.title')}</p>
          <StatusLine status={status} />
          {reconnects(status) && <ConnectForm onConnected={reload} username={record.botUsername} />}
          <Accounts
            record={record}
            username={deepLinkName(record, status)}
            onChanged={reload}
            loading={state.kind === 'loading'}
          />
          <Disconnect onDone={reload} loading={state.kind === 'loading'} />
        </>
      )}
    </section>
  );
}

export default TelegramView;
