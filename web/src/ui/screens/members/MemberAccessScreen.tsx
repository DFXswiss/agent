// Every passkey, connected agent or valid browser session of one member, the list page
// `/o/:org/members/:member/access/:kind` (`kind`: `passkey`, `agent` or `session`) behind the member's dialog on the
// page "Members" (06-web.md section 7.1, ADR-1811), for admins: the passkeys and agents in the order of their number,
// the sessions newest first, read page by page as the list is scrolled, with the same cells as the dialog's table
// (`AccessEntries.tsx`, `ColumnRow`). The search covers the words of a row (its number and the line below it); the
// orders are the hub's, its reverse and, where the hub gives the times of the member, by last use.
import '../../../core/i18n/lazy/members';
import { useCallback, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { type AccessEntry, ENTRY_KINDS, type EntryKind } from '../../../core/org/access';
import { canManage } from '../../../core/org/members';
import { LIMIT } from '../../../core/org/pages';
import { parseTime } from '../../../core/encoding/time';
import { type ColumnItem, ColumnRow } from '../../calm/ColumnRow';
import { FullListPage } from '../../calm/FullListPage';
import { byLatest } from '../../calm/orders';
import { CLOCK_MS } from '../../calm/TimeLabel';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { NotAvailable } from '../errors/pages';
import { personName } from '../../names/names';
import { type ListOrders, useListSorts } from '../task/work/sorts';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { EntriesState, entryAttributes, entryKey, useEntries, useEntryColumns, useEntryWords } from './AccessEntries';
import { sameValue } from './lists';
import { membersPath } from './paths';

type Item = ColumnItem<AccessEntry>;

const itemKey = (item: Item) => entryKey(item.row);
const itemAttributes = (item: Item) => entryAttributes(item.row);
const usedAt = ({ row }: Item): number | null =>
  row.kind === 'session' || row.lastUsedAt === null ? null : parseTime(row.lastUsedAt);

/** The orders of a list of `kind`; no last use orders sessions, nor a member whose times the hub withheld. */
function useAccessOrders(kind: EntryKind, rows: readonly AccessEntry[] | null): ListOrders<Item> {
  const { t } = useI18n();
  if (kind === 'session') return { given: 'newest', back: true };
  return {
    given: { label: t('members.accounts.sort.number') },
    back: { label: t('members.accounts.sort.number-desc') },
    ...(rows?.some((row) => row.withheld) !== true && {
      others: [{ id: 'used', label: t('calm.list.sort.used'), compare: byLatest(usedAt) }],
    }),
  };
}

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
  const { list, state: read } = useEntries(org, member, kind ?? 'passkey', LIMIT, admin && kind !== null);
  const columns = useEntryColumns(kind ?? 'passkey', now);
  const { rows } = list;
  const items = useMemo(() => (rows ?? []).map((row): Item => ({ row, columns })), [rows, columns]);
  const sorts = useListSorts(items, itemKey, useAccessOrders(kind ?? 'passkey', rows), list.paging);
  const { label, sub } = useEntryWords();
  const text = useCallback(({ row }: Item) => `${label(row)} ${sub(row)}`, [label, sub]);
  if (state === null)
    return (
      <p className="p-4" data-testid="members.loading">
        {t('members.loading')}
      </p>
    );
  if (!admin || kind === null) return <NotAvailable testId="members.access-list.not-available" />;
  return (
    <FullListPage<Item>
      listId="members.access"
      title={t(`members.accounts.all.${kind}`, { name: personName(t, directory, member) })}
      back={{ to: membersPath(org), label: t('members.title') }}
      {...(rows !== null && list.code !== null && { intro: <EntriesState state={read} /> })}
      items={items}
      getKey={itemKey}
      Row={ColumnRow}
      same={sameValue}
      rowAttributes={itemAttributes}
      text={text}
      sorts={sorts}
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
