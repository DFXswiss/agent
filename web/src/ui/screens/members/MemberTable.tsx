// The members of an organization as the pages of section 7.1 show them (06-web.md): the columns of a member - the
// name, the role, the accounts and access for an admin, the hub's counts of tasks, the workgroups with their access
// and the row menu -, the first ten members in the design's card table with the link to every one, and the note of a
// hub that cut its people. The list page `AllMembersScreen.tsx` lays the same columns out as its rows. The members
// come complete with the verified log, so the heads order all of them; the link names the hub's number of them
// (`useMemberTotal.ts`).
import '../../../core/i18n/lazy/members';
import '../../../core/i18n/lazy/names';
import { type ReactNode, useEffect, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import type { AccessOverview, MemberAccessInfo } from '../../../core/org/access';
import type { MemberRow } from '../../../core/org/members';
import type { Directory } from '../../../core/tasks/directory';
import type { PeopleCounts } from '../../../core/tasks/people';
import { Card } from '../../calm/Card';
import { Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { type Column, ResponsiveTable, ROW_HIT } from '../../calm/ResponsiveTable';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import { givenBy } from '../../names/names';
import { PeopleStatus } from '../tasks/Grouping';
import { accessColumns } from './AccessParts';

/** The dialog that is open, with what it acts on. */
export type Open =
  | { readonly kind: 'role'; readonly member: MemberRow }
  | { readonly kind: 'remove'; readonly member: MemberRow }
  | { readonly kind: 'ungrant'; readonly member: MemberRow; readonly wg: string }
  | { readonly kind: 'grant'; readonly member: MemberRow }
  | { readonly kind: 'name'; readonly member: MemberRow }
  | { readonly kind: 'leave' }
  | { readonly kind: 'add' }
  /** `info`: the member's figures when the dialog was opened, shown while the page no longer reads them (the member
   *  left the first ten rows). */
  | { readonly kind: 'access'; readonly member: MemberRow; readonly info: MemberAccessInfo };

/** A member's name as text: the own name, "<name> (provisional)", or "Name not known yet" (never an ID). */
export function memberName(
  t: (key: string, params?: Record<string, string>) => string,
  row: Pick<MemberRow, 'name' | 'nameSource'>,
): string {
  if (row.name === null) return t('names.person.unknown');
  return row.nameSource?.source === 'own' ? row.name : t('names.person.provisional', { name: row.name });
}

/** What the columns of a member need: the viewer's rights, the names, the counts and the actions. */
export interface MemberColumnProps {
  readonly admin: boolean;
  readonly directory: Directory;
  readonly onOpen: (open: Open) => void;
  /** The organization whose conversations "Write a message" opens while the hub has direct messages on (ADR-1050). */
  readonly messagesOrg?: string | null;
  /** The hub's open tasks and running agents per person; null: the columns are left out. */
  readonly people?: PeopleCounts | null;
  readonly onWrite?: (member: string) => void;
  /** The address of a member's tasks (the task list filtered by the person, `assignee`); absent: the name is no
   *  link. */
  readonly tasksOf?: (member: string) => string;
  /** The hub's accounts and access of the members (an admin's, ADR-1811); absent or null: no such column. */
  readonly access?: AccessOverview | null;
  /** The figures of every member are read (the list page): their column orders the rows. */
  readonly accessOrdered?: boolean;
}

export const memberKey = (row: MemberRow) => row.id;
export const memberAttributes = (row: MemberRow) => ({ 'data-testid': 'members.item', 'data-member': row.id });
const clipboardWrite = (text: string) => navigator.clipboard.writeText(text);

/** The columns of a member; stable while what they show stays the same. */
export function useMemberColumns(props: MemberColumnProps): readonly Column<MemberRow>[] {
  const { admin, directory, onOpen, messagesOrg = null, people = null, onWrite, tasksOf } = props;
  const { access = null, accessOrdered = false } = props;
  const { t, locale } = useI18n();
  return useMemo((): readonly Column<MemberRow>[] => {
    const wgName = (wg: string) => directory.workgroups.get(wg) ?? t('members.wg.unnamed');
    const accessText = (row: MemberRow) =>
      row.access
        .map(
          (access) =>
            `${wgName(access.wg)} ${access.inherited ? t('members.access.inherited') : t(`members.access.${access.access}`)}`,
        )
        .join(', ');
    // a member the hub's answer does not name has no open task - unless the hub cut its list (`complete` false, at
    // most `PEOPLE_MAX` people): then the figure is not known (null, shown as "–"), never a 0 that may be wrong
    const absent = (): number | null => (people?.complete === false ? null : 0);
    const count = (row: MemberRow, field: 'open' | 'active'): number | null =>
      people?.counts.get(row.id)?.[field] ?? absent();
    // the hub's waiting tasks per person (`by_work_state.waiting`, DFX-WORK-STATES) as it counts them; the column
    // follows the form of the hub's answer, so it stays when nobody has an open task
    const waitingCounted = people?.workStates === true;
    const waiting = (row: MemberRow): number | null => {
      const entry = people?.counts.get(row.id);
      return entry === undefined ? absent() : (entry.byWorkState?.waiting ?? 0);
    };
    // the figures in the reader's locale, "–" for one that is not known; an unknown one sorts below every number
    const shown = (value: number | null) => (value === null ? '–' : formatNumber(value, locale));
    const sortable = (value: number | null) => value ?? -1;
    const list: Column<MemberRow>[] = [
      {
        id: 'name',
        header: t('members.column.name'),
        kind: 'title',
        sortable: true,
        sortValue: (row) => memberName(t, row),
        cell: (row) => {
          const own = row.nameSource?.source === 'own';
          // who gave a provisional name, or what happens to a missing one: the name's tooltip, no second line
          const note =
            row.name === null
              ? t(admin ? 'names.person.unknown.hint.admin' : 'names.person.unknown.hint')
              : own
                ? null
                : givenBy(t, directory, row.id);
          return (
            <span className="inline-flex min-w-0 flex-wrap items-baseline gap-x-2">
              {tasksOf === undefined ? (
                <span
                  data-testid="members.item.name"
                  data-source={row.nameSource?.source ?? 'none'}
                  title={note ?? undefined}
                >
                  {memberName(t, row)}
                </span>
              ) : (
                <Link
                  className={ROW_HIT}
                  to={tasksOf(row.id)}
                  data-testid="members.item.name"
                  data-source={row.nameSource?.source ?? 'none'}
                  title={note ?? undefined}
                >
                  {memberName(t, row)}
                </Link>
              )}
              {row.isMe && <span className="text-sm font-normal text-gray-600">{t('members.me')}</span>}
            </span>
          );
        },
      },
      {
        id: 'role',
        header: t('members.column.role'),
        kind: 'status',
        sortable: true,
        sortValue: (row) => t(`members.role.${row.role}`),
        cell: (row) => (
          <span className="whitespace-nowrap text-sm" data-testid="members.item.role">
            {t(`members.role.${row.role}`)}
          </span>
        ),
      },
    ];
    // an admin's accounts and access (ADR-1811): the hub's figures of each person, right after the role
    if (access !== null) list.push(...accessColumns(t, access, accessOrdered));
    if (people !== null) {
      list.push(
        {
          id: 'open',
          header: t('members.column.open'),
          kind: 'num',
          sortable: true,
          sortValue: (row) => sortable(count(row, 'open')),
          cell: (row) => (
            <span data-testid="members.item.open">
              {shown(count(row, 'open'))}
              <span className="md:hidden"> {t('members.count.open')}</span>
            </span>
          ),
        },
        // the waiting tasks only from a hub that counts the task states per person
        ...(waitingCounted
          ? [
              {
                id: 'waiting',
                header: t('members.column.waiting'),
                kind: 'num' as const,
                sortable: true,
                sortValue: (row: MemberRow) => sortable(waiting(row)),
                cell: (row: MemberRow) => (
                  <span data-testid="members.item.waiting">
                    {shown(waiting(row))}
                    <span className="md:hidden"> {t('members.count.waiting')}</span>
                  </span>
                ),
              },
            ]
          : []),
        {
          id: 'running',
          header: t('members.column.running'),
          kind: 'num',
          sortable: true,
          sortValue: (row) => sortable(count(row, 'active')),
          cell: (row) => (
            <span data-testid="members.item.running">
              {shown(count(row, 'active'))}
              <span className="md:hidden"> {t('members.count.running')}</span>
            </span>
          ),
        },
      );
    }
    list.push(
      {
        id: 'workgroups',
        header: t('members.column.workgroups'),
        kind: 'extra',
        sortable: true,
        sortValue: accessText,
        cell: (row) => (
          <span className="text-sm text-gray-600" data-testid="members.item.access">
            {accessText(row)}
          </span>
        ),
      },
      {
        id: 'menu',
        header: t('members.column.actions'),
        kind: 'menu',
        cell: (row) => {
          const own = row.nameSource?.source === 'own';
          const manage = admin && !row.lastAdmin;
          const items: RowMenuItem[] = [];
          if (messagesOrg !== null && !row.isMe && onWrite !== undefined) {
            items.push({
              id: 'write',
              label: t('messages.write'),
              onSelect: () => onWrite(row.id),
              testId: 'members.item.write',
            });
          }
          if (admin && !own && !row.isMe) {
            items.push({
              id: 'name',
              label: row.name === null ? t('names.give.open') : t('names.give.change'),
              onSelect: () => onOpen({ kind: 'name', member: row }),
              testId: 'members.item.give-name',
            });
          }
          if (manage) {
            items.push({
              id: 'role',
              label: row.role === 'admin' ? t('members.role.to-member') : t('members.role.to-admin'),
              onSelect: () => onOpen({ kind: 'role', member: row }),
              testId: 'members.item.role-change',
            });
          }
          if (admin) {
            items.push({
              id: 'grant',
              label: t('members.grant.open'),
              onSelect: () => onOpen({ kind: 'grant', member: row }),
              testId: 'members.item.grant',
            });
          }
          // the person's accounts and access (ADR-1811), for an admin, when the hub sent the person
          const info = access?.members.get(row.id);
          if (info !== undefined) {
            items.push({
              id: 'access',
              label: t('members.accounts.show'),
              onSelect: () => onOpen({ kind: 'access', member: row, info }),
              testId: 'members.item.access-open',
            });
          }
          items.push({
            id: 'copy-id',
            label: t('calm.copy-id'),
            onSelect: () => void clipboardWrite(row.id).catch(() => undefined),
            testId: 'members.item.id',
          });
          if (admin) {
            for (const access of row.access) {
              if (access.isDefault || access.inherited) continue;
              items.push({
                id: `ungrant-${access.wg}`,
                label: t('members.ungrant.item', { wg: wgName(access.wg) }),
                onSelect: () => onOpen({ kind: 'ungrant', member: row, wg: access.wg }),
                danger: true,
                testId: 'members.item.ungrant',
              });
            }
          }
          if (admin && !row.isMe) {
            items.push({
              id: 'remove',
              label: t('members.remove.open'),
              onSelect: () => onOpen({ kind: 'remove', member: row }),
              danger: true,
              testId: 'members.item.remove',
            });
          }
          return <RowMenu name={memberName(t, row)} items={items} testId="members.item.menu" />;
        },
      },
    );
    return list;
  }, [t, locale, directory, admin, messagesOrg, people, onOpen, onWrite, tasksOf, access, accessOrdered]);
}

/** The note of a hub that cut its people, as the grouping by person of the task list says it. */
export function PeopleCut({ people }: { readonly people: PeopleCounts | null | undefined }) {
  return people == null || people.complete ? null : <PeopleStatus people={people} failed={false} />;
}

export interface MemberListProps extends MemberColumnProps {
  /** Every member; the table shows the first ten in the chosen order. */
  readonly rows: readonly MemberRow[];
  /** The tools of the card's head (the admin's "+", as the prototype puts it). */
  readonly tools?: ReactNode;
  /** The list page of every member. */
  readonly allTo: string;
  /** The hub's number of the members; null or absent while unknown. */
  readonly total?: number | null;
  /** Told the members the table shows, whenever they change: the page asks the hub for their figures alone. */
  readonly onShown?: (members: readonly string[]) => void;
}

/** The first ten members as the design's card table: sortable heads, the role as a word, the actions in the menu. */
export function MemberList({ rows, tools, allTo, total = null, onShown, ...shown }: MemberListProps) {
  const { t, locale } = useI18n();
  const columns = useMemberColumns(shown);
  const sorted = useTableSort(columns, rows, { locale });
  const ids = sorted.rows.slice(0, OVERVIEW_LIMIT).map(memberKey).join(',');
  useEffect(() => onShown?.(ids === '' ? [] : ids.split(',')), [ids, onShown]);
  return (
    <>
      <PeopleCut people={shown.people} />
      <Overview total={total} more={rows.length > OVERVIEW_LIMIT} allTo={allTo} testId="members.first">
        <Card title={t('members.title')} {...(tools !== undefined && { tools })} testId="members.list.card">
          <ResponsiveTable
            label={t('members.title')}
            columns={columns}
            rows={sorted.rows}
            getKey={memberKey}
            sort={sorted.sort}
            onSort={sorted.onSort}
            rowAttributes={memberAttributes}
            empty={t('members.empty')}
            testId="members.list"
          />
        </Card>
      </Overview>
    </>
  );
}
