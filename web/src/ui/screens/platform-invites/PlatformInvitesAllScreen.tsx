// Every platform invitation, the list page `/platform/invites/all` of the page "Platform invitations" (06-web.md
// section 7.4, right platform:inviter): newest first with the same facts and the same row menu as there
// (`invite-list.tsx`, `ColumnRow`). The hub pages the list, turns its order round and searches it by the ID
// (`useHubView`); further invitations come while the reader scrolls.
import '../../../core/i18n/lazy/lists';
import '../../../core/i18n/lazy/platform-invites';
import { useMemo } from 'react';
import type { PlatformInviteRow } from '../../../core/platform/invites';
import { type ColumnItem, ColumnRow } from '../../calm/ColumnRow';
import { FullListPage } from '../../calm/FullListPage';
import { useHubView } from '../../calm/useHubView';
import { useI18n } from '../../i18n';
import { NotAvailable } from '../errors/pages';
import { sameValue } from '../members/lists';
import { inviteAttributes, inviteKey, PlatformInviteNotes, usePlatformInvites } from './invite-list';
import { PLATFORM_INVITES_PATH } from './paths';
import { useInviter } from './useInviter';

/** The most invitations in the window (one that has the focus stays beside it). A row is heavy (its ID with the copy
 *  control, its state, its time, its menu: about 29 elements), so the list sets its window from that weight, below the
 *  200 of a table (ADR-086 section 1, "Weight, not only rows"; 06-web.md: heavy rows fewer): 200 rows measured 6 001
 *  elements, over the page budget of 6 000 (KOR-35). With the 200 of a table it held 175 or 200 rows after a few moves,
 *  depending on when its end came into view. */
export const INVITES_MAX_ROWS = 100;

type Item = ColumnItem<PlatformInviteRow>;

const itemKey = (item: Item) => inviteKey(item.row);
const itemAttributes = (item: Item) => inviteAttributes(item.row);

export function PlatformInvitesAllScreen() {
  const { t } = useI18n();
  const inviter = useInviter();
  const asked = useHubView<Item>(true);
  const { list, rows, failed, columns } = usePlatformInvites(0, undefined, inviter === true, asked);
  const items = useMemo(() => rows.map((row): Item => ({ row, columns })), [rows, columns]);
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
      {...asked.controls}
      searchLabel={t('platform-invites.list.search')}
      searchPlaceholder={t('platform-invites.list.search')}
      byHub={{ ...asked.controls.byHub, total: list.total }}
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
      maxRows={INVITES_MAX_ROWS}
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
