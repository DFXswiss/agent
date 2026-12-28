// "Add several subscriptions" (KOR-73, ADR-100 section 2): one row per subscription (label, how it signs in, the data
// of a new account, its own mailbox; at most `MAX_BATCH` rows), one choice of the organizations that may use them, and
// one button that starts every login, paced, on a device that runs logins side by side (`addSubscriptions`, each in its
// own sandbox and slot; no further one once the dialog is closed). The progress of each subscription is shown in its
// row, which names its provider (SUB-PROVIDER), as soon as its login started (`LoginRequest`: stages, the check for
// humans, link and code, done or failed); "again" restarts the login of that row alone. No record is written before its login is complete: the device stores it
// with the account's own address and the mailbox of its row, then its use is set (`CompleteSubscription.tsx`). A login
// that fails leaves nothing behind.
import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import {
  type BatchEntry,
  type BatchStarted,
  addSubscriptions,
  batchLogin,
  MAX_BATCH,
  type NoDeviceCause,
  noDeviceCause,
  PARALLEL,
  startSubscriptionLogin,
  subscriptionDevices,
} from '../../core/credentials/subscriptions';
import { EMAIL_RE, isLabel } from '../../core/requests/bodies';
import type { PreparedRequest } from '../../core/requests/client';
import { providerName } from '../../core/subscriptions/subscriptions';
import { Info, InfoRow } from '../calm/Info';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { LoginRequest } from '../settings/sections/credentials/LoginFlow';
import { useAppEnv } from '../shell/context';
import { RELOAD_MS } from './addedPace';
import {
  AccountFields,
  type AccountDraft,
  accountOf,
  EMPTY_ACCOUNT,
  EMPTY_MAILBOX,
  MailboxFields,
  type MailboxDraft,
  mailboxOf,
  OrgChoice,
} from './fields';
import { CompleteSubscription } from './CompleteSubscription';
import { failureCode, useRefusal } from './refusal';
import '../../core/i18n/lazy/subscription-login';

const INPUT = 'min-h-11 rounded border border-gray-400 px-4';

interface Row {
  readonly key: number;
  readonly name: string;
  /** Signed in through the user's own mailbox. */
  readonly automatic: boolean;
  readonly email: string;
  readonly mailbox: MailboxDraft;
  readonly account: AccountDraft;
}

const emptyRow = (key: number): Row => ({
  key,
  name: '',
  automatic: false,
  email: '',
  mailbox: EMPTY_MAILBOX,
  account: EMPTY_ACCOUNT,
});

/** The batch entry of a row (`null` while it is not valid); only an automatic login signs in with the address, and a
 *  row with its own mailbox is always one (`startSubscriptionLogin`). */
export function entryOf(row: Row, orgs: readonly string[]): BatchEntry | null {
  const { automatic } = row;
  const email = row.email.trim();
  if (!isLabel(row.name.trim(), 64)) return null;
  if (automatic && !(email === '' || (EMAIL_RE.test(email) && email.length <= 254))) return null;
  const mailbox = mailboxOf(row.mailbox);
  const account = automatic ? accountOf(row.account) : undefined;
  if (mailbox === null || account === null) return null;
  return {
    name: row.name,
    orgs,
    ...(mailbox !== undefined && { mailbox }),
    ...(automatic && { automatic, email }),
    ...(account !== undefined && { account }),
  };
}

function Started({
  device,
  screen,
  entry,
  started,
  onDone,
}: {
  readonly device: string;
  /** The device can offer the login's screen (`LoginInput.screen`). */
  readonly screen: boolean;
  readonly entry: BatchEntry;
  readonly started: BatchStarted;
  readonly onDone: (id: string) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const [prepared, setPrepared] = useState<PreparedRequest | null>('prepared' in started ? started.prepared : null);
  const [error, setError] = useState<string | null>('error' in started ? started.error : null);
  const [stage, setStage] = useState<'login' | 'complete' | 'done'>('login');
  // stable: the login calls it from an effect each time it changes
  const id = started.subscriptionId;
  const finished = useCallback(() => {
    setStage('done');
    onDone(id);
  }, [onDone, id]);
  const loggedIn = useCallback(() => {
    if ((entry.orgs ?? []).length > 0) setStage('complete');
    else finished();
  }, [entry, finished]);
  const again = async () => {
    setError(null);
    setPrepared(null);
    try {
      setPrepared(await startSubscriptionLogin(app.tasks, device, { ...batchLogin(id, entry), screen }, true));
    } catch (failure) {
      setError(failureCode(failure));
    }
  };
  return (
    <li
      className="flex flex-col gap-2 rounded-lg border border-gray-300 p-4"
      data-testid={`subbatch.row.${started.subscriptionId}`}
    >
      {/* by the entered name: until the login is complete there is no record that names its address */}
      <h4 className="font-semibold [overflow-wrap:anywhere]">{entry.name}</h4>
      {/* every login of a batch is one of the first program (`startSubscriptionLogin`) */}
      <p className="text-sm text-gray-700" data-testid="subbatch.provider" data-provider="claude">
        {providerName('claude')}
      </p>
      {error !== null && (
        <>
          <p role="alert" data-testid="subbatch.start-failed" data-code={error}>
            {t('subscription-login.batch.start-failed', { reason: reason(error) })}
          </p>
          <button type="button" className={BUTTON} onClick={() => void again()} data-testid="subbatch.again">
            {t('subscription-login.retry')}
          </button>
        </>
      )}
      {prepared !== null && <LoginRequest prepared={prepared} onDone={loggedIn} onRetry={() => void again()} />}
      {stage === 'complete' && <CompleteSubscription id={id} orgs={entry.orgs ?? []} onDone={finished} />}
      {stage === 'done' && (
        <p role="status" data-testid="subbatch.done">
          {t('subscription-login.batch.done')}
        </p>
      )}
    </li>
  );
}

export function AddSeveral({
  onAdded,
  onClose,
}: {
  /** Logins of the batch ended: the IDs of the new subscriptions, which the list names seconds later (`useAdded`). */
  readonly onAdded: (ids: readonly string[]) => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useRefusal();
  const [rows, setRows] = useState<readonly Row[]>([emptyRow(1), emptyRow(2)]);
  const [orgs, setOrgs] = useState<readonly string[]>([]);
  const [phase, setPhase] = useState<
    | { readonly kind: 'form' }
    | { readonly kind: 'starting' }
    | { readonly kind: 'none'; readonly cause: NoDeviceCause }
    | { readonly kind: 'error'; readonly code: string }
    | {
        readonly kind: 'started';
        readonly device: string;
        readonly screen: boolean;
        readonly entries: readonly BatchEntry[];
      }
  >({ kind: 'form' });
  const [startedRows, setStartedRows] = useState<readonly BatchStarted[]>([]);
  const entries = rows.map((row) => entryOf(row, orgs));
  const valid = entries.every((entry) => entry !== null);
  const change = (key: number, next: Partial<Row>) =>
    setRows(rows.map((row) => (row.key === key ? { ...row, ...next } : row)));
  // the list is read again after finished rows at most once per `RELOAD_MS` (a batch of ten would read it ten times);
  // closing the dialog reads it at once when a read is due, and starts no further login of the batch
  const mounted = useRef(false);
  const reload = useRef<{ timer: ReturnType<typeof setTimeout>; run: () => void } | null>(null);
  const ended = useRef<readonly string[]>([]);
  const added = useCallback(
    (id: string) => {
      ended.current = [...ended.current, id];
      if (reload.current !== null) return;
      const run = () => {
        const ids = ended.current;
        reload.current = null;
        ended.current = [];
        onAdded(ids);
      };
      reload.current = { timer: setTimeout(run, RELOAD_MS), run };
    },
    [onAdded],
  );
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      const due = reload.current;
      if (due === null) return;
      clearTimeout(due.timer);
      due.run();
    };
  }, []);
  const start = async (event: FormEvent) => {
    event.preventDefault();
    const ready = entries.filter((entry): entry is BatchEntry => entry !== null);
    setPhase({ kind: 'starting' });
    try {
      const found = await subscriptionDevices(app.tasks);
      const device = found.preselected;
      // without a device that runs logins side by side: why (a missing login program is named, 2026-12-07)
      if (device === null || !found.parallel)
        return setPhase({ kind: 'none', cause: await noDeviceCause(app.tasks, PARALLEL) });
      // each row shows its progress as soon as its login started (the starts are paced, `START_SPACING_MS`)
      const { screen } = found;
      setPhase({ kind: 'started', device, screen, entries: ready });
      const onStarted = (started: BatchStarted) => setStartedRows((rows) => [...rows, started]);
      await addSubscriptions(app.tasks, device, ready, { onStarted, active: () => mounted.current, screen });
    } catch (error) {
      setPhase({ kind: 'error', code: failureCode(error) });
    }
  };
  return (
    <section className="flex flex-col gap-4 rounded-lg border border-gray-300 p-4" data-testid="subbatch">
      <InfoRow
        info={
          <Info topic={t('subscription-login.batch')} testId="subbatch.info">
            {t('subscription-login.batch.intro')}
          </Info>
        }
      >
        <h3 className="font-semibold">{t('subscription-login.batch')}</h3>
      </InfoRow>
      {phase.kind === 'form' && (
        <form className="flex flex-col gap-4" onSubmit={(event) => void start(event)} data-testid="subbatch.form">
          {rows.map((row, index) => (
            <fieldset
              key={row.key}
              className="flex flex-col gap-1 rounded-lg border border-gray-200 p-4"
              data-testid={`subbatch.entry.${index}`}
            >
              <legend>{t('subscription-login.batch.row', { number: index + 1 })}</legend>
              <label htmlFor={`subbatch-${row.key}-name`}>{t('subscription-login.name')}</label>
              <input
                id={`subbatch-${row.key}-name`}
                className={INPUT}
                maxLength={64}
                value={row.name}
                onChange={(event) => change(row.key, { name: event.target.value })}
                data-testid={`subbatch.entry.${index}.name`}
              />
              <label className="flex min-h-11 items-center gap-2">
                <input
                  type="checkbox"
                  checked={row.automatic}
                  onChange={() => change(row.key, { automatic: !row.automatic })}
                  data-testid={`subbatch.entry.${index}.automatic`}
                />
                {t('subscription-login.automatic')}
              </label>
              {row.automatic && (
                <>
                  <label htmlFor={`subbatch-${row.key}-email`}>{t('subscription-login.email')}</label>
                  <input
                    id={`subbatch-${row.key}-email`}
                    type="email"
                    className={INPUT}
                    maxLength={254}
                    value={row.email}
                    onChange={(event) => change(row.key, { email: event.target.value })}
                    data-testid={`subbatch.entry.${index}.email`}
                  />
                  <AccountFields
                    id={`subbatch.entry.${index}.account`}
                    value={row.account}
                    onChange={(account) => change(row.key, { account })}
                  />
                </>
              )}
              <MailboxFields
                id={`subbatch.entry.${index}.mailbox`}
                value={row.mailbox}
                onChange={(mailbox) => change(row.key, { mailbox })}
              />
              {rows.length > 1 && (
                <button
                  type="button"
                  className={BUTTON}
                  onClick={() => setRows(rows.filter((item) => item.key !== row.key))}
                  data-testid={`subbatch.entry.${index}.remove`}
                >
                  {t('subscription-login.batch.remove-row')}
                </button>
              )}
            </fieldset>
          ))}
          <button
            type="button"
            className={BUTTON}
            disabled={rows.length >= MAX_BATCH}
            aria-describedby={rows.length >= MAX_BATCH ? 'subbatch-most' : undefined}
            onClick={() => setRows([...rows, emptyRow(Math.max(...rows.map((row) => row.key)) + 1)])}
            data-testid="subbatch.add-row"
          >
            {t('subscription-login.batch.add-row')}
          </button>
          {rows.length >= MAX_BATCH && (
            <p id="subbatch-most" className="text-sm text-gray-600" role="status" data-testid="subbatch.most">
              {t('subscription-login.batch.most', { max: MAX_BATCH })}
            </p>
          )}
          <OrgChoice id="subbatch.orgs" value={orgs} onChange={setOrgs} />
          <button type="submit" className={PRIMARY} disabled={!valid} data-testid="subbatch.start">
            {t('subscription-login.batch.start')}
          </button>
        </form>
      )}
      {phase.kind === 'starting' && (
        <p aria-live="polite" data-testid="subbatch.starting">
          {t('subscription-login.starting')}
        </p>
      )}
      {phase.kind === 'none' && (
        <p role="alert" data-testid="subbatch.no-device" data-code={phase.cause ?? ''}>
          {phase.cause === 'login_cli_missing'
            ? t('subscription-login.login-cli-missing')
            : t('subscription-login.batch.no-device')}
        </p>
      )}
      {phase.kind === 'error' && (
        <p role="alert" data-testid="subbatch.failed" data-code={phase.code}>
          {t('subscription-login.failed', { reason: reason(phase.code) })}
        </p>
      )}
      {phase.kind === 'started' && (
        <>
          <h4 className="font-semibold">{t('subscription-login.batch.progress')}</h4>
          <ul className="flex flex-col gap-2" data-testid="subbatch.progress">
            {startedRows.map((started, index) => (
              <Started
                key={started.subscriptionId}
                device={phase.device}
                screen={phase.screen}
                entry={phase.entries[index] as BatchEntry}
                started={started}
                onDone={added}
              />
            ))}
          </ul>
        </>
      )}
      <button type="button" className={BUTTON} onClick={onClose} data-testid="subbatch.close">
        {t('subscription-login.close')}
      </button>
    </section>
  );
}
