// Tab "People" of a task (the DFX Work design, the prototype's `pages/task.js` `peopleTab`): the people who take part in
// the task, from what the page holds already - who created it (the signed author of its title, `useOwner`), its
// person (the ticket's assignee) and who started its sessions (each session's `triggered_by`, ADR-083) - one row per
// person with their name, their roles and the number of sessions their instructions started. The tab reads
// nothing of its own: the task row and its sessions are in the store (the task page loads them), the names come from
// the member directory (`usePeople`, "you" for oneself). The consumption per person is the tab "Costs" (rule E-61).
import { useMemo } from 'react';
import { formatNumber } from '../../../core/i18n';
import { taskAssignee } from '../../../core/tasks/tickets';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useOwner } from '../../screens/tasks/hooks';
import { useAppEnv } from '../../shell/context';
import { usePeople } from '../people';
import { selectTaskSessions } from '../sessions/SessionsTab';

/** The roles a person has in a task, in the order they are named. */
type Role = 'owner' | 'person' | 'starter';
const ROLES: readonly Role[] = ['owner', 'person', 'starter'];

/** One person of the task with their roles and the sessions their instructions started. */
export interface Participant {
  readonly user: string;
  readonly roles: ReadonlySet<Role>;
  readonly sessions: number;
}

/** The people of a task (module comment), the owner first, then the person, then the starters by their sessions. */
export function participants(
  owner: string | null,
  person: string | null,
  starters: readonly (string | null | undefined)[],
): Participant[] {
  const found = new Map<string, { roles: Set<Role>; sessions: number }>();
  const add = (user: string, role: Role) => {
    const known = found.get(user) ?? { roles: new Set<Role>(), sessions: 0 };
    known.roles.add(role);
    if (role === 'starter') known.sessions += 1;
    found.set(user, known);
  };
  if (owner !== null) add(owner, 'owner');
  if (person !== null) add(person, 'person');
  for (const user of starters) if (typeof user === 'string') add(user, 'starter');
  const rank = (entry: { roles: Set<Role> }) => ROLES.findIndex((role) => entry.roles.has(role));
  return [...found.entries()]
    .map(([user, entry]) => ({ user, roles: entry.roles, sessions: entry.sessions, rank: rank(entry) }))
    .sort((a, b) => a.rank - b.rank || b.sessions - a.sessions || (a.user < b.user ? -1 : 1))
    .map(({ user, roles, sessions }) => ({ user, roles, sessions }));
}

export function PeopleTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  // the tab is shown for a loaded task only (`TaskView`)
  const row = useStore((state) => state.tasks.tasks[taskId]!, app.store);
  const owner = useOwner(row);
  const own = useStore(
    useMemo(() => selectTaskSessions(taskId), [taskId]),
    app.store,
  );
  const { me, name } = usePeople(orgId);
  const rows = useMemo(
    () =>
      participants(
        owner,
        taskAssignee(row),
        Object.values(own.sessions).map((entry) => entry.row.triggered_by),
      ),
    [owner, row, own.sessions],
  );
  const shown = (user: string) => (user === me ? t('task.chat.author.you') : name(user));
  const columns: readonly Column<Participant>[] = [
    {
      id: 'name',
      header: t('task.people.col.name'),
      kind: 'title',
      cell: (item) => (
        <span className="font-semibold text-gray-900" data-testid="task.people.name">
          {shown(item.user)}
        </span>
      ),
    },
    {
      id: 'role',
      header: t('task.people.col.role'),
      kind: 'extra',
      cell: (item) => (
        <span className="font-normal" data-testid="task.people.role">
          {ROLES.filter((role) => item.roles.has(role))
            .map((role) => t(`task.people.role.${role}`))
            .join(', ')}
        </span>
      ),
    },
    {
      id: 'sessions',
      header: t('task.people.col.sessions'),
      kind: 'num',
      cell: (item) => <span data-testid="task.people.sessions">{formatNumber(item.sessions, locale)}</span>,
    },
  ];
  return (
    <ResponsiveTable
      label={t('task.people.label')}
      title={t('task.people.label')}
      count={formatNumber(rows.length, locale)}
      card
      columns={columns}
      rows={rows}
      getKey={(item) => item.user}
      limit={rows.length}
      capped
      rowAttributes={(item) => ({ 'data-testid': 'task.people.row', 'data-user': item.user })}
      empty={t('task.people.empty')}
      testId="task.people"
    />
  );
}
