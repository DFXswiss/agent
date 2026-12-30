// The rows of `/subscriptions/all` before the figures of an older hub are there, or when they fail (`unfigured`): such a
// hub may take up to a minute for its summary, so the page shows at once what the list and the opened records say - the
// name, the provider, what a subscription needs and its actions - and no figure. The rows with the figures
// (`SubscriptionRows.tsx`) take their place as soon as the summary is there. One that is new since the figures shown
// stands among those rows in the same form (`UnfiguredRow`).
import { Link } from 'react-router-dom';
import { searchMatches } from '../../core/calm/query';
import { alphabetical, rowAction } from '../../core/subscriptions/overview-view';
import {
  loginPath,
  onAccessPage,
  ownerAsks,
  providerName,
  type SubscriptionRow,
} from '../../core/subscriptions/subscriptions';
import '../../core/i18n/lazy/subscription-login';
import '../../core/i18n/lazy/sublimits';
import '../../core/i18n/lazy/calm';
import { ListChange } from '../calm/ListChange';
import { type RowProps, WindowedList } from '../lists/WindowedList';
import { NeedLine, type OnLogin, UnverifiableLine } from './ProviderList';
import { RowActions } from './SubscriptionRows';
import { useTexts } from './texts';

const PAGE_ROWS = 25;
const MAX_ROWS = 200;
const LINK = 'inline-flex min-h-11 items-center text-xs text-blue-800 underline';

export interface UnfiguredItem {
  readonly row: SubscriptionRow;
  readonly now: number;
  readonly onLogin: OnLogin;
}

const keyOf = (item: UnfiguredItem): string => item.row.key;
export const unfiguredAttributes = (item: UnfiguredItem) => ({ 'data-key': item.row.key });
export const sameUnfigured = (a: UnfiguredItem, b: UnfiguredItem): boolean =>
  a.row === b.row && a.now === b.now && a.onLogin === b.onLogin;

/** What a row says about its use before its figures, in a word. */
export function useUnfiguredState(): (row: SubscriptionRow) => string {
  const { t, statusText } = useTexts();
  return (row) => (row.status === 'measured' ? t('subscription-login.state.unchecked') : statusText(row));
}

/** The sentence of a list that shows no row for the choice: one of `rows` that is left out only because the hub has not
 *  said (yet) what its category or its provider is may still match, so it speaks of the ones loaded so far. */
export const noMatch = (rows: readonly SubscriptionRow[], category: string, provider: string): string =>
  (category !== '' && rows.length > 0) || (provider !== '' && rows.some((row) => row.provider === null))
    ? 'calm.list.none.loaded'
    : 'calm.list.none';

export function UnfiguredRow({ item }: RowProps<UnfiguredItem>) {
  const { row, now, onLogin } = item;
  const { t, title, detail } = useTexts();
  const stateText = useUnfiguredState();
  const name = title(row);
  const more = detail(row);
  return (
    <div
      className="flex min-w-0 items-start gap-x-1 py-1 text-sm"
      data-testid="subscriptions.unfigured"
      data-key={row.key}
      data-status={row.status}
    >
      <div className="flex min-w-0 flex-1 flex-col [overflow-wrap:anywhere]">
        <span>
          <span className="font-medium" data-testid="subscriptions.unfigured.title">
            {name}
          </span>
          <span className="text-gray-600">
            {more !== null && more !== name && ` ${more}`} ·{' '}
            {row.provider === null ? t('subscription-login.org.provider.unknown') : providerName(row.provider)}
          </span>
        </span>
        <NeedLine row={row} now={now} onLogin={onLogin} />
        {row.need === null && (
          <span className="text-gray-700" data-testid="subscriptions.unfigured.state">
            {stateText(row)}
          </span>
        )}
        <UnverifiableLine row={row} />
        {row.need === null && rowAction(row) === 'login' && (
          <button
            type="button"
            className="inline-flex min-h-11 items-center self-start font-semibold text-blue-800 underline"
            onClick={() => onLogin(row)}
            data-testid="subscriptions.unfigured.login"
          >
            {t('subscriptions.login')}
          </button>
        )}
        {row.source === 'record' && (
          <span className="flex min-w-0 flex-wrap gap-x-4">
            <Link
              to={onAccessPage(row) ? loginPath(row) : '/subscriptions/manage'}
              className={LINK}
              data-testid="subscriptions.unfigured.manage"
            >
              {t(onAccessPage(row) ? 'subscriptions.manage.own' : 'subscriptions.manage')}
            </Link>
            {row.byKind !== true && (
              <Link
                to={`/subscriptions/limits/${encodeURIComponent(row.key)}`}
                className={LINK}
                data-testid="subscriptions.unfigured.limits"
              >
                {t('sublimits.link')}
              </Link>
            )}
          </span>
        )}
      </div>
      <span className="flex min-h-11 w-11 shrink-0 items-center justify-end md:w-8">
        <RowActions row={row} onLogin={onLogin} />
      </span>
    </div>
  );
}

/** `rows` by name in the order of the list (`alphabetical`). `only`: the ones whose status asks their owner; how many
 *  wait only the figures say, so that is named as not known. A chosen `category` is the hub's word too: no row is listed
 *  for it before, nor for a chosen `provider` one whose provider the hub does not name. */
export function UnfiguredList({
  rows,
  now,
  onLogin,
  only,
  query,
  provider,
  category,
}: {
  readonly rows: readonly SubscriptionRow[];
  readonly now: number;
  readonly onLogin: OnLogin;
  readonly only: boolean;
  readonly query: string;
  readonly provider: string;
  readonly category: string;
}) {
  const { t, locale, fullName } = useTexts();
  const asks = ownerAsks(null);
  const items = rows
    .filter(
      (row) =>
        category === '' &&
        (!only || asks(row)) &&
        (provider === '' || row.provider === provider) &&
        (query === '' || searchMatches(fullName(row), query, locale)),
    )
    .sort(alphabetical)
    .map((row): UnfiguredItem => ({ row, now, onLogin }));
  const chosen = query.trim() !== '' || provider !== '' || category !== '';
  const none = items.length === 0 && chosen ? noMatch(rows, category, provider) : null;
  return (
    <>
      {/* a region that stays while it says nothing, so a screen reader hears that the waiting ones are not known */}
      <div role="status" className="empty:sr-only" data-testid="subscriptions.unfigured.status">
        {only && (
          <p className="text-gray-700" data-testid="subscriptions.unfigured.unknown">
            {t('subscriptions.waiting.unknown')}
          </p>
        )}
      </div>
      {/* and each choice, also one that shows no row */}
      <ListChange
        view={JSON.stringify([query.trim(), provider, category, only])}
        none={none}
        ready
        testId="subscriptions.unfigured.changed"
      />
      {none !== null && (
        <p className="px-4 py-2 text-sm text-gray-600" data-testid="subscriptions.unfigured.none">
          {t(none)}
        </p>
      )}
      {items.length > 0 && (
        <WindowedList
          listId="subscriptions.all"
          items={items}
          // the hub names no number of these rows (KONZEPT E-101)
          uncounted
          getKey={keyOf}
          Row={UnfiguredRow}
          same={sameUnfigured}
          rowAttributes={unfiguredAttributes}
          newest="start"
          page={PAGE_ROWS}
          maxRows={MAX_ROWS}
          testId="subscriptions.unfigured.rows"
          className="flex flex-col divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white"
          // an open row menu paints beyond the box of its row (as the rows with the figures)
          rowClassName="min-w-0 px-2 py-1 sm:px-4 [&:has([role=menu])]:[content-visibility:visible]"
        />
      )}
    </>
  );
}
