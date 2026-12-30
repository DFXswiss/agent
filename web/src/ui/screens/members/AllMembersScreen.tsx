// Every member of an organization, the list page `/o/:org/members/all` of the page "Members" (06-web.md section 7.1):
// the admins first, then by name, or by a column of the member table, each with the same facts and the same row menu as
// there (`MemberTable.tsx`, `ColumnRow`). The members come complete with the verified log, so the search and the order
// cover all of them; the search text is a name and stays in the page.
import '../../../core/i18n/lazy/members';
import { useCallback, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { loadEveryAccess } from '../../../core/org/access-all';
import type { MemberRow } from '../../../core/org/members';
import { type ColumnItem, ColumnRow, columnSorts } from '../../calm/ColumnRow';
import { FullListPage } from '../../calm/FullListPage';
import { ListFailed } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import { PeopleStatus } from '../tasks/Grouping';
import { PAGE, sameValue } from './lists';
import { MemberDialogs, MembersClosed, useMemberOrg } from './member-org';
import { memberAttributes, memberKey, memberName, PeopleCut, useMemberColumns } from './MemberTable';
import { membersPath } from './paths';

/** The most member rows rendered: a list of heavy rows sets its window from their weight, below the 200 of a plain list
 *  (ADR-086 section 1, "Weight, not only rows"), so the page stays within the page budget of 6 000 elements (KOR-35)
 *  also for an org with many workgroups. */
export const MEMBER_MAX_ROWS = 2 * PAGE;

type Item = ColumnItem<MemberRow>;

const itemKey = (item: Item) => memberKey(item.row);
const itemAttributes = (item: Item) => memberAttributes(item.row);

export function AllMembersScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const view = useMemberOrg(org, loadEveryAccess);
  const { rows, counting } = view;
  const { people } = view.columns;
  const columns = useMemberColumns(view.columns);
  const items = useMemo(() => rows.map((row): Item => ({ row, columns })), [rows, columns]);
  const sorts = useMemo(
    () => [{ id: 'role-name', label: t('members.sort.admins'), compare: () => 0 }, ...columnSorts(columns, locale)],
    [t, columns, locale],
  );
  const text = useCallback(({ row }: Item) => memberName(t, row), [t]);
  if (view.state === null || !view.member) return <MembersClosed view={view} />;
  const cut = people != null && !people.complete;
  const { access } = view;
  const accessCut = access.value?.truncated === true;
  // `not_found` is the hub's answer to a reader who is no admin: no failure, as in the summary (`AccessSummary`)
  const accessError = access.error === 'not_found' ? null : access.error;
  return (
    <>
      <FullListPage<Item>
        listId="members"
        title={t('members.title')}
        back={{ to: membersPath(org), label: t('members.title') }}
        {...((counting || cut || accessCut || accessError !== null) && {
          intro: (
            <>
              {counting && <PeopleStatus people={null} failed={false} counting />}
              <PeopleCut people={people} />
              <ListFailed
                code={accessError}
                reload={access.reload}
                testId="members.accounts.failed"
                failed="members.accounts.failed"
              />
              {accessCut && (
                <p className="text-sm text-gray-600" data-testid="members.accounts.truncated">
                  {t('members.accounts.truncated')}
                </p>
              )}
            </>
          ),
        })}
        items={items}
        getKey={itemKey}
        Row={ColumnRow}
        same={sameValue}
        rowAttributes={itemAttributes}
        text={text}
        localSearch
        sorts={sorts}
        maxRows={MEMBER_MAX_ROWS}
        empty={<p className="text-gray-600">{t('members.empty')}</p>}
        testId="members.all"
      />
      <MemberDialogs view={view} />
    </>
  );
}
