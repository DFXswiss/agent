// The subscriptions of the user's organizations that wait for an admin's login or check (ADR-1892, behind the hub's
// switch `org_subscriptions`), as the list of its page `/subscriptions/orgs` (`OrgSubscriptionsScreen.tsx`): for
// every organization the user is an active admin of (`adminOrgIds`), the rows the hub names in `owner_requests` of
// `GET /v1/orgs/{org}/subscriptions` - exactly the cases the tile "Needs a decision" counts (`useOrgSubscriptions`).
//
// - `OrgEntryRow`: one of them in the list - titled with its address, its own name and its provider beside it, its
//   organization, what it needs with the cause (`needText`) and since when, and its actions: "Log in now" (the login of
//   KOR-69 on a device of the organization's key, automatic with its own mailbox, so the provider's check for humans is
//   shown here and the admin's click goes to the device, `SubscriptionLogin` with `org`) and "Own mailbox" (set,
//   replace, remove and check it, `SubscriptionMailbox` with `org`).
// - `OrgNotices`, above the list: per organization what concerns its records as a whole. A key that waits for its
//   rotation says so with the command that rotates it; the logins go on meanwhile. While the hub has not checked the
//   signature of some records yet (`unchecked`), it says how many and offers to read again. A failed read says why and
//   offers the same, beside the rows read before.
//
// Nobody but an active admin sees anything of it.
import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { logsInByMailbox } from '../../core/credentials/subscriptions';
import { formatNumber } from '../../core/i18n';
import { HubError } from '../../core/net/signedFetch';
import { requestErrorCode } from '../../core/requests/client';
import {
  loadOrgSubscriptions,
  type OrgSubscriptionRow,
  type OrgSubscriptions as Loaded,
  orgWaiting,
} from '../../core/subscriptions/orgs';
import { providerName } from '../../core/subscriptions/subscriptions';
import { CopyButton } from '../calm/CopyButton';
import { COPIED_MS } from '../calm/NameWithId';
import { TimeLabel } from '../calm/TimeLabel';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { useAdminOrgs } from './orgNames';
import { SubscriptionLogin } from './SubscriptionLogin';
import { useRefusal } from './refusal';
import { SubscriptionMailbox } from './SubscriptionMailbox';
import { useTexts } from './texts';
import { OrgName } from './UseEditor';
import { type MailboxWrite, unanswered, useListReload, useWrites } from './writes';
import '../../core/i18n/lazy/subscription-login';
import '../../core/i18n/lazy/subscriptions';

/** The answer of an organization, or why its last read failed, then with the answer before when that still stands. */
type OrgState =
  | { readonly kind: 'ready'; readonly found: Loaded }
  | { readonly kind: 'error'; readonly code: string; readonly found: Loaded | null };

/** Whether a read that failed with `error` says nothing of what the hub holds or of the reader's right: no answer to
 *  trust, a failure of the hub or too many requests. */
const passing = (error: unknown): boolean =>
  unanswered(requestErrorCode(error)) || (error instanceof HubError && (error.status === 429 || error.status >= 500));

/** What runs on one row now: its login (a new one on every click) or its mailbox form. */
type Open = { readonly key: string; readonly what: 'login' | 'mailbox'; readonly round: number } | null;

/** The answers of the organizations, read when shown and again on `reload` and after a write (one read per
 *  organization). A read that fails in passing (`passing`) leaves the answer before, so an open form stays; nothing
 *  stays of an organization that is not one of `orgs` any more, nor once the identity changed. */
function useOrgAnswers(orgs: readonly string[]): {
  readonly states: ReadonlyMap<string, OrgState>;
  readonly reload: () => void;
} {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  const identity = useStore((state) => state.me.identity, app.store);
  const [last, setLast] = useState<{
    readonly identity: typeof identity;
    readonly orgs: readonly string[];
    readonly states: ReadonlyMap<string, OrgState>;
  }>({ identity, orgs, states: new Map() });
  if (last.identity !== identity || last.orgs !== orgs) {
    const left = last.identity === identity ? [...last.states].filter(([org]) => orgs.includes(org)) : [];
    setLast({ identity, orgs, states: new Map(left) });
  }
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useListReload(orgs, reload);
  useEffect(() => {
    let current = true;
    const set = (org: string, next: (before: OrgState | undefined) => OrgState) => {
      if (!current) return;
      setLast((before) =>
        // an answer for a former identity or list never enters the state of the next one
        before.identity !== identity || before.orgs !== orgs
          ? before
          : { ...before, states: new Map(before.states).set(org, next(before.states.get(org))) },
      );
    };
    for (const org of orgs) {
      loadOrgSubscriptions(app.tasks, org).then(
        (found) => set(org, () => ({ kind: 'ready', found })),
        (error: unknown) =>
          set(org, (before) => ({
            kind: 'error',
            code: requestErrorCode(error),
            found: passing(error) ? (before?.found ?? null) : null,
          })),
      );
    }
    return () => {
      current = false;
    };
  }, [app, identity, orgs, round]);
  return { states: last.states, reload };
}

/** One subscription of an organization in the list, with what its row needs. */
export interface OrgEntry {
  readonly row: OrgSubscriptionRow;
  /** Its login or its mailbox form, while one of them is open. */
  readonly open: Open;
  readonly onOpen: (key: string, what: 'login' | 'mailbox') => void;
  readonly onChanged: () => void;
}

/** One subscription of an organization (module comment). */
export function OrgEntryRow({ entry, now }: { readonly entry: OrgEntry; readonly now: number }) {
  const { row, open: running, onOpen, onChanged } = entry;
  const { t } = useI18n();
  const { titleById, failureLine, needText } = useTexts();
  const reason = useReason();
  const refusal = useRefusal();
  const { writes, failures } = useWrites(row.key, row.org);
  // the mailbox writes that failed after their form was closed, until the next one is started
  const late = failures.filter(({ what }) => what === 'mailbox' || what === 'mailbox-remove');
  // a second click on the open action closes it (`onOpen` toggles), as "Close" of its dialog does
  const toggleLogin = () => onOpen(row.key, 'login');
  const toggleMailbox = () => onOpen(row.key, 'mailbox');
  const done = () => {
    toggleLogin();
    onChanged();
  };
  // titled with its e-mail address by the one naming rule of every subscription (`titleById` of `texts.ts`), its own
  // name as second line
  const title = titleById(row.key, row.email);
  const blocker = row.need?.blocker ?? null;
  const byMailbox = logsInByMailbox(row);
  return (
    <div className="flex flex-col gap-2 py-2 text-sm" data-testid="orgsubs.row" data-key={row.key}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 [overflow-wrap:anywhere]">
        <span className="font-medium" data-testid="orgsubs.row.name">
          {title}
        </span>
        {row.name !== null && row.name !== row.email && (
          <span className="text-gray-600" data-testid="orgsubs.row.detail">
            {row.name}
          </span>
        )}
        <span className="text-gray-600" data-testid="orgsubs.row.provider">
          {row.provider === null ? t('subscription-login.org.provider.unknown') : providerName(row.provider)}
        </span>
        {blocker !== null && (
          <span className="text-red-800" data-testid="orgsubs.row.need" data-blocker={blocker}>
            {needText(row.need!)}
          </span>
        )}
        {row.need !== null && <TimeLabel at={row.need.since} now={now} testId="orgsubs.row.since" />}
      </div>
      <span className="text-gray-700" data-testid="orgsubs.row.org" data-org={row.org}>
        {t('subscription-login.org.of')} <OrgName org={row.org} />
      </span>
      {/* also beside a reading, when the newest measurement after it failed */}
      {row.code === null && row.failure !== null && (
        <p className="text-gray-700" data-testid="orgsubs.row.failure">
          {failureLine(row.failure, now)}
        </p>
      )}
      {row.code !== null ? (
        <p className="text-gray-700" data-testid="orgsubs.row.unopened" data-code={row.code}>
          {t('subscription-login.org.unopened', { reason: reason(row.code) })}
        </p>
      ) : (
        <div className="flex flex-wrap gap-2">
          <button type="button" className={BUTTON} onClick={toggleLogin} data-testid="orgsubs.row.login">
            {t('subscription-login.login-now')}
          </button>
          <button type="button" className={BUTTON} onClick={toggleMailbox} data-testid="orgsubs.row.mailbox">
            {t('subscription-login.org.mailbox')}
          </button>
        </div>
      )}
      {running?.what === 'login' && row.provider !== null && (
        <SubscriptionLogin
          key={`${row.key}:${running.round}`}
          org={row.org}
          // with an own mailbox a device can sign in with the login is automatic: the provider's check for humans is shown here at once
          input={{
            program: row.provider,
            subscriptionId: row.key,
            stored: true,
            // on an older device, and where the record does not open, the plain login keeps no name, note or mailbox: one
            // that an own save may have stored since the list was read
            ...(!row.byId && writes.settled() && { plain: true }),
            mode: byMailbox ? 'automatic' : 'manual',
            ...(byMailbox && { ownMailbox: true }),
          }}
          onDone={done}
          onClose={toggleLogin}
          onLeft={onChanged}
        />
      )}
      {running?.what === 'mailbox' && row.provider !== null && (
        <SubscriptionMailbox
          id={row.key}
          email={row.mailbox}
          checked={byMailbox}
          org={row.org}
          program={row.provider}
          writes={writes}
          onClose={toggleMailbox}
        />
      )}
      {late.map(({ what, code }, index) => (
        <p key={index} role="alert" data-testid="orgsubs.row.mailbox.failed" data-code={code}>
          {t(`subscription-login.${what as MailboxWrite}-failed`, { reason: refusal(code) })}
        </p>
      ))}
    </div>
  );
}

/** The rows of one organization's answer: the hub's waiting ones. */
const entriesOf = (found: Loaded, rest: Pick<OrgEntry, 'onOpen' | 'onChanged'> & { readonly open: Open }): OrgEntry[] =>
  orgWaiting(found).map((row) => ({ ...rest, row, open: rest.open?.key === row.key ? rest.open : null }));

/** What the page has of the organizations the user is an active admin of. */
export interface OrgList {
  /** Every organization with its answer, null while it is read. */
  readonly orgs: readonly { readonly org: string; readonly state: OrgState | null }[];
  /** Their subscriptions (`entriesOf`), the same objects while nothing of them changes. */
  readonly entries: readonly OrgEntry[];
  /** Some organization is not read yet: nothing says that no subscription waits. */
  readonly pending: boolean;
  readonly reload: () => void;
}

/** The subscriptions of the organizations (module comment); nothing for a person who is no active
 *  admin of one. */
export function useOrgSubscriptions(): OrgList {
  // a stable list: a new one of the same organizations is no new value (no read again)
  const ids = useAdminOrgs();
  const { states, reload } = useOrgAnswers(ids);
  const [open, setOpen] = useState<Open>(null);
  // a second click on the open action closes it
  const onOpen = useCallback(
    (key: string, what: 'login' | 'mailbox') =>
      setOpen((current) =>
        current !== null && current.key === key && current.what === what
          ? null
          : { key, what, round: (current?.round ?? 0) + 1 },
      ),
    [],
  );
  const list = useMemo(() => {
    const orgs = ids.map((org) => ({ org, state: states.get(org) ?? null }));
    return {
      orgs,
      entries: orgs.flatMap(({ state }) =>
        state === null || state.found === null ? [] : entriesOf(state.found, { open, onOpen, onChanged: reload }),
      ),
      pending: orgs.some(({ state }) => state === null),
      reload,
    };
  }, [ids, states, open, onOpen, reload]);
  // a row that comes back later opens nothing by itself
  if (open !== null && !list.entries.some(({ row }) => row.key === open.key)) setOpen(null);
  return list;
}

/** Whether the answer of an organization says something about its records as a whole. */
const concerned = (found: Loaded): boolean => found.rotationDue || found.unchecked > 0;

/** Whether there is something to say about the records of an organization as a whole. */
const noticed = (state: OrgState | null): boolean =>
  state !== null && (state.kind === 'error' || concerned(state.found));

/** Why the last read of one organization failed; what was read before stays below it. */
function ReadFailure({
  org,
  code,
  onRead,
}: {
  readonly org: string;
  readonly code: string;
  readonly onRead: () => void;
}) {
  const { t } = useI18n();
  const reason = useReason();
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <p className="text-red-800" data-testid="orgsubs.failed" data-org={org} data-code={code}>
        {t('subscription-login.org.load-failed', { reason: reason(code) })}
      </p>
      <button type="button" className={BUTTON} onClick={onRead} data-testid="orgsubs.failed.read">
        {t('subscription-login.org.read-again')}
      </button>
    </div>
  );
}

/** What concerns the records of one organization as a whole. */
function OrgNotice({
  org,
  found: { unchecked, rotationDue },
  onRead,
}: {
  readonly org: string;
  readonly found: Loaded;
  readonly onRead: () => void;
}) {
  const { t, locale } = useI18n();
  return (
    <section
      className="flex flex-col gap-2 rounded-lg border border-red-200 bg-white pb-2"
      data-testid="orgsubs.org"
      data-org={org}
    >
      <h2 className="px-4 pt-3 font-semibold">
        {t('subscription-login.org.title')} – <OrgName org={org} />
      </h2>
      {rotationDue && (
        // in words what an admin does; the command (with the organization's ID) only behind its copy control (C9)
        <div className="flex flex-wrap items-center gap-2 px-4 text-sm text-gray-700" data-testid="orgsubs.rotation">
          <span>{t('subscription-login.org.rotation-due')}</span>
          <CopyButton
            text={`agent-platform subscriptions org-rotate --org ${org}`}
            label={t('subscription-login.org.rotation-copy')}
            status={{ copied: t('calm.copy-id.copied'), failed: t('calm.copy-id.failed') }}
            resetMs={COPIED_MS}
            testId="orgsubs.rotation.copy"
          />
        </div>
      )}
      {unchecked > 0 && (
        <div className="flex flex-wrap items-center gap-2 px-4 text-sm text-gray-700" data-testid="orgsubs.unchecked">
          <span>{t('subscription-login.org.checks-open', { count: formatNumber(unchecked, locale) })}</span>
          <button type="button" className={BUTTON} onClick={onRead} data-testid="orgsubs.unchecked.read">
            {t('subscription-login.org.read-again')}
          </button>
        </div>
      )}
    </section>
  );
}

/** Whether some organization has a notice (`OrgNotices`). */
export const hasNotices = (list: OrgList): boolean => list.orgs.some(({ state }) => noticed(state));

/** The notices of the organizations above the list (module comment). */
export function OrgNotices({ list }: { readonly list: OrgList }) {
  return list.orgs.map(({ org, state }) =>
    state === null ? null : (
      <Fragment key={org}>
        {state.kind === 'error' && <ReadFailure org={org} code={state.code} onRead={list.reload} />}
        {state.found !== null && concerned(state.found) && (
          <OrgNotice org={org} found={state.found} onRead={list.reload} />
        )}
      </Fragment>
    ),
  );
}
