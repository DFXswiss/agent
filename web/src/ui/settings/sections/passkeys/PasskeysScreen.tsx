// Every passkey of the account, the list page `/settings/passkeys` below the page "Account" (06-web.md section 3.6):
// newest first, read page by page as the list is scrolled, each with the same cells and the same "Remove" as in the
// section (`rows.tsx`, `ColumnRow`). The search covers what a row says (its number, "this session", whether it unlocks
// the keys); the orders are the hub's, its reverse and by last use, each of the whole list. By number is the hub's own.
import '../../../../core/i18n/lazy/lists';
import { useMemo } from 'react';
import type { PasskeyRow } from '../../../../core/account/passkeys';
import { LIMIT } from '../../../../core/org/pages';
import { type ColumnItem, ColumnRow } from '../../../calm/ColumnRow';
import { FullListPage } from '../../../calm/FullListPage';
import { byLatest } from '../../../calm/orders';
import { useI18n } from '../../../i18n';
import { useListSorts } from '../../../screens/task/work/sorts';
import { passkeyAttributes, passkeyKey, usePasskeys } from './rows';

type Item = ColumnItem<PasskeyRow>;

const itemKey = (item: Item) => passkeyKey(item.row);
const itemAttributes = (item: Item) => passkeyAttributes(item.row);
const usedAt = (item: Item) => item.row.lastUsedAt;

export function PasskeysScreen() {
  const { t } = useI18n();
  const { list, columns, text, notice, dialog } = usePasskeys(LIMIT);
  const { rows } = list;
  const items = useMemo(() => (rows ?? []).map((row): Item => ({ row, columns })), [rows, columns]);
  const others = [{ id: 'used', label: t('calm.list.sort.used'), compare: byLatest(usedAt) }];
  const sorts = useListSorts(items, itemKey, { given: 'newest', back: true, others }, list.paging);
  return (
    <>
      <FullListPage<Item>
        listId="settings.passkeys"
        title={t('passkeys.title')}
        back={{ to: '/settings', label: t('shell.page.account-title') }}
        {...(notice !== null && { intro: notice })}
        items={items}
        getKey={itemKey}
        Row={ColumnRow}
        rowAttributes={itemAttributes}
        text={(item) => text(item.row)}
        sorts={sorts}
        ready={rows !== null}
        empty={
          list.code === null && (
            <p className="text-gray-600" role="status" data-testid="passkeys.loading">
              {t('lists.loading')}
            </p>
          )
        }
        hasMore={list.paging.hasMore}
        loading={list.paging.loading}
        failed={list.paging.failed}
        onLoadMore={list.paging.loadMore}
        testId="passkeys.all"
      />
      {dialog}
    </>
  );
}
