// Every current user invitation of an organization, the list page `/o/:org/members/invites` of the page "Members"
// (06-web.md section 7.1), for admins: for whom it is, where it stands, when it expires, and its row menu, as on the
// members page (`invite-list.tsx`, `ColumnRow`). The hub filters and pages the list; further invitations come while the
// reader scrolls. The orders of the table's heads are orders of the whole list: while one is chosen, every invitation
// is read (`useWholeList`).
import '../../../core/i18n/lazy/lists';
import '../../../core/i18n/lazy/members';
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { canManage } from '../../../core/org/members';
import { type ColumnItem, ColumnRow, columnSorts } from '../../calm/ColumnRow';
import { FullListPage } from '../../calm/FullListPage';
import { asGiven, useWholeList } from '../../calm/orders';
import { useI18n } from '../../i18n';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { statusAttributes, type StatusEntry, statusKey, useInviteStatuses } from './invite-list';
import { InviteErrors } from './InviteErrors';
import { sameValue } from './lists';
import { PagedNotes } from './PagedNotes';
import { membersPath } from './paths';

type Item = ColumnItem<StatusEntry>;

const itemKey = (item: Item) => statusKey(item.row);
const itemText = (item: Item) => item.row.title;
const itemAttributes = (item: Item) => statusAttributes(item.row);

export function MemberInvitesScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  // the invitations are the admins', as on the members page
  const admin = state !== null && userId !== null && state.member(userId) !== null && canManage(state, userId);
  const { list, failed, entries, columns, dialog } = useInviteStatuses({
    org,
    state: admin ? state : null,
    version: 0,
    directory,
  });
  const items = useMemo(() => entries.map((row): Item => ({ row, columns })), [entries, columns]);
  const sorts = useMemo(
    () => [
      { id: 'newest', label: t('members.invites.sort.newest'), compare: asGiven },
      ...columnSorts(columns, locale),
    ],
    [t, columns, locale],
  );
  useWholeList(sorts, list.paging);
  if (!admin) {
    const closed = state === null ? 'members.loading' : 'members.not-found';
    return (
      <p className="p-4" data-testid={closed}>
        {t(closed)}
      </p>
    );
  }
  const none = list.rows === null ? 'lists.loading' : 'members.invites.empty';
  return (
    <>
      <FullListPage<Item>
        listId="members.invites"
        title={t('members.invites.title')}
        back={{ to: membersPath(org), label: t('members.title') }}
        {...((failed !== null || list.code !== null || list.truncated) && {
          intro: (
            <>
              <InviteErrors failed={failed} list={list} testId="members.invites" />
              <PagedNotes list={list} note="members.invites.truncated" testId="members.invites" />
            </>
          ),
        })}
        items={items}
        getKey={itemKey}
        Row={ColumnRow}
        same={sameValue}
        rowAttributes={itemAttributes}
        text={itemText}
        localSearch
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
        testId="members.invites-all"
      />
      {dialog}
    </>
  );
}
