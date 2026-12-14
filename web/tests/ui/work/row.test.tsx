// U-WEB-work-row (ADR-906 section 10, "the ticket parts of the row and the card", section 12, invariant 11; WM-06): the
// existing row and board card of a task show, while work management is on, the key before the title and the ticket
// parts beside the agent's status mark - the handle once, not twice - and exactly what they showed before while it is
// off or the hub is older.
import { act, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { putReaders } from '../../../src/core/store/slices/readers';
import { putListReaders } from '../../../src/core/work/reader';
import { TaskBoardCard, TaskItem, type TaskItemData } from '../../../src/ui/screens/tasks/TaskItem';
import { taskRow } from '../../core/tasks/world';
import { names, putSealed, TOPIC } from '../../core/work/fixtures';
import { mountWork, workWorld, type WorkWorld } from './world';

function item(t: WorkWorld, overrides: Record<string, unknown> = {}): TaskItemData {
  const row = taskRow(t, {
    task_id: 'row',
    number: 42,
    status: 'inProgress',
    urgency: 'high',
    assignee_id: 'user-a',
    issue_type: 'bug',
    key: { topic_id: TOPIC, number: 12 },
    ...overrides,
  });
  return {
    org: t.org,
    row,
    title: { status: 'verified', text: 'Fix the login' },
    owner: 'Ada',
    workgroup: 'Team',
    now: Date.parse('2026-12-14T00:00:00.000Z'),
    attention: undefined,
    assignee: 'Ada Lovelace',
    topic: 'Payments',
  };
}

function rowHtml(t: WorkWorld, data: TaskItemData) {
  const view = mountWork(
    t,
    <ul>
      <li data-testid="the-row">
        <TaskItem item={data} />
      </li>
    </ul>,
  );
  // the IDs of the world and of React's `useId` differ from mount to mount
  const html = screen
    .getByTestId('the-row')
    .innerHTML.replaceAll(t.org, 'ORG')
    .replaceAll(t.wg, 'WG')
    .replace(/:r\w+:/g, ':id:');
  view.unmount();
  return html;
}

describe('the row of a task', () => {
  it('is exactly as before while the switch is off and on a hub without it', async () => {
    const off = await workWorld(false);
    const older = await workWorld(null);
    const data = item(off);
    const html = rowHtml(off, data);
    expect(rowHtml(older, item(older))).toBe(html);
    mountWork(off, <TaskItem item={data} />);
    // the ticket fields of ADR-107 in words, the handle once, nothing of work management
    expect(screen.getByTestId('tasks.row.status')).toHaveTextContent('Ticket: Begun');
    expect(screen.getByTestId('tasks.row.urgency')).toHaveTextContent('Urgency: High');
    expect(screen.getByTestId('tasks.row.person')).toHaveTextContent('Person: Ada Lovelace');
    expect(screen.getByTestId('tasks.row.agent.handle')).toHaveTextContent('#42');
    expect(screen.queryByTestId('tasks.row.key')).toBeNull();
    expect(screen.queryByTestId('tasks.row.ticket.type')).toBeNull();
    expect(off.client.calls).toHaveLength(0);
  });

  it('shows the key before the title and the ticket parts while it is on', async () => {
    const t = await workWorld();
    putSealed(t.store, t.org, names(t.org));
    putReaders(t.store, [{ task_id: 'row', children: { total: 3, todo: 1, inProgress: 1, completed: 1 } }]);
    mountWork(t, <TaskItem item={item(t)} />);
    expect(screen.getByTestId('tasks.row.title')).toHaveTextContent('SEC-12 Fix the login');
    const ticket = screen.getByTestId('tasks.row.ticket');
    expect(within(ticket).getByRole('img', { name: 'Type: Bug' })).toBeInTheDocument();
    expect(within(ticket).getByRole('img', { name: 'Priority: High' })).toBeInTheDocument();
    expect(within(ticket).getByTestId('tasks.row.ticket.status')).toHaveTextContent('Status: Begun');
    expect(within(ticket).getByTestId('tasks.row.ticket.person')).toHaveTextContent('Person: Ada Lovelace');
    expect(within(ticket).getByTestId('tasks.row.topic')).toHaveTextContent('Payments');
    expect(within(ticket).getByTestId('tasks.row.ticket.progress')).toHaveTextContent('1 of 3 children completed');
    // the badges of ADR-107 give way to the parts; the agent's handle beside a key stays
    expect(screen.queryByTestId('tasks.row.status')).toBeNull();
    expect(screen.queryByTestId('tasks.row.urgency')).toBeNull();
    expect(screen.getByTestId('tasks.row.agent.handle')).toHaveTextContent('#42');
  });

  it('shows the progress of a reader that carries fields of later packages, and reads it no second time', async () => {
    const t = await workWorld();
    const later = {
      task_id: 'row',
      children: { total: 2, todo: 0, inProgress: 1, completed: 1 },
      time_children: { original: 3600, remaining: 1800, spent: 1800 },
      time_total: { original: 7200, remaining: 3600, spent: 3600 },
      not_yet_known: true,
    };
    // the list answer brings it (`readers` beside `tasks`), as a hub with WM-16b answers it
    putListReaders(t.store, { readers: [later] }, ['row']);
    mountWork(t, <TaskItem item={item(t)} />);
    expect(screen.getByTestId('tasks.row.ticket.progress')).toHaveTextContent('1 of 2 children completed');
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(t.client.of('GET /v1/tasks/row')).toHaveLength(0);
  });

  it('shows the handle once where the task has no key', async () => {
    const t = await workWorld();
    mountWork(t, <TaskItem item={item(t, { key: null, assignee_id: null })} />);
    expect(screen.getByTestId('tasks.row.key')).toHaveTextContent('#42');
    expect(screen.queryByTestId('tasks.row.agent.handle')).toBeNull();
    expect(screen.getAllByText('#42')).toHaveLength(1);
  });
});

describe('the board card of a task', () => {
  it('shows the ticket parts while the switch is on and nothing of them while it is off', async () => {
    const t = await workWorld();
    const view = mountWork(t, <TaskBoardCard item={item(t)} position={1} setsize={1} />);
    expect(screen.getByTestId('tasks.board.card.ticket')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Type: Bug' })).toBeInTheDocument();
    view.unmount();
    const off = await workWorld(false);
    mountWork(off, <TaskBoardCard item={item(off)} position={1} setsize={1} />);
    expect(screen.queryByTestId('tasks.board.card.ticket')).toBeNull();
    expect(screen.queryByTestId('tasks.row.key')).toBeNull();
  });

  it('shows no person on a card whose item has no shown name of the person', async () => {
    const t = await workWorld();
    // the row names a person, the item no shown name of it (the field is optional): no person, no empty name
    const { assignee, ...unassigned } = item(t);
    expect(assignee).toBe('Ada Lovelace');
    mountWork(t, <TaskBoardCard item={unassigned} position={1} setsize={1} />);
    expect(screen.getByTestId('tasks.board.card.ticket')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.board.card.ticket.person')).toBeNull();
  });
});
