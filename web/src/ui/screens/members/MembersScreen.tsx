// Members and rights (06-web.md section 7.1, route `/o/:org/members`, right org:member, edit: admin), in the DFX Work
// design: the page head with "Leave organization", the admin's "+" in the head of the members' card (the one dialog that invites by link or adds an
// existing account, `AddMember`), the members as the design's card table with sortable heads, the invitations below.
// The list comes from the verified log (names: the member's own `member.profile`, else a provisional name an admin
// gave – who gave it is the name's tooltip –, else "Name not known yet"; the ID only on request, ADR-073: "Copy ID" of
// the row menu). The role is a plain word; the workgroups and their access a quiet line ("reads as admin" for an access
// an admin has only by its role, ADR-058). The prototype's columns "Open tasks", "Waiting" and "Running agents" are the
// hub's counts by responsible person as it sends them (`usePeopleCounts`, only while the hub has `work_management` on):
// `open`, `by_work_state.waiting` and `active`, nothing added up; "Waiting" only from a hub that counts the task states
// per person (DFX-WORK-STATES, the answer's form), in the reader's locale; a member the answer does not name has 0, or
// "–" when the hub cut its list of people (`complete` false, said above the card). Every change - enter or change a provisional name, change the role (not for the last
// admin), grant workgroup access (optionally with history), remove an explicit access, remove the member - is an item of the row
// menu and runs through the confirmation dialog ("Saving …", `submitBatch`). Every member can leave (not the last
// admin). Controls the user's verified rights do not allow are not rendered (section 1.2). The rows are windowed
// (ADR-086 section 1: at most `MEMBER_MAX_ROWS` rendered, `useRowWindow`). An admin also sees the accounts and access
// of the members (ADR-1811, `AccessParts.tsx`): the summary "Konten und Zugänge" above the member card, the hub's
// figures of each person's permanent access and sessions as one column of the same table and each person's details in a
// read-only dialog from its row menu's "Show access"; a member who is no admin sees none of it and the page asks the hub for none of it.
import '../../../core/i18n/lazy/members';
import { type ReactNode, useCallback, useId, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ASSIGNEE } from '../tasks/listAddress';
import { directMessagesOn, workManagementOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { APP_START } from '../login/StartRedirect';
import { type Planner, submitBatch, type SubmitProgress } from '../../../core/org/batch';
import { formatAccountCode } from '../../../core/crypto/identity';
import {
  type Access,
  canManage,
  grantable,
  grantPlan,
  leavePlan,
  type MemberRow,
  memberRows,
  removePlan,
  rolePlan,
  ungrantPlan,
} from '../../../core/org/members';
import type { PeopleCounts } from '../../../core/tasks/people';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { usePeopleCounts } from '../tasks/usePeopleCounts';
import { PeopleStatus } from '../tasks/Grouping';
import { formatNumber } from '../../../core/i18n';
import { ActionDialog, BUTTON, FIELD, ICON_BUTTON, LABEL, PlusIcon } from './ActionDialog';
import { AddMember } from './AddMember';
import type { Admitted } from './AdmitSection';
import { InviteStatuses } from './InviteSection';
import { NameDialog } from './NameDialog';
import { givenBy } from '../../names/names';
import { conversationPath } from '../messages/paths';
import { PAGE, useRowWindow } from './lists';
import { WindowMoves } from './WindowMoves';
import { Card } from '../../calm/Card';
import { CLOCK_MS } from '../../calm/TimeLabel';
import { useNow } from '../../countdown/useNow';
import type { AccessOverview } from '../../../core/org/access';
import { AccessDialog, AccessSummary, accessColumns, useAccess } from './AccessParts';
import { Page, PageHead } from '../../calm/Page';
import { type Column, ResponsiveTable, ROW_HIT } from '../../calm/ResponsiveTable';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { useTableSort } from '../../calm/useTableSort';
import '../../../core/i18n/lazy/names';

/** The dialog that is open, with what it acts on. */
export type Open =
  | { readonly kind: 'role'; readonly member: MemberRow }
  | { readonly kind: 'remove'; readonly member: MemberRow }
  | { readonly kind: 'ungrant'; readonly member: MemberRow; readonly wg: string }
  | { readonly kind: 'grant'; readonly member: MemberRow }
  | { readonly kind: 'name'; readonly member: MemberRow }
  | { readonly kind: 'leave' }
  | { readonly kind: 'add' }
  | { readonly kind: 'access'; readonly member: MemberRow };

/** A member's name as text: the own name, "<name> (provisional)", or "Name not known yet" (never an ID). */
export function memberName(
  t: (key: string, params?: Record<string, string>) => string,
  row: Pick<MemberRow, 'name' | 'nameSource'>,
): string {
  if (row.name === null) return t('names.person.unknown');
  return row.nameSource?.source === 'own' ? row.name : t('names.person.provisional', { name: row.name });
}

interface GrantDialogProps {
  readonly org: string;
  readonly member: MemberRow;
  readonly state: OrgState;
  readonly directory: Directory;
  readonly onClose: () => void;
}

function GrantDialog({ member, state, directory, onClose, org }: GrantDialogProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const choices = grantable(state, member.id);
  const [wg, setWg] = useState(choices[0]?.wg ?? '');
  const [access, setAccess] = useState<Access>('read');
  const [history, setHistory] = useState(false);
  return (
    <ActionDialog
      title={t('members.grant.title', { name: memberName(t, member) })}
      testId="members.grant"
      confirmLabel={t('members.grant.confirm')}
      ready={wg !== ''}
      run={(progress) => submitBatch(app.tasks, org, grantPlan(member.id, wg, access, history), progress)}
      onDone={onClose}
      onClose={onClose}
    >
      {choices.length === 0 ? (
        <p data-testid="members.grant.none">{t('members.grant.none')}</p>
      ) : (
        <div className="flex flex-col gap-4">
          <div className={LABEL}>
            <label htmlFor={id}>{t('members.grant.workgroup')}</label>
            <PickerSelect
              id={id}
              className={FIELD}
              options={choices.map((choice) => ({
                value: choice.wg,
                label: directory.workgroups.get(choice.wg) ?? t('members.wg.unnamed'),
              }))}
              value={wg}
              onChange={setWg}
              testId="members.grant.wg"
            />
          </div>
          <label className={LABEL}>
            {t('members.grant.access')}
            <select
              className={FIELD}
              value={access}
              onChange={(event) => setAccess(event.target.value as Access)}
              data-testid="members.grant.access"
            >
              <option value="read">{t('members.access.read')}</option>
              <option value="write">{t('members.access.write')}</option>
            </select>
          </label>
          <label className="flex min-h-11 items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={history}
              onChange={(event) => setHistory(event.target.checked)}
              data-testid="members.grant.history"
            />
            <span>{t('members.grant.history')}</span>
          </label>
        </div>
      )}
    </ActionDialog>
  );
}

/** The most member rows rendered: a list of heavy rows sets its window from their weight, below the 200 of a plain table
 *  (ADR-086 section 1, "Weight, not only rows"), so the members page stays within the page budget of 6 000 elements
 *  (KOR-35) also for an org with many workgroups. */
export const MEMBER_MAX_ROWS = 2 * PAGE;

/** What the member table needs besides the rows: the viewer's rights, the names, the counts and the actions. */
export interface MemberTableProps {
  readonly rows: readonly MemberRow[];
  readonly admin: boolean;
  readonly directory: Directory;
  readonly onOpen: (open: Open) => void;
  /** The organization whose conversations "Write a message" opens while the hub has direct messages on (ADR-1050). */
  readonly messagesOrg?: string | null;
  /** The hub's open tasks and running agents per person; null: the columns are left out. */
  readonly people?: PeopleCounts | null;
  readonly onWrite?: (member: string) => void;
  /** The address of a member's tasks (the task list filtered by the person, `assignee`); absent: the name is no link. */
  readonly tasksOf?: (member: string) => string;
  /** The tools of the card's head (the admin's "+", as the prototype puts it). */
  readonly tools?: ReactNode;
  /** The hub's accounts and access of the members (an admin's, ADR-1811); absent or null: no such column. */
  readonly access?: AccessOverview | null;
}

const memberKey = (row: MemberRow) => row.id;
const memberAttributes = (row: MemberRow) => ({ 'data-testid': 'members.item', 'data-member': row.id });
const clipboardWrite = (text: string) => navigator.clipboard.writeText(text);

/** The members as the design's card table: sortable heads, the role as a word, the actions in the row menu. */
export function MemberList(props: MemberTableProps) {
  const { rows, admin, directory, onOpen, messagesOrg = null, people = null, onWrite, tasksOf } = props;
  const { access = null } = props;
  const { t, locale } = useI18n();
  const columns = useMemo((): readonly Column<MemberRow>[] => {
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
    if (access !== null) list.push(...accessColumns(t, access));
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
          if (access?.members.has(row.id) === true) {
            items.push({
              id: 'access',
              label: t('members.accounts.show'),
              onSelect: () => onOpen({ kind: 'access', member: row }),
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
  }, [t, locale, directory, admin, messagesOrg, people, onOpen, onWrite, tasksOf, access]);
  const sorted = useTableSort(columns, rows, { locale });
  const window = useRowWindow(sorted.rows, MEMBER_MAX_ROWS);
  return (
    <>
      {/* a hub that cut its people says so, as the grouping by person of the task list does */}
      {people !== null && !people.complete && <PeopleStatus people={people} failed={false} />}
      <Card
        title={t('members.title')}
        count={rows.length}
        {...(props.tools !== undefined && { tools: props.tools })}
        testId="members.list.card"
      >
        <ResponsiveTable
          label={t('members.title')}
          columns={columns}
          rows={window.rows}
          limit={window.rows.length}
          getKey={memberKey}
          sort={sorted.sort}
          onSort={sorted.onSort}
          rowAttributes={memberAttributes}
          empty={t('members.empty')}
          listId="members"
          testId="members.list"
        />
      </Card>
      <WindowMoves window={window} above="members.list.above" below="members.list.more" testId="members.list" />
    </>
  );
}

export function MembersScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const navigate = useNavigate();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const messages = useStore(directMessagesOn, app.store);
  const counted = useStore(workManagementOn, app.store);
  const [open, setOpen] = useState<Open | null>(null);
  const [version, setVersion] = useState(0);
  const [admitted, setAdmitted] = useState<Admitted | null>(null);
  // rebuilt only when the verified log, the user or the names change, not on every render
  const rows = useMemo(
    () => (state === null || userId === null ? [] : memberRows(state, userId, directory)),
    [state, userId, directory],
  );
  const wgs = useMemo(() => (state === null ? [] : [...state.workgroups.keys()].sort()), [state]);
  const orgs = useMemo(() => [org], [org]);
  const none = useMemo((): readonly string[] => [], []);
  const people = usePeopleCounts(counted && state !== null, orgs, null, none, wgs, none);
  // a member's name opens the task list filtered by the person (the list's `assignee`)
  const tasksOf = useCallback(
    (member: string) => `/o/${encodeURIComponent(org)}/tasks/all?${ASSIGNEE}=${encodeURIComponent(member)}`,
    [org],
  );
  // the accounts and access of the members, for an admin only (ADR-1811): read again whenever the log changes
  const isAdmin = state !== null && userId !== null && state.member(userId) !== null && canManage(state, userId);
  const access = useAccess(org, isAdmin, state);
  const now = useNow(isAdmin, CLOCK_MS);
  if (state === null) {
    return (
      <p className="p-4" data-testid="members.loading">
        {t('members.loading')}
      </p>
    );
  }
  if (userId === null || state.member(userId) === null) {
    return (
      <p className="p-4" data-testid="members.not-found">
        {t('members.not-found')}
      </p>
    );
  }
  const admin = canManage(state, userId);
  const me = rows.find((row) => row.isMe)!;
  const close = () => setOpen(null);
  const run = (planner: Planner) => (progress: (step: SubmitProgress) => void) =>
    submitBatch(app.tasks, org, planner, progress);
  // the prototype's page: "Leave organization" in the page head, the admin's "+" in the head of the members' card
  const tools = !me.lastAdmin ? (
    <button type="button" className={BUTTON} onClick={() => setOpen({ kind: 'leave' })} data-testid="members.leave">
      {t('members.leave.open')}
    </button>
  ) : undefined;
  const cardTools = (
    <>
      {admin && (
        <button
          type="button"
          className={ICON_BUTTON}
          aria-label={t('members.invite.open')}
          aria-haspopup="dialog"
          title={t('members.invite.open')}
          onClick={() => {
            setAdmitted(null);
            setOpen({ kind: 'add' });
          }}
          data-testid="members.invite.open"
        >
          <PlusIcon />
        </button>
      )}
    </>
  );
  return (
    <Page
      head={<PageHead title={t('members.title')} {...(tools !== undefined && { tools })} />}
      testId="members.screen"
    >
      {admitted !== null && (
        <p role="status" className="text-sm" data-testid="members.admit.done">
          {t('members.admit.done', { name: admitted.name, code: formatAccountCode(admitted.identity.accountCode) })}
          {!admitted.named && ` ${t('members.admit.unnamed')}`}
        </p>
      )}
      {admin && <AccessSummary org={org} read={access} now={now} />}
      {/* while the hub counts the tasks per person (KEPT-COUNTS) the columns stay out and the page says so calmly */}
      {counted && people.counting !== undefined && <PeopleStatus people={null} failed={false} counting />}
      <MemberList
        rows={rows}
        admin={admin}
        access={admin ? access.value : null}
        directory={directory}
        onOpen={setOpen}
        messagesOrg={messages ? org : null}
        people={counted ? people.people : null}
        onWrite={(member) => navigate(conversationPath(org, member))}
        tasksOf={tasksOf}
        tools={cardTools}
      />
      {admin && <InviteStatuses org={org} state={state} version={version} directory={directory} />}
      {open?.kind === 'add' && (
        <AddMember
          org={org}
          state={state}
          directory={directory}
          onInvited={() => setVersion((v) => v + 1)}
          onAdmitted={(result) => {
            setAdmitted(result);
            close();
          }}
          onClose={close}
        />
      )}
      {open?.kind === 'role' && (
        <ActionDialog
          title={t('members.role.title', { name: memberName(t, open.member) })}
          testId="members.role"
          confirmLabel={open.member.role === 'admin' ? t('members.role.to-member') : t('members.role.to-admin')}
          run={run(rolePlan(open.member.id, open.member.role === 'admin' ? 'member' : 'admin'))}
          onDone={close}
          onClose={close}
        >
          {open.member.role === 'admin' && <p data-testid="members.role.demote">{t('members.role.demote')}</p>}
        </ActionDialog>
      )}
      {open?.kind === 'remove' && (
        <ActionDialog
          title={t('members.remove.title', { name: memberName(t, open.member) })}
          testId="members.remove"
          confirmLabel={t('members.remove.confirm')}
          danger
          run={run(removePlan(open.member.id))}
          onDone={close}
          onClose={close}
        >
          <p>{t('members.remove.body')}</p>
        </ActionDialog>
      )}
      {open?.kind === 'ungrant' && (
        <ActionDialog
          title={t('members.ungrant.title', {
            name: memberName(t, open.member),
            wg: directory.workgroups.get(open.wg) ?? t('members.wg.unnamed'),
          })}
          testId="members.ungrant"
          confirmLabel={t('members.ungrant.confirm')}
          danger
          run={run(ungrantPlan(open.member.id, open.wg))}
          onDone={close}
          onClose={close}
        >
          <p>{open.member.role === 'admin' ? t('members.ungrant.admin-body') : t('members.remove.body')}</p>
        </ActionDialog>
      )}
      {open?.kind === 'name' && (
        <NameDialog org={org} subject={open.member.id} current={open.member.name ?? ''} onClose={close} />
      )}
      {open?.kind === 'grant' && (
        <GrantDialog org={org} member={open.member} state={state} directory={directory} onClose={close} />
      )}
      {open?.kind === 'access' && access.value?.members.get(open.member.id) !== undefined && (
        <AccessDialog
          info={access.value.members.get(open.member.id)!}
          name={memberName(t, open.member)}
          now={now}
          onClose={close}
        />
      )}
      {open?.kind === 'leave' && (
        <ActionDialog
          title={t('members.leave.title')}
          testId="members.leave-dialog"
          confirmLabel={t('members.leave.confirm')}
          danger
          run={run(leavePlan())}
          onDone={() => {
            close();
            void app.loadMe().finally(() => navigate(APP_START));
          }}
          onClose={close}
        >
          <p>{t('members.leave.body')}</p>
        </ActionDialog>
      )}
    </Page>
  );
}
