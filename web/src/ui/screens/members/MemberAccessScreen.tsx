// Every passkey, connected agent or valid browser session of one member, the list page
// `/o/:org/members/:member/access/:kind` (`kind`: `passkey`, `agent` or `session`) behind the member's dialog on the
// page "Members" (06-web.md section 7.1, ADR-1811), for admins: the passkeys and agents in the order of their number,
// the sessions newest first, or by the hub the other way round (`useHubView`), read page by page as the list is
// scrolled, with the same cells as the dialog's table (`AccessEntries.tsx`, `ColumnRow`). The hub names no more of an
// entry than its number and, to its owner alone, its times: there is nothing to search and no order by a time.
import '../../../core/i18n/lazy/members';
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { type AccessEntry, ENTRY_KINDS } from '../../../core/org/access';
import { canManage } from '../../../core/org/members';
import { NEWEST, OLDEST } from '../../../core/lists/view';
import { LIMIT } from '../../../core/org/pages';
import { type ColumnItem, ColumnRow } from '../../calm/ColumnRow';
import { FullListPage } from '../../calm/FullListPage';
import { CLOCK_MS } from '../../calm/TimeLabel';
import { useHubView } from '../../calm/useHubView';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { NotAvailable } from '../errors/pages';
import { personName } from '../../names/names';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { EntriesState, entryAttributes, entryKey, useEntries, useEntryColumns } from './AccessEntries';
import { sameValue } from './lists';
import { membersPath } from './paths';

type Item = ColumnItem<AccessEntry>;

const itemKey = (item: Item) => entryKey(item.row);
const itemAttributes = (item: Item) => entryAttributes(item.row);

export function MemberAccessScreen() {
  const {
    org,
    member,
    kind: named,
  } = useParams() as {
    readonly org: string;
    readonly member: string;
    readonly kind: string;
  };
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  // the access is the admins', as on the members page
  const admin = state !== null && userId !== null && state.member(userId) !== null && canManage(state, userId);
  const kind = ENTRY_KINDS.find((known) => known === named) ?? null;
  const now = useNow(admin, CLOCK_MS);
  // the order of the kind without a choice, as the dialog shows its first ten
  const asked = useHubView<Item>(false, undefined, kind === 'session' ? NEWEST : OLDEST);
  const { list, state: read } = useEntries(org, member, kind ?? 'passkey', LIMIT, admin && kind !== null, asked);
  const columns = useEntryColumns(kind ?? 'passkey', now);
  const { rows } = list;
  const items = useMemo(() => (rows ?? []).map((row): Item => ({ row, columns })), [rows, columns]);
  if (state === null)
    return (
      <p className="p-4" data-testid="members.loading">
        {t('members.loading')}
      </p>
    );
  if (!admin || kind === null) return <NotAvailable testId="members.access-list.not-available" />;
  return (
    <FullListPage<Item>
      {...asked.controls}
      // the hub counts the access of one account without a bound (03-api.md section 4.3)
      byHub={{ ...asked.controls.byHub, total: list.total, exact: true }}
      listId="members.access"
      title={t(`members.accounts.all.${kind}`, { name: personName(t, directory, member) })}
      back={{ to: membersPath(org), label: t('members.title') }}
      {...(rows !== null && list.code !== null && { intro: <EntriesState state={read} /> })}
      items={items}
      getKey={itemKey}
      Row={ColumnRow}
      same={sameValue}
      rowAttributes={itemAttributes}
      ready={rows !== null}
      empty={
        rows === null ? (
          <EntriesState state={read} />
        ) : (
          <p className="text-gray-600" data-testid="members.access-list.none">
            {t(kind === 'session' ? 'members.accounts.no-sessions' : 'members.accounts.no-access')}
          </p>
        )
      }
      hasMore={list.paging.hasMore}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="members.access-list"
    />
  );
}
