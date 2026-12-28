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
//   least free first without a choice. The overview's "Action needed" and the home page's "Needs a decision" lead here.
// - `?login=<id>` (a notification, "Needs a decision") opens that login at once and is removed from the address; the own
//   subscription's, of either provider, opens on "Model access".
//
// Every figure is the hub's (`useSubscriptionsRead`); the rows add what only the owner can read - name, note, use. The
// figures come first, the records are opened behind them (within 100 ms). An older hub may take up to a minute for them:
// there the records are opened at once and stand without figures until those are there (`UnfiguredList.tsx`).
import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { searchMatches } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { adminOrgIds } from '../../../core/subscriptions/orgs';
import {
  inOrder,
  LIST_ORDERS,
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
} from '../../../core/subscriptions/subscriptions';
import '../../../core/i18n/lazy/subscription-login';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type ListView, type SortChoice } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { useQueryParam } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { WindowedList } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { AddressNotes, AddressOutcomes, notesById } from '../../subscriptions/AddressOutcomes';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { useSubscriptionsRead } from '../../subscriptions/NetFree';
import { OrgProgramLogin } from '../../subscriptions/OrgProgramLogin';
import type { OnLogin } from '../../subscriptions/ProviderList';
import { UnfiguredList } from '../../subscriptions/UnfiguredList';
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
import { AddLink, FABLE_KEY, FableSwitch, LINK, useFable, WAITING_KEY } from './parts';

const CATEGORY_KEY = 'category';
const PROVIDER_KEY = 'provider';
/** The rows a move of the window adds, and the most it renders (as `FullListPage` does). */
const PAGE_ROWS = 25;
const MAX_ROWS = 200;

/** The subscriptions with the hub's figures and the login that runs on the page. */
function useListPage() {
  const [fable, setFable] = useFable();
  // the list shows no chart: its figures are read without a course
  const { locked, rows, listed, now, page, current, load, reload, addresses } = useSubscriptionsRead(null, fable);
  const notes = useMemo(() => notesById(addresses), [addresses]);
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
  return {
    locked,
    rows,
    listed,
    now,
    fable,
    setFable,
    page,
    current,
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

interface LoginProps {
  readonly login: NonNullable<ListState['login']>;
  readonly onDone: () => void;
  readonly onClose: () => void;
}

/** The login of a subscription of each provider this version knows. */
const LOGINS: Readonly<Record<string, ((props: LoginProps) => ReactNode) | undefined>> = {
  claude: ({ login, onDone, onClose }) => (
    <SubscriptionLogin
      // a subscription with its own mailbox logs in automatically: a check for humans is shown here at once
      input={{
        subscriptionId: login.key,
        mode: login.mailbox ? 'automatic' : 'manual',
        ...(login.mailbox && { ownMailbox: true }),
      }}
      onDone={onDone}
      onClose={onClose}
    />
  ),
  // by its ID: the plain login fills the user's primary record
  openai: ({ login, onDone, onClose }) => (
    <OrgProgramLogin target={{ subscriptionId: login.key }} onDone={onDone} onClose={onClose} />
  ),
};

/** The login that runs on the page: of one subscription at a time, opened by its row or by `?login=<id>`. */
function LoginSection({ state }: { readonly state: ListState }) {
  const { fullName } = useTexts();
  const { login } = state;
  // no login of a provider this version does not know
  const Login = login === null ? undefined : LOGINS[login.provider];
  if (login === null || Login === undefined) return null;
  // every click is a new login
  const key = `${login.key}:${state.round}`;
  const done = () => {
    state.closeLogin();
    state.reload();
  };
  return (
    <section
      className="flex flex-col gap-1"
      data-testid="subscriptions.login"
      data-key={login.key}
      data-mode={login.mailbox ? 'automatic' : 'manual'}
    >
      <h2 className="font-semibold [overflow-wrap:anywhere]">{fullName(login)}</h2>
      <Login key={key} login={login} onDone={done} onClose={state.closeLogin} />
    </section>
  );
}

/** What stands above the filters: "Fable only", "Add subscription" and for an admin the way to the subscriptions of the
 *  organizations, the state of the load, the login that runs and the addresses that could not be stored. */
function Intro({ state }: { readonly state: ListState }) {
  const { t } = useTexts();
  const { app } = useAppEnv();
  // an outside link to the waiting ones (`/subscriptions?waiting=1`) lands here also for those of an organization
  const admin = useStore((found) => adminOrgIds(found).length > 0, app.store);
  const { page, rows, fable } = state;
  const listed = state.listed || unfigured(rows, page !== null) !== null;
  const shared = page !== null && [...page.entries.values()].some((entry) => entry.row.source === 'shared');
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
      {listed && <LoginSection state={state} />}
      {/* the members' addresses of the own records this load could not store: one line per kind with how many and
          the step, each record's own row says why (ADR-1892 section 6c, `AddressOutcomes`) */}
      <AddressOutcomes outcomes={state.addresses} testId="subscriptions.addresses" />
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
  const { page, now, fable, onLogin } = state;
  const orders = only ? WAITING_ORDERS : LIST_ORDERS;
  const order = orders.find((found) => found === view.sort) ?? orders[0]!;
  const { query, values } = view;
  const category = values[CATEGORY_KEY] ?? '';
  const provider = values[PROVIDER_KEY] ?? '';
  // the hub's set of the waiting ones is the whole list of that view; the search and the other filters narrow it
  const asking = page?.asking ?? null;
  const asks = ownerAsks(asking);
  const all = [...(page?.entries.values() ?? [])].filter((entry) => !only || asks(entry.row));
  const noneShown = only && all.length === 0;
  // how many wait is the hub's word alone, by its newest answer. After a failed read (rows of an earlier one stay, but
  // are not counted), from an older hub that names none at all, and while it names one the list does not hold (yet),
  // it is not known
  const unknown = only && !(state.current && (all.length > 0 || asking?.length === 0));
  const found = all.filter(
    ({ row, account }) =>
      (category === '' || account.category === category) &&
      (provider === '' || account.provider === provider) &&
      (query === '' || searchMatches(fullName(row), query, locale)),
  );
  const items =
    page === null
      ? []
      : inOrder(found, order, page.variant.orders, stateText, locale).map((entry): ListItem => ({
          entry,
          now,
          fable,
          onLogin,
        }));
  const bare = unfigured(state.rows, page !== null);
  const narrowed = query !== '' || category !== '' || provider !== '';
  const count = (value: number) => formatNumber(value, locale);
  return (
    <>
      {bare !== null && <UnfiguredList {...{ rows: bare, now, onLogin, only, query, provider, category }} />}
      {page !== null && (
        // one live region for all it can say, so a screen reader hears every change of it
        <div role="status">
          {unknown ? (
            // whether one waits comes first: a list that holds none does not say it while the hub may know one
            <p className="text-gray-700" data-testid="subscriptions.all.none">
              {t('subscriptions.waiting.unknown')}
            </p>
          ) : page.entries.size === 0 ? (
            <p className="text-gray-700" data-testid="subscriptions.empty">
              {t('subscriptions.empty')}
            </p>
          ) : (
            <p className="text-sm text-gray-600" data-testid="subscriptions.all.count" data-count={items.length}>
              {narrowed
                ? t('calm.list.count.filtered', { shown: count(items.length), total: count(all.length) })
                : all.length === 1
                  ? t('calm.list.count.one')
                  : t('calm.list.count', { count: count(all.length) })}
            </p>
          )}
        </div>
      )}
      {page !== null && page.entries.size > 0 && !(unknown && noneShown) && (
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
              {t(noneShown ? 'subscriptions.waiting.none' : 'calm.list.none')}
            </p>
          }
        />
      )}
    </>
  );
}

export function SubscriptionsAllScreen() {
  const { t } = useTexts();
  const state = useListPage();
  const { fable, page } = state;
  // without figures the rows stand by name, the one order that needs none
  const bare = unfigured(state.rows, page !== null) !== null;
  const listed = state.listed || bare;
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
  }, [t, sections, category, provider]);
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
    // each own record's row says why its address was not stored for the members (`AddressNote`)
    <AddressNotes.Provider value={state.notes}>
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
    </AddressNotes.Provider>
  );
}
