// "Add several subscriptions" (KOR-73, ADR-100 section 2): one row per subscription (provider, label, address, its own
// mailbox, the data of a new account; at most `MAX_BATCH` rows), one choice of the organizations that may use them, and
// one button that starts every login, paced, on a device that runs logins of its provider side by side
// (`addSubscriptions`, each in its own sandbox and slot; no further one once the dialog is closed). The progress of
// each subscription is shown in its row, which names its provider (SUB-PROVIDER), as soon as its login started
// (`LoginRequest`: stages, the check for humans, link and code, done or failed); "again" restarts the login of that row
// alone. Each row chooses its provider (`ProgramChoice`, a new row the one of the row above it), both with the same
// form.
import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import {
  type BatchEntry,
  type BatchPlace,
  type BatchStarted,
  addSubscriptions,
  batchInput,
  finishLogin,
  MAX_BATCH,
  type NoDeviceCause,
  noDeviceCause,
  orgsAfterLogin,
  type Program,
  PURPOSES,
  startSubscriptionLogin,
  subscriptionDevices,
} from '../../core/credentials/subscriptions';
import { EMAIL_RE } from '../../core/requests/bodies';
import { type PreparedRequest, requestErrorCode } from '../../core/requests/client';
import { providerName } from '../../core/subscriptions/subscriptions';
import { Info, InfoRow } from '../calm/Info';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { LoginRequest } from '../settings/sections/credentials/LoginFlow';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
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
import '../../core/i18n/lazy/subscription-login';

const INPUT = 'min-h-11 rounded border border-gray-400 px-4';
/** The least time between two reads of the list after finished rows of a batch. */
const RELOAD_MS = 5000;

interface Row {
  readonly key: number;
  readonly program: Program;
  readonly name: string;
  readonly email: string;
  readonly mailbox: MailboxDraft;
  readonly account: AccountDraft;
}

const emptyRow = (key: number, program: Program): Row => ({
  key,
  program,
  name: '',
  email: '',
  mailbox: EMPTY_MAILBOX,
  account: EMPTY_ACCOUNT,
});

/** The batch entry of a row for a login of `program` (`null` while it is not valid). */
export function entryOf(row: Row, orgs: readonly string[], program: Program): BatchEntry | null {
  const email = row.email.trim();
  if (!labelOr(row.name, 64) || !(email === '' || (EMAIL_RE.test(email) && email.length <= 254))) return null;
  const mailbox = mailboxOf(row.mailbox);
  const account = mailbox === undefined ? undefined : accountOf(row.account);
  if (mailbox === null || account === null) return null;
  return {
    program,
    record: { name: row.name, email, orgs, ...(mailbox !== undefined && { mailbox }) },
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
  readonly entry: BatchEntry;
  readonly started: BatchStarted;
  /** The login of this subscription is stored, its use too. */
  readonly onDone: (id: string) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [prepared, setPrepared] = useState<PreparedRequest | null>('prepared' in started ? started.prepared : null);
  const [error, setError] = useState<string | null>('error' in started ? started.error : null);
  // the login is stored, its use is not yet (`finishLogin`)
  const [unfinished, setUnfinished] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  // stable: the login calls it from an effect each time it changes
  const finished = useCallback(() => {
    finishLogin(app.tasks, batchInput(started.subscriptionId, entry)).then(
      () => {
        setUnfinished(null);
        setDone(true);
        onDone(started.subscriptionId);
      },
      (failure: unknown) => setUnfinished(requestErrorCode(failure)),
    );
  }, [app, entry, onDone, started.subscriptionId]);
  const again = async () => {
    setError(null);
    setPrepared(null);
    try {
      // with the record again: written when the first attempt did not, left alone when it did
      const input = batchInput(started.subscriptionId, entry, place.screen);
      setPrepared(await startSubscriptionLogin(app.tasks, place.device, input, true));
    } catch (failure) {
      setError(requestErrorCode(failure));
    }
  };
  return (
    <li
      className="flex flex-col gap-2 rounded-lg border border-gray-300 p-4"
      data-testid={`subbatch.row.${started.subscriptionId}`}
    >
      <h4 className="font-semibold">
        {entry.record.name?.trim() || entry.record.email || entry.record.mailbox?.email || started.subscriptionId}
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
        <LoginRequest program={entry.program} prepared={prepared} onDone={finished} onRetry={() => void again()} />
      )}
      {unfinished !== null && (
        <>
          <p role="alert" data-testid="subbatch.unfinished" data-code={unfinished}>
            {t('subscription-login.use.unfinished', { reason: reason(unfinished) })}
          </p>
          <button type="button" className={BUTTON} onClick={finished} data-testid="subbatch.finish">
            {t('subscription-login.retry')}
          </button>
        </>
      )}
      {done && (
        <p role="status" data-testid="subbatch.done">
          {t('subscription-login.batch.done')}
        </p>
      )}
    </li>
  );
}

export function AddSeveral({ onAdded, onClose }: { readonly onAdded: () => void; readonly onClose: () => void }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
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
        readonly entries: readonly BatchEntry[];
      }
  >({ kind: 'form' });
  const [startedRows, setStartedRows] = useState<readonly BatchStarted[]>([]);
  const entries = rows.map((row) => entryOf(row, orgs, offered.includes(row.program) ? row.program : chosen));
  const valid = entries.every((entry) => entry !== null);
  const change = (key: number, next: Partial<Row>) =>
    setRows(rows.map((row) => (row.key === key ? { ...row, ...next } : row)));
  // the list is read again after finished rows at most once per `RELOAD_MS` (a batch of 200 would read it 200 times);
  // closing the dialog reads it at once when a read is due, and starts no further login of the batch
  const mounted = useRef(false);
  const reload = useRef<{ timer: ReturnType<typeof setTimeout>; run: () => void } | null>(null);
  const [done, setDone] = useState<ReadonlySet<string>>(new Set());
  const added = useCallback(
    (id: string) => {
      setDone((ids) => new Set(ids).add(id));
      if (reload.current !== null) return;
      const run = () => {
        reload.current = null;
        onAdded();
      };
      reload.current = { timer: setTimeout(run, RELOAD_MS), run };
    },
    [onAdded],
  );
  // a started login whose chosen use is saved only once it is done (`CloseLogin`)
  const pending =
    phase.kind === 'started' &&
    startedRows.some(({ subscriptionId: id }, index) => {
      const entry = phase.entries[index];
      return entry !== undefined && !done.has(id) && orgsAfterLogin(batchInput(id, entry)).length > 0;
    });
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
      setPhase({ kind: 'error', code: requestErrorCode(error) });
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
              <label htmlFor={`subbatch-${row.key}-email`}>{t('subscription-login.sign-in-email')}</label>
              <input
                id={`subbatch-${row.key}-email`}
                type="email"
                className={INPUT}
                maxLength={254}
                value={row.email}
                onChange={(event) => change(row.key, { email: event.target.value })}
                data-testid={`subbatch.entry.${index}.email`}
              />
              <MailboxFields
                id={`subbatch.entry.${index}.mailbox`}
                value={row.mailbox}
                onChange={(mailbox) => change(row.key, { mailbox })}
              />
              {mailboxOf(row.mailbox) !== undefined && (
                <AccountFields
                  id={`subbatch.entry.${index}.account`}
                  value={row.account}
                  onChange={(account) => change(row.key, { account })}
                />
              )}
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
            onClick={() =>
              setRows([...rows, emptyRow(Math.max(...rows.map((row) => row.key)) + 1, rows.at(-1)?.program ?? chosen)])
            }
            data-testid="subbatch.add-row"
          >
            {t('subscription-login.batch.add-row')}
          </button>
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
              const entry = phase.entries[index] as BatchEntry;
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
