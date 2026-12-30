// The list of the subscriptions (`/subscriptions/all`, rule E-30, KOR-68): the one place in the app where every single
// subscription stands (rule E-61, ADR-796 section 13), in the shell of every full list (`FullListPage`, ADR-796, with a body
// of its own: its count and its orders are those of the hub's figures). A list page (C3): beside its one list stand
// only what filters and orders it, its own actions and what its reads have to say. The totals per category and provider
// stand on the overview `/subscriptions` alone, the subscriptions of the organizations that wait for the reader as their
// admin on `/subscriptions/orgs` (`OrgSubscriptionsScreen.tsx`), which an admin finds linked here.
//
// - ONE windowed list with one row per subscription (`SubscriptionRows.tsx`), loading while the reader scrolls. A row
//   shows the name, whether it can be used and when, what it needs with its login, and what is left; a click opens its
//   windows, its reading and its facts. Its menu holds the login or check it asks for and "Copy ID".
// - The search over the names (in the state of the page only, never in the address: the names are e-mail addresses),
//   "Sort by" (`?sort=`, `LIST_ORDERS`) and the filters: the waiting ones (`?waiting=1`), the category (`?category=`)
//   and the provider (`?provider=`), the last two while there is more than one or one is chosen. The chosen ones stand
//   with their chips and "Reset" also while the page lists nothing.
// - `?waiting=1`: the same list with exactly the ones that ask for a login or a check (the hub's `owner_requests`), the
//   least free first without a choice. Its number is the hub's stored one of that set, or none. The overview's "Action needed" and the home page's "Needs a decision" lead here.
// - `?login=<id>` (a notification, "Needs a decision") opens that login at once and is removed from the address; the own
//   subscription's, of either provider, opens on "Model access". One that is in no list, because nobody knows its
//   address, is logged in by its ID the same way (`UnlistedLogin.tsx`).
//
// Every figure is the hub's (`useSubscriptionsRead`); the rows add what only the owner can read - name, note, use. The
// figures come first, the records are opened behind them (within 100 ms). An older hub may take up to a minute for them:
// there the records are opened at once and stand without figures until those are there (`UnfiguredList.tsx`), also one
// that is new since the figures shown: it stands in the one list, in every order as a row without a figure.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { searchMatches } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { isProgram } from '../../../core/credentials/subscriptions';
import { adminOrgIds } from '../../../core/subscriptions/orgs';
import {
  inOrder,
  LIST_ORDERS,
  type Listing,
  type ListOrder,
  unfigured,
  WAITING_ORDERS,
} from '../../../core/subscriptions/overview-view';
import { CATEGORIES } from '../../../core/subscriptions/summary';
import {
  LOGIN_PARAM,
  onAccessPage,
  opening,
  ownerAsks,
  providerName,
  startLoginPath,
  type SubscriptionRow,
} from '../../../core/subscriptions/subscriptions';
import '../../../core/i18n/lazy/subscription-login';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type ListView, type SortChoice } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { ListChange } from '../../calm/ListChange';
import { useQueryParam } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { type RowProps, WindowedList } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { useSubscriptionsRead } from '../../subscriptions/NetFree';
import type { OnLogin } from '../../subscriptions/ProviderList';
import {
  noMatch,
  sameUnfigured,
  unfiguredAttributes,
  type UnfiguredItem,
  UnfiguredList,
  UnfiguredRow,
  useUnfiguredState,
} from '../../subscriptions/UnfiguredList';
import { SubscriptionLogin } from '../../subscriptions/SubscriptionLogin';
import {
  itemAttributes,
  itemKey,
  type ListItem,
  ListRow,
  sameItem,
  useStateText,
} from '../../subscriptions/SubscriptionRows';
import { useTexts } from '../../subscriptions/texts';
import { UnlistedLogin } from '../../subscriptions/UnlistedLogin';
import { AddLink, FABLE_KEY, FableSwitch, LINK, useFable, WAITING_KEY } from './parts';

const CATEGORY_KEY = 'category';
const PROVIDER_KEY = 'provider';
/** The rows a move of the window adds, and the most it renders (as `FullListPage` does). */
const PAGE_ROWS = 25;
const MAX_ROWS = 200;

/** A row of the list: with the hub's figures, or one that is new since them (`unfigured`). */
type Line = ListItem | UnfiguredItem;
const lineKey = (line: Line): string => ('entry' in line ? itemKey(line) : line.row.key);
const lineAttributes = (line: Line) => ('entry' in line ? itemAttributes(line) : unfiguredAttributes(line));
const sameLine = (a: Line, b: Line): boolean =>
  'entry' in a ? 'entry' in b && sameItem(a, b) : !('entry' in b) && sameUnfigured(a, b);
const SubscriptionLine = ({ item }: RowProps<Line>) =>
  'entry' in item ? <ListRow item={item} /> : <UnfiguredRow item={item} />;

const NO_ROWS: readonly SubscriptionRow[] = [];

/** The subscriptions with the hub's figures and the login that runs on the page. */
function useListPage() {
  const [fable, setFable] = useFable();
  // the list shows no chart: its figures are read without a course
  const read = useSubscriptionsRead(null, fable);
  const { locked, rows, late, now, page, current, load, reload } = read;
  const bare = useMemo(() => unfigured(rows, late, page?.entries ?? null), [rows, late, page]);
  // an older hub's list that names nobody's subscription says so before the figures
  const none = page === null && bare?.length === 0;
  const navigate = useNavigate();
  const [search, setSearch] = useSearchParams();
  // the subscription whose login runs on this page (one at a time), by its key
  const [loginKey, setLoginKey] = useState<string | null>(null);
  // every click starts a new login (a new `claude.login`, so a new check for humans when the provider's one ran out)
  const [round, setRound] = useState(0);
  const onLogin = useCallback<OnLogin>(
    (row) => {
      // the one of the own sessions logs in on "Model access" (`startLoginPath`: its login opens there at once)
      if (onAccessPage(row)) {
        void navigate(startLoginPath(row));
      } else {
        setLoginKey(row.key);
        setRound((value) => value + 1);
      }
    },
    [navigate],
  );
  // one click from "Needs your decision" or a notification: `?login=<id>` starts that login at once (state derived
  // during render, the link taken once); a new login also starts a new check for humans when the provider's one ran
  // out (2026-12-01)
  const wanted = search.get(LOGIN_PARAM);
  const [taken, setTaken] = useState<string | null>(null);
  if (wanted !== taken) {
    setTaken(wanted);
    if (wanted !== null) setLoginKey(wanted);
  }
  useEffect(() => {
    if (wanted === null) return;
    const next = new URLSearchParams(search);
    next.delete(LOGIN_PARAM);
    setSearch(next, { replace: true });
  }, [wanted, search, setSearch]);
  // a login starts once its record is opened (whether it holds its own mailbox decides how it runs)
  const login =
    rows?.find((row) => row.key === loginKey && row.source === 'record' && !onAccessPage(row) && !opening(row)) ?? null;
  // one that logs in on "Model access": a link to it (the hub's notification names its ID) goes there and, for the own
  // subscription of either provider, opens its login at once ("Log in again")
  const own = rows?.find((row) => row.key === loginKey && row.source === 'record' && onAccessPage(row)) ?? null;
  useEffect(() => {
    if (own !== null) void navigate(startLoginPath(own));
  }, [own, navigate]);
  // the list is read and does not hold it: a subscription without an address (module comment)
  const unlisted =
    loginKey !== null &&
    rows !== null &&
    !rows.some((row) => opening(row) || (row.key === loginKey && row.source === 'record'))
      ? loginKey
      : null;
  return {
    locked,
    rows,
    /** The rows without figures: all of them before the first ones, later the new ones (`unfigured`). */
    bare: bare ?? NO_ROWS,
    none,
    /** `none` is what the hub says now: a later read of the list that failed leaves open whether there is one. */
    noneNow: none && read.listCurrent,
    listed: read.listed || (bare !== null && bare.length > 0),
    now,
    fable,
    setFable,
    page,
    current,
    /** How many subscriptions wait for the reader as the hub counted them, null while its newest answer is not here or
     *  names none (an older hub). */
    waiting: current ? (read.read.summary?.requests ?? null) : null,
    load: none ? { ...load, rows } : load,
    onLogin,
    login,
    unlisted,
    round,
    closeLogin: () => setLoginKey(null),
    reload,
  };
}

type ListState = ReturnType<typeof useListPage>;

/** The login that runs on the page: of one subscription at a time, opened by its row or by `?login=<id>`. */
function LoginSection({ state }: { readonly state: ListState }) {
  const { fullName } = useTexts();
  const { login, unlisted } = state;
  const done = () => {
    state.closeLogin();
    state.reload();
  };
  if (unlisted !== null)
    return <UnlistedLogin key={`${unlisted}:${state.round}`} id={unlisted} onDone={done} onClose={state.closeLogin} />;
  // no login of a provider this version does not know or the hub does not name
  if (login === null || !isProgram(login.provider)) return null;
  // every click is a new login
  const key = `${login.key}:${state.round}`;
  return (
    <section
      className="flex flex-col gap-1"
      data-testid="subscriptions.login"
      data-key={login.key}
      data-mode={login.mailbox ? 'automatic' : 'manual'}
    >
      <h2 className="font-semibold [overflow-wrap:anywhere]">{fullName(login)}</h2>
      <SubscriptionLogin
        key={key}
        // a subscription with an own mailbox a device can sign in with (`SubscriptionRow.mailbox`) logs in automatically:
        // a check for humans is shown here at once
        input={{
          program: login.provider,
          subscriptionId: login.key,
          stored: true,
          mode: login.mailbox ? 'automatic' : 'manual',
          ...(login.mailbox && { ownMailbox: true }),
        }}
        onDone={done}
        onClose={state.closeLogin}
      />
    </section>
  );
}

/** What stands above the filters: "Fable only", "Add subscription" and for an admin the way to the subscriptions of the
 *  organizations, the state of the load and the login that runs. */
function Intro({ state }: { readonly state: ListState }) {
  const { t } = useTexts();
  const { app } = useAppEnv();
  // an outside link to the waiting ones (`/subscriptions?waiting=1`) lands here also for those of an organization
  const admin = useStore((found) => adminOrgIds(found).length > 0, app.store);
  const { page, rows, bare, fable, listed } = state;
  const shared = [...(page?.entries.values() ?? []), ...bare.map((row) => ({ row }))].some(
    ({ row }) => row.source === 'shared',
  );
  return (
    <>
      <div className="flex min-w-0 flex-wrap items-center gap-x-6" data-testid="subscriptions.all.tools">
        {listed && <FableSwitch fable={fable} onFable={state.setFable} />}
        {rows !== null && <AddLink />}
        {admin && (
          <Link className={LINK} to="/subscriptions/orgs" data-testid="subscriptions.orgs.link">
            {t('subscriptions.orgs.link')}
          </Link>
        )}
        {shared && (
          <span className="flex min-h-11 items-center gap-1 text-sm text-gray-700">
            {t('subscriptions.shared.about')}
            <Info topic={t('subscriptions.shared.about')} testId="subscriptions.shared.info">
              {t('subscriptions.shared.hint')}
            </Info>
          </span>
        )}
      </div>
      <SubscriptionsLoadState {...state.load} />
      {(listed || state.unlisted !== null) && <LoginSection state={state} />}
    </>
  );
}

/** The list for the view of its address (module comment). */
function ListBody({
  state,
  view,
  only,
}: {
  readonly state: ListState;
  readonly view: ListView;
  readonly only: boolean;
}) {
  const { t, locale, fullName } = useTexts();
  const stateText = useStateText();
  const bareState = useUnfiguredState();
  const { page, bare, now, fable, onLogin } = state;
  const orders = only ? WAITING_ORDERS : LIST_ORDERS;
  const order = orders.find((found) => found === view.sort) ?? orders[0]!;
  const { query, values } = view;
  const category = values[CATEGORY_KEY] ?? '';
  const provider = values[PROVIDER_KEY] ?? '';
  // the hub's set of the waiting ones is the whole list of that view; the search and the other filters narrow it
  const asking = page?.asking ?? null;
  const asks = ownerAsks(asking);
  // one that is new since the figures: the hub has not said yet whether it asks, so its own status does
  const asksBare = ownerAsks(null);
  const all: Listing[] = [
    ...[...(page?.entries.values() ?? [])].filter((entry) => !only || asks(entry.row)),
    ...bare.filter((row) => !only || asksBare(row)).map((row) => ({ row, account: null })),
  ];
  const noneShown = only && all.length === 0;
  // how many wait is the hub's word alone, by its newest answer. After a failed read (rows of an earlier one stay, but
  // are not counted), from an older hub that names none at all, while it names one the list does not hold (yet), and
  // while the list holds one that is new since that answer, it is not known
  const unknown = only && !(state.current && bare.length === 0 && (all.length > 0 || asking?.length === 0));
  const found = all.filter(
    ({ row, account }) =>
      (category === '' || account?.category === category) &&
      (provider === '' || (account ?? row).provider === provider) &&
      (query === '' || searchMatches(fullName(row), query, locale)),
  );
  const items =
    page === null
      ? []
      : inOrder(
          found,
          order,
          page.variant.orders,
          (entry) => (entry.account === null ? bareState(entry.row) : stateText(entry)),
          locale,
        ).map((entry): Line =>
          entry.account === null ? { row: entry.row, now, onLogin } : { entry, now, fable, onLogin },
        );
  const held = (page?.entries.size ?? 0) + bare.length;
  const narrowed = query.trim() !== '' || category !== '' || provider !== '';
  // under a search or a filter no number, as on every full list (`FullListPage`, KONZEPT E-101); the waiting ones are a
  // set the hub names, whose number is the one it stored or none, never that of the rows
  const count = narrowed ? null : !only ? all.length : unknown ? null : state.waiting;
  const rowsStand = page !== null && held > 0 && !(unknown && noneShown);
  const none = items.length > 0 ? null : noneShown ? 'subscriptions.waiting.none' : noMatch(bare, category, provider);
  return (
    <>
      {page === null && bare.length > 0 && (
        <UnfiguredList {...{ rows: bare, now, onLogin, only, query, provider, category }} />
      )}
      {(page !== null || state.none) && (
        // what is known of the list as a whole, a live region: it is empty under a search or a filter, whose result
        // `ListChange` below says
        <div role="status">
          {unknown && !state.noneNow ? (
            // whether one waits comes first: a list that holds none does not say it while the hub may know one
            <p className="text-gray-700" data-testid="subscriptions.all.none">
              {t('subscriptions.waiting.unknown')}
            </p>
          ) : held === 0 ? (
            <p className="text-gray-700" data-testid="subscriptions.empty">
              {t('subscriptions.empty')}
            </p>
          ) : (
            count !== null && (
              <p className="text-sm text-gray-600" data-testid="subscriptions.all.count" data-count={count}>
                {count === 1
                  ? t('calm.list.count.one')
                  : t('calm.list.count', { count: formatNumber(count, locale) })}
              </p>
            )
          )}
        </div>
      )}
      {/* stays mounted, so a screen reader hears each search, filter and order, also one that leaves no row */}
      <ListChange
        view={JSON.stringify([query.trim(), only, category, provider, order])}
        none={rowsStand ? none : null}
        ready={page !== null}
        testId="subscriptions.all.changed"
      />
      {rowsStand && (
        <WindowedList
          listId="subscriptions.all"
          items={items}
          {...(count !== null && { total: count })}
          uncounted={count === null}
          getKey={lineKey}
          Row={SubscriptionLine}
          same={sameLine}
          rowAttributes={lineAttributes}
          newest="start"
          page={PAGE_ROWS}
          maxRows={MAX_ROWS}
          testId="subscriptions.all.rows"
          className="flex flex-col divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white"
          // an open row menu or (i) paints beyond the box of its row (as the rows of `FullListPage`)
          rowClassName="min-w-0 px-2 py-1 sm:px-4 [&:has([role=dialog])]:[content-visibility:visible] [&:has([role=menu])]:[content-visibility:visible]"
          empty={
            none !== null && (
              <p className="px-4 py-2 text-sm text-gray-600" data-testid="subscriptions.all.none">
                {t(none)}
              </p>
            )
          }
        />
      )}
    </>
  );
}

export function SubscriptionsAllScreen() {
  const { t } = useTexts();
  const state = useListPage();
  const { fable, page, listed, bare: unfiguredRows } = state;
  // without figures the rows stand by name, the one order that needs none
  const bare = page === null && unfiguredRows.length > 0;
  const [waitingValue] = useQueryParam(WAITING_KEY);
  const only = waitingValue === '1';
  const sorts = useMemo<readonly SortChoice[]>(
    () =>
      (bare ? (['name'] as const) : only ? WAITING_ORDERS : LIST_ORDERS).map((id: ListOrder) => ({
        id,
        label: t(`subscriptions.sort.${id}`),
      })),
    [t, only, bare],
  );
  const [category] = useQueryParam(CATEGORY_KEY);
  const [provider] = useQueryParam(PROVIDER_KEY);
  const sections = page?.variant.sections ?? null;
  const filters = useMemo<readonly FilterDef[]>(() => {
    // a chosen one stays an option, and its filter stands, also when the list no longer holds another one or none of
    // it: what the address filters is always shown and can be reset
    const held = (sections ?? []).map((section) => section.category);
    const chosen = CATEGORIES.some((value) => value === category);
    const categories = CATEGORIES.filter((value) => held.includes(value) || value === category);
    const providers = [
      ...new Set([
        ...(sections ?? []).flatMap((section) => section.groups.map((group) => group.provider)),
        // the rows without figures are in no group; one whose provider the hub does not name offers none
        ...unfiguredRows.flatMap((row) => row.provider ?? []),
        ...(provider ? [provider] : []),
      ]),
    ];
    return [
      {
        key: WAITING_KEY,
        label: t('subscriptions.figure.asking'),
        options: [{ value: '1', label: t('subscriptions.acting') }],
      },
      ...(categories.length > 1 || chosen
        ? [
            {
              key: CATEGORY_KEY,
              label: t('subscriptions.filter.category'),
              options: categories.map((value) => ({ value, label: t(`subscriptions.section.${value}`) })),
            },
          ]
        : []),
      ...(providers.length > 1 || provider
        ? [
            {
              key: PROVIDER_KEY,
              label: t('subscriptions.filter.provider'),
              options: providers.map((value) => ({ value, label: providerName(value) })),
            },
          ]
        : []),
    ];
  }, [t, sections, unfiguredRows, category, provider]);
  // a page that lists nothing (none yet, still read, a failed read) offers no filter, but the ones the address sets
  // stand with their chips and "Reset": they would narrow the rows again
  const active = useMemo(() => {
    const values: Readonly<Record<string, string>> = {
      [WAITING_KEY]: only ? '1' : '',
      [CATEGORY_KEY]: category,
      [PROVIDER_KEY]: provider,
    };
    return filters.filter(({ key }) => values[key] !== '');
  }, [filters, only, category, provider]);
  if (state.locked !== null) return <Navigate to={state.locked} replace />;
  return (
    <FullListPage
      title={t(only ? 'subscriptions.acting' : 'subscriptions.all.title')}
      back={{ to: `/subscriptions${fable ? `?${FABLE_KEY}=1` : ''}`, label: t('subscriptions.title') }}
      // the search, the order and further filters only once there is something to search, order and filter
      search={listed}
      searchLabel={t('subscriptions.all.search')}
      localSearch
      filters={listed ? filters : active}
      {...(listed && { sorts })}
      intro={<Intro state={state} />}
      body={(view) => <ListBody state={state} view={view} only={only} />}
      testId="subscriptions.all"
    />
  );
}
