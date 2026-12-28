// The subscriptions of the user's organizations that wait for an admin's login or check (ADR-1892, behind the hub's
// switch `org_subscriptions`), as the list of its page `/subscriptions/orgs` (`OrgSubscriptionsScreen.tsx`): for
// every organization the user is an active admin of (`adminOrgIds`), the rows the hub names in `owner_requests` of `GET /v1/orgs/{org}/subscriptions` -
// exactly the cases the tile "Needs a decision" counts (`useOrgSubscriptions`).
//
// - `OrgEntryRow`: one of them in the list - titled with its address, its own name and its provider beside it, its
//   organization, what it needs and since when, and its actions: "Log in now" (the login of KOR-69 on a device of the organization's key,
//   automatic with its own mailbox, so the provider's check for humans is shown here and the admin's click goes to the
//   device, `SubscriptionLogin` with `org`) and "Own mailbox" (set, replace, remove and check it, `SubscriptionMailbox`
//   with `org`).
// - `OrgNotices`, above the list: per organization what concerns its records as a whole. A key that waits for its
//   rotation says so with the command that rotates it; the logins go on meanwhile. While the hub has not checked the
//   signature of some records yet (`unchecked`), it says how many and offers to read again. A failed read says why.
//
// Nobody but an active admin sees anything of it. The admin's writes of the members' addresses (`syncOrgAddresses`) are
// counted per kind with the step in the notices (`AddressOutcomes`), and each record whose address was not stored says
// why on its own row (`AddressNote`): a waiting one on its row, any other one on a row without actions, titled by the
// address its opened record names.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { providerOfKind } from '../../core/credentials/subscriptions';
import { formatNumber } from '../../core/i18n';
import { requestErrorCode } from '../../core/requests/client';
import { type AddressOutcome, type OpenedAddress, reloadAfter } from '../../core/subscriptions/addresses';
import {
  loadOrgSubscriptions,
  type OrgSubscriptionRow,
  type OrgSubscriptions as Loaded,
  orgWaiting,
  syncOrgAddresses,
} from '../../core/subscriptions/orgs';
import { providerName } from '../../core/subscriptions/subscriptions';
import { CopyButton } from '../calm/CopyButton';
import { COPIED_MS } from '../calm/NameWithId';
import { TimeLabel } from '../calm/TimeLabel';
import { useI18n } from '../i18n';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { type AddressIssue, AddressNote, AddressOutcomes, issueLines, notesById } from './AddressOutcomes';
import { useAdminOrgs } from './orgNames';
import { OrgProgramLogin } from './OrgProgramLogin';
import { SubscriptionLogin } from './SubscriptionLogin';
import { useRefusal } from './refusal';
import { SubscriptionMailbox } from './SubscriptionMailbox';
import { useTexts } from './texts';
import { OrgName } from './UseEditor';
import { type MailboxWrite, useWrites } from './writes';
import '../../core/i18n/lazy/subscription-login';
import '../../core/i18n/lazy/subscriptions';

type OrgState =
  | {
      readonly kind: 'ready';
      readonly found: Loaded;
      readonly addresses: readonly AddressOutcome[];
      /** The records the address writes opened (`syncOrgAddresses`), by ID. */
      readonly opened: ReadonlyMap<string, OpenedAddress>;
    }
  | { readonly kind: 'error'; readonly code: string };

/** What runs on one row now: its login (a new one on every click) or its mailbox form. */
type Open = { readonly key: string; readonly what: 'login' | 'mailbox'; readonly round: number } | null;

/** The answers of the organizations, read when shown and again on `reload` (one read per organization). */
function useOrgAnswers(orgs: readonly string[]): {
  readonly states: ReadonlyMap<string, OrgState>;
  readonly reload: () => void;
} {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  const [states, setStates] = useState<ReadonlyMap<string, OrgState>>(new Map());
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useEffect(() => {
    let current = true;
    for (const org of orgs) {
      loadOrgSubscriptions(app.tasks, org).then(
        (found) => {
          if (!current) return;
          setStates((before) => new Map(before).set(org, { kind: 'ready', found, addresses: [], opened: new Map() }));
          // the members' addresses of the organization's records from the same answer (`syncOrgAddresses`, ADR-1892
          // section 6c): written in the background, only while this read is still the newest of the page; a write the
          // hub refused as stale (a login stored a newer version meanwhile) reads the organizations again, every other
          // record that was not stored is counted in its organization's section with the step and says why on its row
          const opened = new Map<string, OpenedAddress>();
          void syncOrgAddresses(app.tasks, found, () => current, opened).then((addresses) => {
            if (!current) return;
            setStates((before) => new Map(before).set(org, { kind: 'ready', found, addresses, opened }));
            if (reloadAfter(addresses)) reload();
          });
        },
        (error: unknown) =>
          current && setStates((before) => new Map(before).set(org, { kind: 'error', code: requestErrorCode(error) })),
      );
    }
    return () => {
      current = false;
    };
  }, [app, orgs, round, reload]);
  return { states, reload };
}

/** One subscription of an organization in the list, with what its row needs. */
export interface OrgEntry {
  readonly row: OrgSubscriptionRow;
  /** Its login or its mailbox form, while one of them is open. */
  readonly open: Open;
  readonly onOpen: (key: string, what: 'login' | 'mailbox') => void;
  readonly onChanged: () => void;
  /** Why the admin's write could not store its address for the members (`AddressNote`), empty when it could. */
  readonly issues: readonly AddressIssue[];
  /** The row waits for an admin (the hub's set): it has "Log in now" and, of the first provider, "Own mailbox". A row
   *  only there for its address has none - the page read nothing of it beyond the address. */
  readonly waits: boolean;
}

/** One subscription of an organization (module comment). */
export function OrgEntryRow({ entry, now }: { readonly entry: OrgEntry; readonly now: number }) {
  const { row, open: running, onOpen, onChanged, issues, waits } = entry;
  const { t } = useI18n();
  const { recordTitle } = useTexts();
  const reason = useReason();
  const refusal = useRefusal();
  const { writes, failures, changed } = useWrites(row.key, row.org, onChanged);
  // the mailbox writes that failed after their form was closed, until the next one is started
  const late = failures.filter(({ what }) => what === 'mailbox' || what === 'mailbox-remove');
  // a second click on the open action closes it (`onOpen` toggles), as "Close" of its dialog does
  const toggleLogin = () => onOpen(row.key, 'login');
  const toggleMailbox = () => onOpen(row.key, 'mailbox');
  const done = () => {
    toggleLogin();
    onChanged();
  };
  // titled with its e-mail address by the one naming rule of every subscription (`recordTitle` of `texts.ts`, the twin
  // of `orgsubs.py`), its own name as second line; one that did not open or names none says why with its ID
  const title = recordTitle(row.key, row.email, row.code);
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
        {row.need !== null && row.need.blocker !== null && (
          <span className="text-red-800" data-testid="orgsubs.row.need" data-blocker={row.need.blocker}>
            {t(`subscriptions.blocker.${row.need.blocker}`)}
          </span>
        )}
        {row.need !== null && <TimeLabel at={row.need.since} now={now} testId="orgsubs.row.since" />}
      </div>
      <span className="text-gray-700" data-testid="orgsubs.row.org" data-org={row.org}>
        {t('subscription-login.org.of')} <OrgName org={row.org} />
      </span>
      <AddressNote id={row.key} issues={issues} testId="orgsubs.row.address" />
      {row.code !== null ? (
        <p className="text-gray-700" data-testid="orgsubs.row.unopened" data-code={row.code}>
          {t('subscription-login.org.unopened', { reason: reason(row.code) })}
        </p>
      ) : (
        waits && (
          <div className="flex flex-wrap gap-2">
            <button type="button" className={BUTTON} onClick={toggleLogin} data-testid="orgsubs.row.login">
              {t('subscription-login.login-now')}
            </button>
            {row.provider === 'claude' && (
              <button type="button" className={BUTTON} onClick={toggleMailbox} data-testid="orgsubs.row.mailbox">
                {t('subscription-login.org.mailbox')}
              </button>
            )}
          </div>
        )
      )}
      {running?.what === 'login' && row.provider === 'openai' && (
        <OrgProgramLogin
          key={`${row.key}:${running.round}`}
          target={{ org: row.org, ...(row.byId && { subscriptionId: row.key }) }}
          onDone={done}
          onClose={toggleLogin}
        />
      )}
      {running?.what === 'login' && row.provider === 'claude' && (
        <SubscriptionLogin
          key={`${row.key}:${running.round}`}
          org={row.org}
          // with its own mailbox the login is automatic: the provider's check for humans is shown here at once
          input={{
            subscriptionId: row.key,
            mode: row.mailbox !== null ? 'automatic' : 'manual',
            ...(row.mailbox !== null && { ownMailbox: true }),
          }}
          onDone={done}
          onClose={toggleLogin}
          onLeft={onChanged}
        />
      )}
      {running?.what === 'mailbox' && (
        <SubscriptionMailbox
          id={row.key}
          email={row.mailbox}
          org={row.org}
          writes={writes}
          onChanged={changed}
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

/** The row of a record that waits for nothing but whose address the admin's write could not store (`entriesOf`):
 *  titled by the address its opened record names (`recordTitle`), or saying that it did not open here; `kind` is the one
 *  the hub names for the record, so its provider stands there also when it did not open. */
function addressRow(
  org: string,
  key: string,
  kind: string | undefined,
  opened: OpenedAddress | undefined,
): OrgSubscriptionRow {
  return {
    key,
    org,
    provider: providerOfKind(kind),
    byId: true,
    name: null,
    email: opened?.email ?? null,
    mailbox: null,
    token: false,
    need: null,
    reading: null,
    code: opened === undefined ? 'unverifiable' : null,
  };
}

/** The rows of one organization's answer: the hub's waiting ones, then each record whose address the admin's write could
 *  not store for the members and that waits for nothing - its own row says why (`AddressNote`), titled by the address
 *  its opened record names, or saying that it did not open. */
function entriesOf(
  org: string,
  state: Extract<OrgState, { readonly kind: 'ready' }>,
  rest: Pick<OrgEntry, 'onOpen' | 'onChanged'> & { readonly open: Open },
): OrgEntry[] {
  const waiting = orgWaiting(state.found);
  const notes = notesById(state.addresses);
  const named = new Set(waiting.map((row) => row.key));
  const kinds = new Map(state.found.addresses.entries.map((entry) => [entry.id, entry.kind]));
  const others = [...notes.keys()]
    .filter((id) => !named.has(id))
    .map((id) => addressRow(org, id, kinds.get(id), state.opened.get(id)));
  return [...waiting, ...others].map((row) => ({
    ...rest,
    row,
    open: rest.open?.key === row.key ? rest.open : null,
    issues: notes.get(row.key) ?? [],
    waits: named.has(row.key),
  }));
}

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
  return useMemo(() => {
    const orgs = ids.map((org) => ({ org, state: states.get(org) ?? null }));
    return {
      orgs,
      entries: orgs.flatMap(({ org, state }) =>
        state?.kind === 'ready' ? entriesOf(org, state, { open, onOpen, onChanged: reload }) : [],
      ),
      pending: orgs.some(({ state }) => state === null),
      reload,
    };
  }, [ids, states, open, onOpen, reload]);
}

/** Whether there is something to say about the records of an organization as a whole. */
const noticed = (state: OrgState | null): boolean =>
  state !== null &&
  (state.kind === 'error' ||
    state.found.rotationDue ||
    state.found.unchecked > 0 ||
    issueLines(state.addresses).length > 0);

/** What concerns the records of one organization as a whole. */
function OrgNotice({
  org,
  state,
  onRead,
}: {
  readonly org: string;
  readonly state: OrgState;
  readonly onRead: () => void;
}) {
  const { t, locale } = useI18n();
  const reason = useReason();
  if (state.kind === 'error')
    return (
      <p className="text-sm text-red-800" data-testid="orgsubs.failed" data-org={org} data-code={state.code}>
        {t('subscription-login.org.load-failed', { reason: reason(state.code) })}
      </p>
    );
  const { unchecked, rotationDue } = state.found;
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
      <AddressOutcomes outcomes={state.addresses} testId="orgsubs.addresses" />
    </section>
  );
}

/** Whether some organization has a notice (`OrgNotices`). */
export const hasNotices = (list: OrgList): boolean => list.orgs.some(({ state }) => noticed(state));

/** The notices of the organizations above the list (module comment). */
export function OrgNotices({ list }: { readonly list: OrgList }) {
  return list.orgs.map(({ org, state }) =>
    state === null || !noticed(state) ? null : <OrgNotice key={org} org={org} state={state} onRead={list.reload} />,
  );
}
