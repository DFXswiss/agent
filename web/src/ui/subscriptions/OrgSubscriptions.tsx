// The subscriptions of the user's organizations that wait for an admin's login or check, on "My subscriptions"
// (ADR-1892, behind the hub's switch `org_subscriptions`): for every organization the user is an active admin of
// (`adminOrgIds`), the rows the hub names in `owner_requests` of `GET /v1/orgs/{org}/subscriptions` - exactly the
// cases the tile "Needs a decision" counts -, each titled with its address, its own name beside it, what it needs and
// since when, and its
// actions: "Log in now" (the login of KOR-69 on a device of the organization's key, automatic with its own mailbox, so
// the provider's check for humans is shown here and the admin's click goes to the device, `SubscriptionLogin` with
// `org`) and "Own mailbox" (set, replace, remove and check it, `SubscriptionMailbox` with `org`). A key that waits for
// its rotation says so with the command that rotates it; the logins go on meanwhile. While the hub has not checked the
// signature of some records yet (`unchecked`), the section says how many and offers to read again. Nobody but an active
// admin sees anything of it. The admin's writes of the members' addresses (`syncOrgAddresses`) are counted per kind with the step
// above the rows (`AddressOutcomes`), and each record whose address was not stored says why on its own row
// (`AddressNote`): a waiting one on its row, any other one on a row of its own after the waiting ones, titled by the
// address its opened record names, without actions. On the landing page at most `limit` rows, then "Show all" to the
// full list, where every row stands in a windowed list with the page's search and order and its count line (calm
// pages C4).
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import { requestErrorCode } from '../../core/requests/client';
import { type AddressOutcome, type OpenedAddress, reloadAfter } from '../../core/subscriptions/addresses';
import {
  adminOrgIds,
  loadOrgSubscriptions,
  type OrgSubscriptionRow,
  type OrgSubscriptions as Loaded,
  orgWaiting,
  syncOrgAddresses,
} from '../../core/subscriptions/orgs';
import { CopyButton } from '../calm/CopyButton';
import { COPIED_MS } from '../calm/NameWithId';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { TimeLabel } from '../calm/TimeLabel';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { type RowProps, WindowedList } from '../lists/WindowedList';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { type AddressIssue, AddressNote, AddressOutcomes, notesById } from './AddressOutcomes';
import { OrgProgramLogin } from './OrgProgramLogin';
import { SubscriptionLogin } from './SubscriptionLogin';
import { SubscriptionMailbox } from './SubscriptionMailbox';
import { useTexts } from './texts';
import { OrgName } from './UseEditor';
import '../../core/i18n/lazy/subscription-login';
import '../../core/i18n/lazy/subscriptions';

type OrgState =
  | { readonly kind: 'loading' }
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

const LINK = 'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline';
/** The list of the full list of an organization's waiting subscriptions (`core/lists/ids.ts`). */
const LIST_ID = 'subscriptions.org-waiting';
/** The rows a move of the window adds, and the most it renders (as the page's own waiting list). */
const FULL_PAGE = 25;
const FULL_MAX_ROWS = 200;

/** The organizations' subscriptions, read when shown and again on `reload` (one read per organization). */
function useOrgSubscriptions(orgs: readonly string[]): {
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
          void syncOrgAddresses(app.tasks, found, () => current, opened).then(
            (addresses) => {
              if (!current) return;
              setStates((before) => new Map(before).set(org, { kind: 'ready', found, addresses, opened }));
              if (reloadAfter(addresses)) reload();
            },
            () => undefined,
          );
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

/** One row with what it needs to show its actions (the item of the full list, `WindowedList`). */
interface Entry {
  readonly row: OrgSubscriptionRow;
  readonly now: number;
  readonly open: Open;
  readonly onOpen: (key: string, what: 'login' | 'mailbox') => void;
  readonly onChanged: () => void;
  /** Why the admin's write could not store its address for the members (`AddressNote`), empty when it could. */
  readonly issues: readonly AddressIssue[];
  /** The row waits for an admin (the hub's set): it has "Log in now" and, of the first program, "Own mailbox". A row only
   *  there for its address has none - the page read nothing of it beyond the address. */
  readonly waits: boolean;
}

const entryKey = (entry: Entry): string => entry.row.key;

/** A row of the full list (`WindowedList`). */
function EntryRow({ item }: RowProps<Entry>) {
  return <Row {...item} />;
}

function Row({ row, now, open, onOpen, onChanged, issues, waits }: Entry) {
  const { t } = useI18n();
  const { recordTitle, failureLine } = useTexts();
  const reason = useReason();
  const running = open !== null && open.key === row.key ? open : null;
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
    <div className="flex flex-col gap-2 px-4 py-2 text-sm" data-testid="orgsubs.row" data-key={row.key}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 [overflow-wrap:anywhere]">
        <span className="font-medium" data-testid="orgsubs.row.name">
          {title}
        </span>
        {row.name !== null && row.name !== row.email && (
          <span className="text-gray-600" data-testid="orgsubs.row.detail">
            {row.name}
          </span>
        )}
        {row.need !== null && row.need.blocker !== null && (
          <span className="text-red-800" data-testid="orgsubs.row.need" data-blocker={row.need.blocker}>
            {t(`subscriptions.blocker.${row.need.blocker}`)}
          </span>
        )}
        {row.need !== null && <TimeLabel at={row.need.since} now={now} testId="orgsubs.row.since" />}
      </div>
      {row.code === null && row.failure !== null && (
        <p className="text-gray-700" data-testid="orgsubs.row.failure">
          {failureLine(row.failure, now)}
        </p>
      )}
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
            {row.program === 'claude' && (
              <button type="button" className={BUTTON} onClick={toggleMailbox} data-testid="orgsubs.row.mailbox">
                {t('subscription-login.org.mailbox')}
              </button>
            )}
          </div>
        )
      )}
      {running?.what === 'login' && row.program === 'openai' && (
        <OrgProgramLogin
          key={`${row.key}:${running.round}`}
          target={{ org: row.org, ...(row.byId && { subscriptionId: row.key }) }}
          onDone={done}
          onClose={toggleLogin}
        />
      )}
      {running?.what === 'login' && row.program === 'claude' && (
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
        />
      )}
      {running?.what === 'mailbox' && (
        <SubscriptionMailbox
          id={row.key}
          email={row.mailbox}
          org={row.org}
          onChanged={onChanged}
          onClose={toggleMailbox}
        />
      )}
    </div>
  );
}

/** The search and the order of the full list of the waiting ones (`/subscriptions/all?waiting=1`). */
export interface OrgView {
  readonly query: string;
  /** `name`: by the address the rows are titled with; anything else: the longest waiting first (the order the hub's set is shown in). */
  readonly order: string;
}

/** The rows of the full list the search and the order of the page leave, in that order. */
function viewed(waiting: readonly OrgSubscriptionRow[], view: OrgView, locale: string): OrgSubscriptionRow[] {
  const needle = view.query.trim().toLocaleLowerCase(locale);
  const shown = waiting.filter(
    (row) =>
      needle === '' ||
      [row.name, row.email].some((text) => text !== null && text.toLocaleLowerCase(locale).includes(needle)),
  );
  // by what the row is titled with: its address, else its own name
  const named = (row: OrgSubscriptionRow) => row.email ?? row.name ?? '';
  if (view.order === 'name') shown.sort((a, b) => named(a).localeCompare(named(b), locale));
  return shown;
}

/** The full list of one organization's waiting subscriptions (calm pages C4): its count line ("x of y entries" while
 *  the page's search narrows it) and the rows the search and the order leave, windowed. */
function FullList({
  org,
  waiting,
  view,
  entry,
}: {
  readonly org: string;
  readonly waiting: readonly OrgSubscriptionRow[];
  readonly view: OrgView;
  readonly entry: (row: OrgSubscriptionRow) => Entry;
}) {
  const { t, locale } = useI18n();
  const items = viewed(waiting, view, locale).map(entry);
  const count = (value: number) => formatNumber(value, locale);
  return (
    <>
      <p className="px-4 text-sm text-gray-600" role="status" data-testid="orgsubs.count">
        {view.query.trim() !== ''
          ? t('calm.list.count.filtered', { shown: count(items.length), total: count(waiting.length) })
          : waiting.length === 1
            ? t('calm.list.count.one')
            : t('calm.list.count', { count: count(waiting.length) })}
      </p>
      <WindowedList
        listId={LIST_ID}
        items={items}
        getKey={entryKey}
        Row={EntryRow}
        newest="start"
        page={FULL_PAGE}
        maxRows={FULL_MAX_ROWS}
        byHand
        testId={`orgsubs.list.${org}`}
        className="flex flex-col divide-y divide-gray-100"
        empty={
          <p className="px-4 pb-2 text-sm text-gray-600" data-testid="orgsubs.none">
            {t('calm.list.none')}
          </p>
        }
      />
    </>
  );
}

/** The row of a record that waits for nothing but whose address the admin's write could not store (`OrgSection`):
 *  titled by the address its opened record names (`recordTitle`), or saying that it did not open here. */
function addressRow(org: string, key: string, opened: OpenedAddress | undefined): OrgSubscriptionRow {
  return {
    key,
    org,
    // a row without actions: nothing of it depends on its program
    program: 'claude',
    byId: true,
    name: null,
    email: opened?.email ?? null,
    mailbox: null,
    token: false,
    need: null,
    reading: null,
    failure: null,
    code: opened === undefined ? 'unverifiable' : null,
  };
}

function OrgSection({
  state,
  org,
  now,
  limit,
  view,
  open,
  onOpen,
  onChanged,
}: {
  readonly state: OrgState | undefined;
  readonly org: string;
  readonly now: number;
  readonly limit: number;
  readonly view: OrgView | null;
  readonly open: Open;
  readonly onOpen: (key: string, what: 'login' | 'mailbox') => void;
  readonly onChanged: () => void;
}) {
  const { t, locale } = useI18n();
  const reason = useReason();
  if (state === undefined || state.kind === 'loading') return null;
  if (state.kind === 'error')
    return (
      <p className="text-sm text-red-800" data-testid="orgsubs.failed" data-org={org} data-code={state.code}>
        {t('subscription-login.org.load-failed', { reason: reason(state.code) })}
      </p>
    );
  // the hub's waiting ones, then each record whose address the admin's write could not store for the members and that
  // waits for nothing: its own row says why (`AddressNote`), titled by the address its opened record names, or saying
  // that it did not open
  const asking = orgWaiting(state.found);
  const notes = notesById(state.addresses);
  const named = new Set(asking.map((row) => row.key));
  const waiting = [
    ...asking,
    ...[...notes.keys()].filter((id) => !named.has(id)).map((id) => addressRow(org, id, state.opened.get(id))),
  ];
  const { unchecked } = state.found;
  if (waiting.length === 0 && !state.found.rotationDue && unchecked === 0) return null;
  const shown = waiting.slice(0, limit);
  const entry = (row: OrgSubscriptionRow): Entry => ({
    row,
    now,
    open,
    onOpen,
    onChanged,
    issues: notes.get(row.key) ?? [],
    waits: named.has(row.key),
  });
  return (
    <section
      className="flex flex-col gap-2 rounded-lg border border-red-200 bg-white"
      data-testid="orgsubs.org"
      data-org={org}
      data-total={waiting.length}
    >
      <h2 className="px-4 pt-3 font-semibold">
        {t('subscription-login.org.title')} – <OrgName org={org} />
      </h2>
      {state.found.rotationDue && (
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
          <button type="button" className={BUTTON} onClick={onChanged} data-testid="orgsubs.unchecked.read">
            {t('subscription-login.org.read-again')}
          </button>
        </div>
      )}
      <AddressOutcomes outcomes={state.addresses} testId="orgsubs.addresses" />
      {view !== null && waiting.length > 0 && <FullList org={org} waiting={waiting} view={view} entry={entry} />}
      {view === null && shown.length > 0 && (
        <ul className="flex flex-col divide-y divide-gray-100" data-testid="orgsubs.list">
          {shown.map((row) => (
            <li key={row.key}>
              <Row {...entry(row)} />
            </li>
          ))}
        </ul>
      )}
      {view === null && shown.length < waiting.length && (
        <Link className={`${LINK} px-4 pb-2`} to="/subscriptions/all?waiting=1" data-testid="orgsubs.show-all">
          {t('calm.overview.show-all', { count: formatNumber(waiting.length, locale) })}
        </Link>
      )}
    </section>
  );
}

/** The waiting subscriptions of every organization the user is an active admin of (module comment): on the landing page
 *  `limit` rows per organization at most with "Show all"; with `view` the full list of the waiting ones with the
 *  page's search and order (`FullList`). */
export function OrgSubscriptions({
  now,
  limit = OVERVIEW_LIMIT,
  view = null,
}: {
  readonly now: number;
  readonly limit?: number;
  readonly view?: OrgView | null;
}) {
  const { app } = useAppEnv();
  // the joined IDs: a new list of the same organizations is no new value (no read again)
  const joined = useStore((state) => adminOrgIds(state).join(','), app.store);
  const orgs = useMemo(() => (joined === '' ? [] : joined.split(',')), [joined]);
  const { states, reload } = useOrgSubscriptions(orgs);
  const [open, setOpen] = useState<Open>(null);
  const onOpen = useCallback(
    (key: string, what: 'login' | 'mailbox') =>
      setOpen((current) =>
        current !== null && current.key === key && current.what === what
          ? null
          : { key, what, round: (current?.round ?? 0) + 1 },
      ),
    [],
  );
  if (orgs.length === 0) return null;
  return (
    <div className="flex flex-col gap-4" data-testid="orgsubs">
      {orgs.map((org) => (
        <OrgSection
          key={org}
          state={states.get(org)}
          org={org}
          now={now}
          limit={limit}
          view={view}
          open={open}
          onOpen={onOpen}
          onChanged={reload}
        />
      ))}
    </div>
  );
}
