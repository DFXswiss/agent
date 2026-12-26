// The list of the subscriptions (`/subscriptions/all`, rule E-30, KOR-68): the one place in the app where every single
// subscription stands (rule E-61; owner, 2026-12-26, on the table that stood on `/subscriptions`: "diese Abos kachel hat
// auf dieser website nichts verloren, das gehört auf eine eigene website"), in the shell of every full list
// (`FullListPage`, ADR-796, with a body of its own: the organizations' sections search with it).
//
// - ONE windowed list with one row per subscription (`SubscriptionRows.tsx`), loading while the reader scrolls. A row
//   shows the name, whether it can be used and when, what it needs with its login, and what is left; a click opens its
//   windows, its reading and its facts. Its menu holds the login or check it asks for and "Copy ID".
// - Above it the hub's totals of every category and provider (`CategoryTotals`), each with its (i).
// - The search over the names (in the state of the page only, never in the address: the names are e-mail addresses),
//   "Sort by" (`?sort=`, `LIST_ORDERS`) and the filters: the waiting ones (`?waiting=1`), the category (`?category=`)
//   and the provider (`?provider=`), the last two while there is more than one.
// - `?waiting=1`: the same list with exactly the ones that ask for a login or a check (the hub's `owner_requests`), the
//   least free first without a choice. The overview's "Waiting for you" and the home page's "Needs a decision" lead here.
// - `?login=<id>` (a notification, "Needs a decision") opens that login at once and is removed from the address; the own
//   subscription's opens on "Model access".
// - ADR-1892: an active admin also finds the organization's subscriptions that wait for a login or check
//   (`OrgSubscriptions`): the first ten of each organization, with `?waiting=1` all of them.
//
// Every figure is the hub's (`useSubscriptionsRead`); the rows add what only the owner can read - name, note, use. The
// figures come first, the records are opened behind them (owner rule 2026-12-12: within 100 ms).
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { searchMatches } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { inOrder, LIST_ORDERS, type ListOrder, WAITING_ORDERS } from '../../../core/subscriptions/overview-view';
import {
  LOGIN_PARAM,
  opening,
  ownerAsks,
  providerName,
  startLoginPath,
} from '../../../core/subscriptions/subscriptions';
import '../../../core/i18n/lazy/subscription-login';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type ListView, type SortChoice } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { useQueryParam } from '../../calm/useQuery';
import { WindowedList } from '../../lists/WindowedList';
import { AddressNotes, AddressOutcomes, notesById } from '../../subscriptions/AddressOutcomes';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { useSubscriptionsRead } from '../../subscriptions/NetFree';
import { OrgSubscriptions } from '../../subscriptions/OrgSubscriptions';
import { CategoryTotals, type OnLogin } from '../../subscriptions/ProviderList';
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
import { AddLink, FABLE_KEY, FableSwitch, useFable, WAITING_KEY } from './parts';

const CATEGORY_KEY = 'category';
const PROVIDER_KEY = 'provider';
/** The rows a move of the window adds, and the most it renders (as `FullListPage` does). */
const PAGE_ROWS = 25;
const MAX_ROWS = 200;

/** The subscriptions with the hub's figures and the login that runs on the page. */
function useListPage() {
  const [fable, setFable] = useFable();
  // the list shows no chart: its figures are read without a course
  const { locked, rows, listed, now, page, load, reload, addresses } = useSubscriptionsRead(null, fable);
  const notes = useMemo(() => notesById(addresses), [addresses]);
  const navigate = useNavigate();
  const [search, setSearch] = useSearchParams();
  // the subscription whose login runs on this page (one at a time), by its key
  const [loginKey, setLoginKey] = useState<string | null>(null);
  // every click starts a new login (a new `claude.login`, so a new check for humans when the provider's one ran out)
  const [round, setRound] = useState(0);
  const onLogin = useCallback<OnLogin>(
    (row) => {
      // the own subscription and the second agent program's login log in on "Model access" (`startLoginPath`: the own
      // subscription's login opens there at once)
      if (row.primary || row.source === 'program') {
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
    rows?.find((row) => row.key === loginKey && row.source === 'record' && !row.primary && !opening(row)) ?? null;
  // the own subscription logs in in its credentials on "Model access": a link to it (the hub's notification names its
  // ID) goes there and opens its login at once ("Log in again")
  const own = rows?.find((row) => row.key === loginKey && row.source === 'record' && row.primary) ?? null;
  useEffect(() => {
    if (own !== null) void navigate(startLoginPath(own));
  }, [own, navigate]);
  return {
    locked,
    rows,
    listed,
    now,
    fable,
    setFable,
    page,
    load,
    onLogin,
    login,
    round,
    closeLogin: () => setLoginKey(null),
    reload,
    addresses,
    // each own record's outcome for its own row (`AddressNote`), the same object while the outcomes stay
    notes,
  };
}

type ListState = ReturnType<typeof useListPage>;

/** The login that runs on the page: of one subscription at a time, opened by its row or by `?login=<id>`. */
function LoginSection({ state }: { readonly state: ListState }) {
  const { fullName } = useTexts();
  const { login } = state;
  if (login === null) return null;
  return (
    <section
      className="flex flex-col gap-1"
      data-testid="subscriptions.login"
      data-key={login.key}
      data-mode={login.mailbox ? 'automatic' : 'manual'}
    >
      <h2 className="font-semibold [overflow-wrap:anywhere]">{fullName(login)}</h2>
      <SubscriptionLogin
        key={`${login.key}:${state.round}`}
        // a subscription with its own mailbox logs in automatically: a check for humans is shown here at once
        input={{
          subscriptionId: login.key,
          mode: login.mailbox ? 'automatic' : 'manual',
          ...(login.mailbox && { ownMailbox: true }),
        }}
        onDone={() => {
          state.closeLogin();
          state.reload();
        }}
        onClose={state.closeLogin}
      />
    </section>
  );
}

/** What stands above the filters: "Fable only" and "Add subscription", the state of the load, the login that runs, the
 *  addresses that could not be stored and, for the whole list, the hub's totals. */
function Intro({ state, only }: { readonly state: ListState; readonly only: boolean }) {
  const { t } = useTexts();
  const { page, rows, listed, now, fable } = state;
  const shared = page !== null && [...page.entries.values()].some((entry) => entry.row.source === 'shared');
  return (
    <>
      <div className="flex min-w-0 flex-wrap items-center gap-x-6" data-testid="subscriptions.all.tools">
        {listed && <FableSwitch fable={fable} onFable={state.setFable} />}
        {rows !== null && <AddLink />}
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
      {listed && <LoginSection state={state} />}
      {/* the members' addresses of the own records this load could not store: one line per kind with how many and
          the step, each record's own row says why (ADR-1892 section 6c, `AddressOutcomes`) */}
      <AddressOutcomes outcomes={state.addresses} testId="subscriptions.addresses" />
      {!only && page !== null && page.entries.size > 0 && (
        <CategoryTotals
          sections={page.variant.sections}
          found={page.entries}
          asking={page.asking}
          now={now}
          fable={fable}
        />
      )}
    </>
  );
}

/** The list for the view of its address (module comment). */
function ListBody({ state, view, only }: { readonly state: ListState; readonly view: ListView; readonly only: boolean }) {
  const { t, locale, fullName } = useTexts();
  const stateText = useStateText();
  const { page, now, fable, onLogin } = state;
  const orders = only ? WAITING_ORDERS : LIST_ORDERS;
  const order = orders.find((found) => found === view.sort) ?? orders[0]!;
  const { query, values } = view;
  const category = values[CATEGORY_KEY] ?? '';
  const provider = values[PROVIDER_KEY] ?? '';
  // the hub's set of the waiting ones is the whole list of that view; the search and the other filters narrow it
  const asks = ownerAsks(page?.asking ?? null);
  const all = [...(page?.entries.values() ?? [])].filter((entry) => !only || asks(entry.row));
  const found = all.filter(
    ({ row, account }) =>
      (category === '' || account.category === category) &&
      (provider === '' || account.provider === provider) &&
      (query === '' || searchMatches(fullName(row), query, locale)),
  );
  const items =
    page === null
      ? []
      : inOrder(found, order, page.variant.orders, stateText, locale).map(
          (entry): ListItem => ({ entry, now, fable, onLogin }),
        );
  const narrowed = query !== '' || category !== '' || provider !== '';
  const count = (value: number) => formatNumber(value, locale);
  const orgView = useMemo(() => (only ? { query, order } : null), [only, query, order]);
  return (
    <>
      {/* the subscriptions of the user's organizations that wait for an admin's login or check (ADR-1892): with the
          filter all of them with the search and the order of this page, else the first ten of each organization */}
      <OrgSubscriptions now={now} view={orgView} />
      {page !== null && page.entries.size === 0 && (
        <p className="text-gray-700" data-testid="subscriptions.empty">
          {t('subscriptions.empty')}
        </p>
      )}
      {page !== null && page.entries.size > 0 && (
        <>
          <p
            className="text-sm text-gray-600"
            role="status"
            data-testid="subscriptions.all.count"
            data-count={items.length}
          >
            {narrowed
              ? t('calm.list.count.filtered', { shown: count(items.length), total: count(all.length) })
              : all.length === 1
                ? t('calm.list.count.one')
                : t('calm.list.count', { count: count(all.length) })}
          </p>
          <WindowedList
            listId="subscriptions.all"
            items={items}
            getKey={itemKey}
            Row={ListRow}
            same={sameItem}
            rowAttributes={itemAttributes}
            newest="start"
            page={PAGE_ROWS}
            maxRows={MAX_ROWS}
            testId="subscriptions.all.rows"
            className="flex flex-col divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white"
            // an open row menu or (i) paints beyond the box of its row (as the rows of `FullListPage`)
            rowClassName="min-w-0 px-2 py-1 sm:px-4 [&:has([role=dialog])]:[content-visibility:visible] [&:has([role=menu])]:[content-visibility:visible]"
            empty={
              <p className="px-4 py-2 text-sm text-gray-600" data-testid="subscriptions.all.none">
                {t(only && all.length === 0 ? 'subscriptions.waiting.none' : 'calm.list.none')}
              </p>
            }
          />
        </>
      )}
    </>
  );
}

export function SubscriptionsAllScreen() {
  const { t } = useTexts();
  const state = useListPage();
  const { fable, listed, page } = state;
  const [waitingValue] = useQueryParam(WAITING_KEY);
  const only = waitingValue === '1';
  const sorts = useMemo<readonly SortChoice[]>(
    () =>
      (only ? WAITING_ORDERS : LIST_ORDERS).map((id: ListOrder) => ({ id, label: t(`subscriptions.sort.${id}`) })),
    [t, only],
  );
  const sections = page?.variant.sections ?? null;
  const filters = useMemo<readonly FilterDef[]>(() => {
    const categories = (sections ?? []).map((section) => section.category);
    const providers = [
      ...new Set((sections ?? []).flatMap((section) => section.groups.map((group) => group.provider))),
    ];
    return [
      {
        key: WAITING_KEY,
        label: t('subscriptions.figure.asking'),
        options: [{ value: '1', label: t('subscriptions.acting') }],
      },
      ...(categories.length > 1
        ? [
            {
              key: CATEGORY_KEY,
              label: t('subscriptions.filter.category'),
              options: categories.map((value) => ({ value, label: t(`subscriptions.section.${value}`) })),
            },
          ]
        : []),
      ...(providers.length > 1
        ? [
            {
              key: PROVIDER_KEY,
              label: t('subscriptions.filter.provider'),
              options: providers.map((value) => ({ value, label: providerName(value) })),
            },
          ]
        : []),
    ];
  }, [t, sections]);
  if (state.locked !== null) return <Navigate to={state.locked} replace />;
  return (
    // each own record's row says why its address was not stored for the members (`AddressNote`)
    <AddressNotes.Provider value={state.notes}>
      <FullListPage
        title={t(only ? 'subscriptions.acting' : 'subscriptions.all.title')}
        back={{ to: `/subscriptions${fable ? `?${FABLE_KEY}=1` : ''}`, label: t('subscriptions.title') }}
        // the search, the order and the filters only once there is something to search, order and filter
        search={listed}
        searchLabel={t('subscriptions.all.search')}
        localSearch
        {...(listed && { sorts, filters })}
        intro={<Intro state={state} only={only} />}
        body={(view) => <ListBody state={state} view={view} only={only} />}
        testId="subscriptions.all"
      />
    </AddressNotes.Provider>
  );
}
