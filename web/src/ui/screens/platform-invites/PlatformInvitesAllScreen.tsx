// Every platform invitation, the list page `/platform/invites/all` of the page "Platform invitations" (06-web.md
// section 7.4, right platform:inviter): newest first with the same facts and the same row menu as there
// (`invite-list.tsx`, `ColumnRow`), also oldest first or by state. The hub pages the list; further invitations come
// while the reader scrolls. The search covers what a row says: the ID of the invitation and its state.
import '../../../core/i18n/lazy/lists';
import '../../../core/i18n/lazy/platform-invites';
import { useCallback, useMemo } from 'react';
import type { PlatformInviteRow } from '../../../core/platform/invites';
import { type ColumnItem, ColumnRow, columnSorts } from '../../calm/ColumnRow';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { NotAvailable } from '../errors/pages';
import { sameValue } from '../members/lists';
import { useListSorts } from '../task/work/sorts';
import { inviteAttributes, inviteKey, PlatformInviteNotes, usePlatformInvites } from './invite-list';
import { PLATFORM_INVITES_PATH } from './paths';
import { useInviter } from './useInviter';

type Item = ColumnItem<PlatformInviteRow>;

const itemKey = (item: Item) => inviteKey(item.row);
const itemAttributes = (item: Item) => inviteAttributes(item.row);

export function PlatformInvitesAllScreen() {
  const { t, locale } = useI18n();
  const inviter = useInviter();
  const { list, rows, failed, columns } = usePlatformInvites(0, undefined, inviter === true);
  const items = useMemo(() => rows.map((row): Item => ({ row, columns })), [rows, columns]);
  const others = columnSorts(columns, locale);
  const sorts = useListSorts(items, itemKey, { given: 'newest', back: true, others }, list.paging);
  const text = useCallback(
    ({ row }: Item): string =>
      [
        row.invite_id,
        t(`platform-invites.state.${row.state}`),
        row.registered && row.used_at === null ? t('platform-invites.list.registered') : '',
      ].join(' '),
    [t],
  );
  if (inviter === null)
    return (
      <p className="p-4" data-testid="platform-invites.loading">
        {t('platform-invites.loading')}
      </p>
    );
  if (!inviter) return <NotAvailable testId="platform-invites.forbidden" />;
  const none = list.rows === null ? 'lists.loading' : 'platform-invites.list.empty';
  return (
    <FullListPage<Item>
      listId="platform-invites"
      title={t('platform-invites.list.title')}
      back={{ to: PLATFORM_INVITES_PATH, label: t('platform-invites.title') }}
      {...((failed !== null || list.code !== null || list.truncated) && {
        intro: <PlatformInviteNotes failed={failed} list={list} />,
      })}
      items={items}
      getKey={itemKey}
      Row={ColumnRow}
      same={sameValue}
      rowAttributes={itemAttributes}
      text={text}
      sorts={sorts}
      ready={list.rows !== null}
      empty={
        list.rows === null && list.code !== null ? null : (
          <p className="text-gray-600" data-testid={none}>
            {t(none)}
          </p>
        )
      }
      hasMore={list.paging.hasMore}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="platform-invites.all"
    />
  );
}
