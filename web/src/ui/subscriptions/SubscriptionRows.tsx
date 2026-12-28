// One row of the list of the subscriptions (`/subscriptions/all`, rule E-30, KOR-68; calm pages ADR-796): the line of
// the subscription, which opens to its windows and facts (`Account`), with its row menu - the one action the record asks
// its owner for ("Log in now", "Check now") and, for one of another owner, "Copy ID" (its ID is not shown beside its
// name, C9).
import { rowAction, rowState } from '../../core/subscriptions/overview-view';
import type { SubscriptionRow } from '../../core/subscriptions/subscriptions';
import type { Entry } from '../../core/subscriptions/summary';
import '../../core/i18n/lazy/calm';
import { RowMenu, type RowMenuItem } from '../calm/RowMenu';
import type { RowProps } from '../lists/WindowedList';
import { Account, type OnLogin } from './ProviderList';
import { useTexts } from './texts';

/** One subscription of the list with what its row needs. */
export interface ListItem {
  readonly entry: Entry;
  /** The clock of the page. */
  readonly now: number;
  /** The switch "Fable" (the (i) of a figure names the windows it combines). */
  readonly fable: boolean;
  /** Opens the login of the subscription on the page. */
  readonly onLogin: OnLogin;
}

export const itemKey = (item: ListItem): string => item.entry.account.key;

export const itemAttributes = (item: ListItem) => ({
  'data-key': item.entry.row.key,
  'data-state': rowState(item.entry),
});

export const sameItem = (a: ListItem, b: ListItem): boolean =>
  a.entry === b.entry && a.now === b.now && a.fable === b.fable && a.onLogin === b.onLogin;

/** The state of a row in words, by which "Sort by" orders it: what it needs in its status' words, else usable or not,
 *  else what it is (view only, no data, measurement failed, not verifiable). */
export function useStateText(): (entry: Entry) => string {
  const { t } = useTexts();
  return (entry) => {
    const state = rowState(entry);
    if (state === 'needs') return t(`subscriptions.status.${entry.row.status}`);
    if (state === 'usable' || state === 'unusable') return t(`subscriptions.state.${state}`);
    return t(`subscriptions.row.${state}`);
  };
}

/** The row menu (module comment); nothing for a row without an action. */
export function RowActions({ row, onLogin }: { readonly row: SubscriptionRow; readonly onLogin: OnLogin }) {
  const { t, title } = useTexts();
  const action = rowAction(row);
  const items: RowMenuItem[] = [];
  if (action !== null)
    items.push({
      id: action,
      label: t(action === 'check' ? 'subscriptions.row.check' : 'subscriptions.login'),
      onSelect: () => onLogin(row),
      testId: 'subscriptions.row.login',
    });
  if (row.source === 'shared')
    items.push({
      id: 'copy-id',
      label: t('calm.copy-id'),
      onSelect: () => void navigator.clipboard.writeText(row.key).catch(() => undefined),
      testId: 'subscriptions.row.copy-id',
    });
  return <RowMenu name={title(row)} items={items} testId="subscriptions.row.actions" />;
}

export function ListRow({ item }: RowProps<ListItem>) {
  const { entry, now, fable, onLogin } = item;
  return (
    <Account
      entry={entry}
      now={now}
      fable={fable}
      onLogin={onLogin}
      menu={<RowActions row={entry.row} onLogin={onLogin} />}
    />
  );
}
