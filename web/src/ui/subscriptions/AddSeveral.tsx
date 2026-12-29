// "Add several subscriptions" (KOR-73, ADR-100 section 2): one row per subscription (provider, label, how it signs in,
// the data of a new account, its own mailbox; at most `MAX_BATCH` rows), one choice of the organizations that may use
// them, and one button that starts every login, paced, on a device that runs logins of its provider side by side
// (`addSubscriptions`, each in its own sandbox and slot; no further one once the dialog is closed). The progress of each
// subscription is shown in its row, which names its provider (SUB-PROVIDER), as soon as its login started
// (`LoginRequest`: stages, the check for humans, link and code, done or failed); "again" restarts the login of that row
// alone. Each row chooses its provider (`ProgramChoice`, a new row the one of the row above it), both with the same
// form. No record is written before its login is complete: the device stores it with the account's own address and the
// mailbox of its row, then its use is set (`CompleteSubscription.tsx`); closing before that says so (`CloseLogin`). A
// login that fails leaves nothing behind.
import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import {
  type BatchEntry,
  type BatchPlace,
  type BatchStarted,
  addSubscriptions,
  batchLogin,
  MAX_BATCH,
  type NoDeviceCause,
  noDeviceCause,
  type Program,
  PURPOSES,
  startSubscriptionLogin,
  subscriptionDevices,
} from '../../core/credentials/subscriptions';
import { EMAIL_RE } from '../../core/requests/bodies';
import type { PreparedRequest } from '../../core/requests/client';
import { providerName } from '../../core/subscriptions/subscriptions';
import { Info, InfoRow } from '../calm/Info';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { LoginRequest } from '../settings/sections/credentials/LoginFlow';
import { useAppEnv } from '../shell/context';
import { RELOAD_MS } from './addedPace';
import { labelOr } from './AddSubscription';
import { CloseLogin } from './CloseLogin';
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
  ProgramChoice,
  useProgram,
} from './fields';
import { CompleteSubscription } from './CompleteSubscription';
import { failureCode, useRefusal } from './refusal';
import '../../core/i18n/lazy/subscription-login';

const INPUT = 'min-h-11 rounded border border-gray-400 px-4';

interface Row {
  readonly key: number;
  readonly program: Program;
  readonly name: string;
  /** Signed in through the user's own mailbox. */
  readonly automatic: boolean;
  readonly email: string;
  readonly mailbox: MailboxDraft;
  readonly account: AccountDraft;
}

const emptyRow = (key: number, program: Program): Row => ({
  key,
  program,
  name: '',
  automatic: false,
  email: '',
  mailbox: EMPTY_MAILBOX,
  account: EMPTY_ACCOUNT,
});

/** The entry of a row: it always says its name, '' without one, and the organizations of the batch. */
type RowEntry = BatchEntry & Required<Pick<BatchEntry, 'name' | 'orgs'>>;

/** The batch entry of a row for a login of `program` (`null` while it is not valid); only an automatic login signs in
 *  with the address, and a row with its own mailbox is always one (`startSubscriptionLogin`). */
export function entryOf(row: Row, orgs: readonly string[], program: Program): RowEntry | null {
  const { automatic } = row;
  const email = row.email.trim();
  if (!labelOr(row.name, 64)) return null;
  if (automatic && !(email === '' || (EMAIL_RE.test(email) && email.length <= 254))) return null;
  const mailbox = mailboxOf(row.mailbox);
  const account = automatic ? accountOf(row.account) : undefined;
  if (mailbox === null || account === null) return null;
  return {
    program,
    name: row.name,
    orgs,
    ...(mailbox !== undefined && { mailbox }),
    ...(automatic && { automatic, email }),
    ...(account !== undefined && { account }),
  };
}

function Started({
  place,
  entry,
  started,
  onDone,
}: {
  readonly place: BatchPlace;
  readonly entry: RowEntry;
  readonly started: BatchStarted;
  /** The login of this subscription is stored, its use too. */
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
    if (entry.orgs.length > 0) setStage('complete');
    else finished();
  }, [entry, finished]);
  const again = async () => {
    setError(null);
    setPrepared(null);
    try {
      const input = { ...batchLogin(id, entry), screen: place.screen };
      setPrepared(await startSubscriptionLogin(app.tasks, place.device, input, true));
    } catch (failure) {
      setError(failureCode(failure));
    }
  };
  return (
    <li
      className="flex flex-col gap-2 rounded-lg border border-gray-300 p-4"
      data-testid={`subbatch.row.${started.subscriptionId}`}
    >
      {/* by what was entered: until the login is complete there is no record that names its address */}
      <h4 className="font-semibold [overflow-wrap:anywhere]">
        {entry.name.trim() || entry.email || entry.mailbox?.email || id}
      </h4>
      <p className="text-sm text-gray-700" data-testid="subbatch.provider" data-provider={entry.program}>
        {providerName(entry.program)}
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
      {prepared !== null && (
        <LoginRequest program={entry.program} prepared={prepared} onDone={loggedIn} onRetry={() => void again()} />
      )}
      {stage === 'complete' && <CompleteSubscription id={id} orgs={entry.orgs} onDone={finished} />}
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
  const { both, offered, program: chosen } = useProgram();
  const [rows, setRows] = useState<readonly Row[]>([emptyRow(1, chosen), emptyRow(2, chosen)]);
  const [orgs, setOrgs] = useState<readonly string[]>([]);
  const [phase, setPhase] = useState<
    | { readonly kind: 'form' }
    | { readonly kind: 'starting' }
    | { readonly kind: 'none'; readonly cause: NoDeviceCause }
    | { readonly kind: 'error'; readonly code: string }
    | {
        readonly kind: 'started';
        readonly places: Readonly<Partial<Record<Program, BatchPlace>>>;
        readonly entries: readonly RowEntry[];
      }
  >({ kind: 'form' });
  const [startedRows, setStartedRows] = useState<readonly BatchStarted[]>([]);
  const entries = rows.map((row) => entryOf(row, orgs, offered.includes(row.program) ? row.program : chosen));
  const valid = entries.every((entry) => entry !== null);
  const change = (key: number, next: Partial<Row>) =>
    setRows(rows.map((row) => (row.key === key ? { ...row, ...next } : row)));
  // the list is read again after finished rows at most once per `RELOAD_MS` (a batch of ten would read it ten times);
  // closing the dialog reads it at once when a read is due, and starts no further login of the batch
  const mounted = useRef(false);
  const reload = useRef<{ timer: ReturnType<typeof setTimeout>; run: () => void } | null>(null);
  const ended = useRef<readonly string[]>([]);
  const [done, setDone] = useState<ReadonlySet<string>>(new Set());
  const added = useCallback(
    (id: string) => {
      setDone((ids) => new Set(ids).add(id));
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
  // a started login whose chosen use is saved only once it is done (`CloseLogin`)
  const pending =
    phase.kind === 'started' && orgs.length > 0 && startedRows.some((row) => !done.has(row.subscriptionId));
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
    const ready = entries.filter((entry): entry is RowEntry => entry !== null);
    setPhase({ kind: 'starting' });
    try {
      const places: Partial<Record<Program, BatchPlace>> = {};
      for (const program of new Set(ready.map((entry) => entry.program))) {
        const found = await subscriptionDevices(app.tasks, program);
        // without a device that runs logins of this provider side by side no login starts: why (a missing login
        // program is named, 2026-12-07)
        if (found.preselected === null || !found.parallel)
          return setPhase({ kind: 'none', cause: await noDeviceCause(app.tasks, PURPOSES[program].parallel) });
        places[program] = { device: found.preselected, screen: found.screen };
      }
      // each row shows its progress as soon as its login started (the starts are paced, `START_SPACING_MS`)
      setPhase({ kind: 'started', places, entries: ready });
      const onStarted = (started: BatchStarted) => setStartedRows((rows) => [...rows, started]);
      await addSubscriptions(app.tasks, places, ready, { onStarted, active: () => mounted.current });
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
              {both && (
                <ProgramChoice
                  id={`subbatch.entry.${index}`}
                  value={row.program}
                  onChange={(program) => change(row.key, { program })}
                />
              )}
              <label htmlFor={`subbatch-${row.key}-name`}>{t('subscription-login.org.name-optional')}</label>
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
            onClick={() =>
              // one row at least always stands (it alone has no "Remove"): the new one takes its provider
              setRows((listed) =>
                listed.length >= MAX_BATCH
                  ? listed
                  : [...listed, emptyRow(Math.max(...listed.map((row) => row.key)) + 1, listed.at(-1)!.program)],
              )
            }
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
            {startedRows.map((started, index) => {
              const entry = phase.entries[index] as RowEntry;
              const place = phase.places[entry.program] as BatchPlace;
              return (
                <Started key={started.subscriptionId} place={place} entry={entry} started={started} onDone={added} />
              );
            })}
          </ul>
        </>
      )}
      <CloseLogin pending={pending} onClose={onClose} testId="subbatch.close" />
    </section>
  );
}
