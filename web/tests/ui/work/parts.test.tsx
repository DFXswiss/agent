// U-WEB-work-parts (ADR-906 section 10, "Lozenges, icons, avatars"; WM-06): the shared parts of the work pages in each
// state they have - the lozenge of a status, the type and priority icons (one drawing per code of the hub's closed
// list, a guard that fails for a code without one), the avatar, the progress of the children (loading, none, the hub's
// figures, read again while stale), the epic badge and the ticket parts of a row - in English and German, while the
// switch is on, and nothing of them while it is off.
import { act, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { putReaders, staleReaders } from '../../../src/core/store/slices/readers';
import { ICONS, type IconCode, URGENCIES } from '../../../src/core/work/codes';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import type { WorkRow } from '../../../src/core/work/naming';
import { Avatar, avatarColor, initials } from '../../../src/ui/work/Avatar';
import { EpicBadge } from '../../../src/ui/work/EpicBadge';
import { BAR_PATHS, PRIORITY_BARS, TYPE_PATHS } from '../../../src/ui/work/icons';
import { Lozenge } from '../../../src/ui/work/Lozenge';
import { Progress, ProgressBar } from '../../../src/ui/work/Progress';
import { TicketParts } from '../../../src/ui/work/TicketParts';
import { IconOfCode, PriorityIcon, TypeIcon, typeColor } from '../../../src/ui/work/TypeIcon';
import common from '../../../../contracts/common.json';
import { taskRow } from '../../core/tasks/world';
import { names, OWN_TYPE, putSealed, sealed, STATUS, TOPIC } from '../../core/work/fixtures';
import { mountWork, workWorld } from './world';

/** The codes of `codes` without a drawing in `drawings`: the guard of the drawings. */
function withoutDrawing(codes: readonly string[], drawings: Readonly<Record<string, readonly string[]>>): string[] {
  return codes.filter((code) => !Object.hasOwn(drawings, code) || drawings[code]!.length === 0);
}

describe('the type icons (one drawing per code of the hub)', () => {
  const hubCodes: readonly string[] = common.$defs.issue_icon.enum;

  it('draws every code of the hub and no code the hub does not have', () => {
    expect(withoutDrawing(hubCodes, TYPE_PATHS)).toEqual([]);
    expect(Object.keys(TYPE_PATHS).sort()).toEqual([...hubCodes].sort());
    expect([...ICONS].sort()).toEqual([...hubCodes].sort());
    // every drawing is path data on the 24 px grid
    for (const paths of Object.values(TYPE_PATHS)) for (const d of paths) expect(d).toMatch(/^[Mm][-0-9.,\sA-Za-z]+$/);
  });

  it('fails for a code without a drawing (the guard itself)', () => {
    expect(withoutDrawing([...hubCodes, 'rocket'], TYPE_PATHS)).toEqual(['rocket']);
    const { bug: _bug, ...lacking } = TYPE_PATHS;
    expect(withoutDrawing(hubCodes, lacking)).toEqual(['bug']);
    expect(withoutDrawing(hubCodes, { ...TYPE_PATHS, epic: [] })).toEqual(['epic']);
  });

  it('draws each code as an image of its own', async () => {
    const t = await workWorld();
    mountWork(
      t,
      <>
        {ICONS.map((code: IconCode) => (
          <IconOfCode key={code} code={code} />
        ))}
      </>,
    );
    for (const code of ICONS) {
      const icon = screen.getByTestId(`work.icon.${code}`);
      expect(icon.querySelectorAll('path')).toHaveLength(TYPE_PATHS[code].length);
      expect(icon).toHaveAttribute('aria-hidden', 'true');
    }
  });

  it('names a built-in type in words, in the colour of its pairing', async () => {
    const t = await workWorld();
    const label = { icon: 'bug', builtIn: 'bug', name: null, color: null, level: 'standard' } as const;
    const view = mountWork(t, <TypeIcon type={label} />);
    const icon = screen.getByRole('img', { name: 'Type: Bug' });
    expect(icon).toHaveAttribute('data-icon', 'bug');
    expect(icon.className).toContain('text-theme-work-type-bug');
    view.unmount();
    mountWork(t, <TypeIcon type={{ ...label, icon: 'subtask', builtIn: 'subtask', level: 'subtask' }} />, {
      locale: 'de',
    });
    expect(screen.getByRole('img', { name: 'Typ: Sub-Task' })).toBeInTheDocument();
  });

  it('names an own type by its name, in its colour, and the built-in label where no name is read', () => {
    const own = { icon: 'research', builtIn: 'task', name: 'Spike', color: 'purple', level: 'standard' } as const;
    expect(typeColor(own)).toBe('text-theme-work-purple-text');
    expect(typeColor({ ...own, color: null })).toBe('text-theme-work-type-task');
    expect(typeColor({ ...own, color: 'teal' })).toBe('text-theme-work-type-task');
    expect(typeColor({ ...own, name: null, color: 'green' })).toBe('text-theme-work-green-text');
  });
});

describe('the priority icon', () => {
  it('lights one to four bars, the fourth level in the colour of danger', async () => {
    const t = await workWorld();
    mountWork(
      t,
      <>
        {URGENCIES.map((urgency) => (
          <PriorityIcon key={urgency} urgency={urgency} testId={`p.${urgency}`} />
        ))}
      </>,
    );
    expect(BAR_PATHS).toHaveLength(4);
    for (const urgency of URGENCIES) {
      const icon = screen.getByTestId(`p.${urgency}`);
      const lit = icon.querySelectorAll('path[data-lit="true"]');
      expect(lit).toHaveLength(PRIORITY_BARS[urgency]);
      const color = urgency === 'urgent' ? 'text-theme-work-priority-urgent' : 'text-theme-work-priority';
      for (const bar of lit) expect(bar.getAttribute('class')).toContain(color);
    }
    expect(screen.getByRole('img', { name: 'Priority: Urgent' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Priority: Low' })).toBeInTheDocument();
  });
});

describe('the lozenge', () => {
  it('shows the own status name on the colour of its category, and the category in words otherwise', async () => {
    const t = await workWorld();
    mountWork(
      t,
      <>
        <Lozenge status={{ category: 'inProgress', name: 'In review' }} testId="l1" />
        <Lozenge status={{ category: 'completed', name: null }} testId="l2" spoken={false} />
        <Lozenge status={{ category: 'todo', name: null }} testId="l3" />
      </>,
    );
    expect(screen.getByTestId('l1')).toHaveTextContent('Status: In review');
    expect(screen.getByTestId('l1')).toHaveAttribute('data-fill', 'inProgress');
    expect(screen.getByTestId('l1').className).toContain('bg-theme-work-progress-surface');
    expect(screen.getByTestId('l2')).toHaveTextContent(/^Completed$/);
    expect(screen.getByTestId('l2').className).toContain('text-theme-work-done-text');
    expect(screen.getByTestId('l3')).toHaveTextContent('Status: To do');
    expect(screen.getByTestId('l3')).toHaveAttribute('data-state', 'todo');
  });
});

describe('the avatar', () => {
  it('shows the initials on a colour of the user ID, the same everywhere', async () => {
    expect(initials('Ada Lovelace')).toBe('AL');
    expect(initials('  émile  zola ')).toBe('ÉZ');
    expect(initials('Plato')).toBe('P');
    expect(initials('Jean-Luc (JL) Picard')).toBe('JP');
    expect(initials('— ·')).toBe('?');
    expect(initials(null)).toBe('?');
    expect(avatarColor('user-1')).toBe(avatarColor('user-1'));
    const colors = new Set(Array.from({ length: 64 }, (_, index) => avatarColor(`user-${index}`)));
    expect(colors.size).toBeGreaterThan(4);
    const t = await workWorld();
    mountWork(
      t,
      <>
        <Avatar userId="u1" name="Ada Lovelace" testId="a1" />
        <Avatar userId="u1" name={null} labelled testId="a2" />
        <Avatar userId="u2" name="Bob" labelled testId="a3" />
      </>,
    );
    expect(screen.getByTestId('a1')).toHaveTextContent('AL');
    expect(screen.getByTestId('a1')).toHaveAttribute('aria-hidden', 'true');
    expect(screen.getByTestId('a1')).toHaveAttribute('data-color', avatarColor('u1'));
    expect(screen.getByRole('img', { name: 'Unknown person' })).toHaveTextContent('?');
    expect(screen.getByRole('img', { name: 'Bob' })).toHaveTextContent('B');
  });
});

describe('the progress of the children', () => {
  it('shows the hub figures in words and a bar, loading while unread, nothing without children', async () => {
    const t = await workWorld();
    t.client.on('GET /v1/tasks/p', () => ({
      task: taskRow(t, { task_id: 'p' }),
      sessions: [],
      reader: { task_id: 'p', children: { total: 5, todo: 1, inProgress: 2, completed: 2 } },
    }));
    mountWork(t, <Progress task="p" testId="pr" />);
    // unread: loading, and the reader is read
    expect(screen.getByTestId('pr.loading')).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByTestId('pr.loading')).toHaveTextContent('Loading the progress of the children');
    await waitFor(() => expect(screen.getByTestId('pr')).toHaveTextContent('2 of 5 children completed'));
    expect(screen.getByTestId('pr')).toHaveTextContent('(1 to do, 2 begun, 2 completed)');
    expect(screen.getByTestId('pr')).toHaveAttribute('data-total', '5');
    // a frame makes it stale: loading again, never the value read before
    act(() => staleReaders(t.store, ['p']));
    expect(screen.getByTestId('pr.loading')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('pr')).toBeInTheDocument());
    // no children: nothing
    act(() => putReaders(t.store, [{ task_id: 'p', children: { total: 0, todo: 0, inProgress: 0, completed: 0 } }]));
    expect(screen.queryByTestId('pr')).toBeNull();
    expect(screen.queryByTestId('pr.loading')).toBeNull();
    act(() => putReaders(t.store, [{ task_id: 'p' }]));
    expect(screen.queryByTestId('pr')).toBeNull();
  });

  it('draws only the parts the hub counts, in German too', async () => {
    const t = await workWorld();
    mountWork(t, <ProgressBar counts={{ total: 4, todo: 4, inProgress: 0, completed: 0 }} testId="bar" />, {
      locale: 'de',
    });
    expect(screen.getByTestId('bar')).toHaveTextContent('0 von 4 Unter-Tasks erledigt');
    expect(screen.getByTestId('bar').querySelectorAll('[style]')).toHaveLength(0);
  });

  it('fills the bar only with the completed share: a begun child does not make it look done', async () => {
    const t = await workWorld();
    const view = mountWork(t, <ProgressBar counts={{ total: 1, todo: 0, inProgress: 1, completed: 0 }} testId="bar" />);
    // "0 of 1 children completed" with an empty bar; the begun child is said to a screen reader
    expect(screen.getByTestId('bar')).toHaveTextContent('0 of 1 children completed (0 to do, 1 begun, 0 completed)');
    expect(screen.getByTestId('bar').querySelectorAll('[style]')).toHaveLength(0);
    view.unmount();
    mountWork(t, <ProgressBar counts={{ total: 4, todo: 1, inProgress: 2, completed: 1 }} testId="bar" />);
    const filled = screen.getByTestId('bar').querySelectorAll<HTMLElement>('[style]');
    expect(filled).toHaveLength(1);
    expect(filled[0]).toHaveAttribute('data-testid', 'bar.done');
    expect(filled[0]!.style.width).toBe('25%');
  });

  it('shows nothing and reads nothing while the switch is off', async () => {
    const t = await workWorld(false);
    mountWork(t, <Progress task="p" testId="pr" />);
    expect(screen.queryByTestId('pr.loading')).toBeNull();
    await act(async () => undefined);
    expect(t.client.calls).toHaveLength(0);
  });
});

describe('the epic badge', () => {
  it('shows the title of the epic on its colour, reads an epic the store does not hold once', async () => {
    const t = await workWorld();
    const epic = taskRow(t, { task_id: 'epic', issue_type: 'epic', color: 'green', number: 3 });
    t.client.on('GET /v1/tasks/epic', () => ({ task: epic, sessions: [] }));
    const row = taskRow(t, { task_id: 'child', epic_id: 'epic' }) as unknown as WorkRow;
    const view = mountWork(t, <EpicBadge row={row} testId="ep" />);
    await waitFor(() => expect(screen.getByTestId('ep')).toBeInTheDocument());
    expect(screen.getByTestId('ep')).toHaveAttribute('data-color', 'green');
    // its title is not read: the epic by its handle
    expect(screen.getByTestId('ep')).toHaveTextContent('Epic: Epic #3');
    view.update(<EpicBadge row={row} testId="ep" />);
    expect(t.client.of('GET /v1/tasks/epic')).toHaveLength(1);
  });

  it('asks once for an epic it cannot read, and shows the title of one it reads', async () => {
    const t = await workWorld();
    const row = taskRow(t, { task_id: 'child', epic_id: 'gone' }) as unknown as WorkRow;
    const view = mountWork(t, <EpicBadge row={row} testId="ep" />);
    await waitFor(() => expect(t.client.of('GET /v1/tasks/gone')).toHaveLength(1));
    view.unmount();
    mountWork(t, <EpicBadge row={row} testId="ep" />);
    await act(async () => undefined);
    expect(t.client.of('GET /v1/tasks/gone')).toHaveLength(1);
    expect(screen.queryByTestId('ep')).toBeNull();
    // an epic whose title the reader has
    const epic = taskRow(t, { task_id: 'epic', color: 'pink' });
    const title = sealed(t.wg, 1, 'task.meta', 'unused', { title: 'Payments' });
    putSealed(t.store, t.wg, [{ ...title, header: { ...title.header!, task: 'epic', author: t.me.id } }]);
    t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, epic } }));
    mountWork(t, <EpicBadge row={{ ...row, epic_id: 'epic' }} testId="titled" />);
    expect(screen.getByTestId('titled')).toHaveTextContent('Epic: Payments');
  });

  it('stands on the neutral colour without one, and is absent without an epic', async () => {
    const t = await workWorld();
    t.store.update('tasks', (state) => ({
      ...state,
      tasks: { ...state.tasks, epic: taskRow(t, { task_id: 'epic', color: null }) },
    }));
    mountWork(
      t,
      <>
        <EpicBadge row={taskRow(t, { task_id: 'a', epic_id: 'epic' }) as unknown as WorkRow} testId="e1" />
        <EpicBadge row={taskRow(t, { task_id: 'b' }) as unknown as WorkRow} testId="e2" />
      </>,
    );
    expect(screen.getByTestId('e1')).toHaveAttribute('data-color', 'gray');
    expect(screen.getByTestId('e1')).toHaveTextContent('Epic:');
    expect(screen.queryByTestId('e2')).toBeNull();
  });
});

describe('the ticket parts of a row', () => {
  it('show type, priority, lozenge, person, epic and progress for a reader of the names', async () => {
    const t = await workWorld();
    putSealed(t.store, t.org, names(t.org));
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({
      types: [
        {
          type_id: OWN_TYPE,
          level: 'standard',
          icon: 'research',
          color: 'blue',
          created_by: 'u',
          created_at: 'x',
          archived_at: null,
        },
      ],
    }));
    const row = taskRow(t, {
      task_id: 'r',
      status: 'inProgress',
      status_id: STATUS,
      urgency: 'high',
      assignee_id: 'user-a',
      issue_type: 'custom',
      type_id: OWN_TYPE,
      key: { topic_id: TOPIC, number: 1 },
    });
    putReaders(t.store, [{ task_id: 'r', children: { total: 2, todo: 0, inProgress: 1, completed: 1 } }]);
    mountWork(
      t,
      <TicketParts row={row} person="Ada Lovelace" testId="tp">
        <span data-testid="tp.topic">Topic</span>
      </TicketParts>,
    );
    const parts = screen.getByTestId('tp');
    await waitFor(() => expect(within(parts).getByTestId('tp.type')).toHaveAttribute('data-icon', 'research'));
    expect(within(parts).getByRole('img', { name: 'Type: Research spike' })).toBeInTheDocument();
    expect(within(parts).getByTestId('tp.type').className).toContain('text-theme-work-blue-text');
    expect(within(parts).getByTestId('tp.priority')).toHaveAttribute('data-urgency', 'high');
    expect(within(parts).getByTestId('tp.status')).toHaveTextContent('In review');
    expect(within(parts).getByTestId('tp.person')).toHaveTextContent('Ada Lovelace');
    expect(within(parts).getByTestId('tp.avatar')).toHaveTextContent('AL');
    expect(within(parts).getByTestId('tp.topic')).toBeInTheDocument();
    expect(within(parts).getByTestId('tp.progress')).toHaveTextContent('1 of 2 children completed');
    expect(within(parts).queryByTestId('tp.epic')).toBeNull();
  });

  it('show the category and the built-in label to a reader without the names, and no person or lozenge when asked', async () => {
    const t = await workWorld();
    putSealed(t.store, t.org, names(t.org));
    t.store.update('me', (me) => ({ ...me, userId: null }));
    const row = taskRow(t, {
      task_id: 'r',
      status: 'inProgress',
      status_id: STATUS,
      urgency: 'odd',
      issue_type: 'custom',
    });
    putReaders(t.store, [{ task_id: 'r' }]);
    mountWork(
      t,
      <>
        <TicketParts row={row} person={null} status={false} testId="tp" />
        <TicketParts row={{ ...row, task_id: 's', issue_type: 'story' } as TaskRow} person={null} testId="story" />
      </>,
    );
    expect(screen.getByRole('img', { name: 'Type: Task' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Type: Story' })).toBeInTheDocument();
    expect(screen.getByTestId('tp.priority')).toHaveAttribute('data-urgency', 'normal');
    expect(screen.queryByTestId('tp.status')).toBeNull();
    expect(screen.queryByTestId('tp.person')).toBeNull();
    // no member: the own types are not read
    expect(t.client.of(`GET /v1/orgs/${t.org}/issue-types`)).toHaveLength(0);
  });
});
