// Every passkey of the account, the list page `/settings/passkeys` below the page "Account" (06-web.md section 3.6):
// newest first or, by the hub, oldest first (`useHubView`), read page by page as the list is scrolled, each with the same
// cells and the same "Remove" as in the section (`rows.tsx`, `ColumnRow`). A passkey has no name to search.
import '../../../../core/i18n/lazy/lists';
import { useMemo } from 'react';
import type { PasskeyRow } from '../../../../core/account/passkeys';
import { LIMIT } from '../../../../core/org/pages';
import { type ColumnItem, ColumnRow } from '../../../calm/ColumnRow';
import { FullListPage } from '../../../calm/FullListPage';
import { useHubView } from '../../../calm/useHubView';
import { useI18n } from '../../../i18n';
import { passkeyAttributes, passkeyKey, usePasskeys } from './rows';

type Item = ColumnItem<PasskeyRow>;

const itemKey = (item: Item) => passkeyKey(item.row);
const itemAttributes = (item: Item) => passkeyAttributes(item.row);

export function PasskeysScreen() {
  const { t } = useI18n();
  const asked = useHubView<Item>();
  const { list, columns, notice, dialog } = usePasskeys(LIMIT, asked);
  const { rows } = list;
  const items = useMemo(() => (rows ?? []).map((row): Item => ({ row, columns })), [rows, columns]);
  return (
    <>
      <FullListPage<Item>
        {...asked.controls}
        // the hub counts the passkeys of the account without a bound (contracts/changes/LISTS-ADMIN.md)
        byHub={{ ...asked.controls.byHub, total: list.total, exact: true }}
        listId="settings.passkeys"
        title={t('passkeys.title')}
        back={{ to: '/settings', label: t('shell.page.account-title') }}
        {...(notice !== null && { intro: notice })}
        items={items}
        getKey={itemKey}
        Row={ColumnRow}
        rowAttributes={itemAttributes}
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
