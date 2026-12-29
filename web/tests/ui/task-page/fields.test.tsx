// U-WEB-task-fields (ADR-906 sections 2 and 10; WM-08): the type, the epic with an epic's colour, the key and the other
// items of the detail column - each write pending until the hub answers, its refusal in words, the focus on the control
// it came from, invariant 16 for a reader without the organization key.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTypes } from '../../../src/core/store/slices/work';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import type { WorkRow } from '../../../src/core/work/naming';
import { DETAIL_SECTIONS, DetailColumn } from '../../../src/ui/screens/task/work/DetailColumn';
import { EpicField, KeyField, TypeField } from '../../../src/ui/screens/task/work/fields';
import { EMPTY_DIRECTORY } from '../../../src/core/tasks/directory';
import { OWN_TYPE, putSealed, sealed, TOPIC } from '../../core/work/fixtures';
import { mountWork, workWorld } from '../work/world';
import { heard, held, named, stored, TASK, withoutOrgKey } from './kit';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const EPIC = '0190f000-0000-7000-8000-00000000a0e1';

async function world(fields: Record<string, unknown> = {}) {
  const t = await workWorld();
  named(t);
  const row = stored(t, { topic_id: TOPIC, ...fields }) as WorkRow;
  t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({
    built_in: [],
    types: [
      { type_id: OWN_TYPE, level: 'standard', icon: 'research', color: 'purple', archived_at: null },
      { type_id: 'old', level: 'standard', icon: 'spike', color: null, archived_at: '2026-12-01T00:00:00.000Z' },
    ],
    icons: [],
    colors: [],
  }));
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({
    topic: {
      listed: true,
      types: [
        { issue_type: 'story', type_id: null, hidden: false },
        { issue_type: 'bug', type_id: null, hidden: false },
        { issue_type: 'custom', type_id: OWN_TYPE, hidden: false },
        { issue_type: 'epic', type_id: null, hidden: true },
      ],
    },
  }));
  return { t, row };
}

const typeButton = () => screen.getByTestId('task.type.button');
const choices = () => screen.getAllByTestId('task.type.button.choice');

describe('the type of the task', () => {
  it('shows the type icon and name, an own type by its sealed name and by its level without the organization key', async () => {
    const { t, row } = await world({ issue_type: 'custom', type_id: OWN_TYPE });
    const view = mountWork(t, <TypeField row={row} writer={false} />);
    await waitFor(() => expect(screen.getByTestId('task.type.name')).toHaveTextContent('Research spike'));
    expect(screen.getByRole('img', { name: 'Type: Research spike' })).toHaveAttribute('data-icon', 'research');
    expect(screen.queryByTestId('task.type.button')).toBeNull();
    view.unmount();
    withoutOrgKey(t);
    mountWork(t, <TypeField row={row} writer />);
    // invariant 16: the built-in label of its level, and no change offered (the routes are the members')
    expect(screen.getByTestId('task.type.name')).toHaveTextContent('Task');
    expect(screen.queryByTestId('task.type.button')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`)).toHaveLength(0);
  });

  it('offers the types of the topic with the one the task holds, and changes it through the hub', async () => {
    const { t, row } = await world({ issue_type: 'task' });
    const answer = held<unknown>();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => answer.promise);
    mountWork(t, <TypeField row={row} writer />);
    expect(typeButton()).toHaveAccessibleName('Type: Task – Change the type');
    fireEvent.click(typeButton());
    await waitFor(() => expect(choices()).toHaveLength(4));
    expect(choices().map((choice) => choice.textContent)).toEqual(['Task', 'Story', 'Bug', 'Research spike']);
    expect(choices()[0]).toHaveAttribute('aria-checked', 'true');
    expect(choices()[0]).toHaveFocus();
    // the type it holds changes nothing
    fireEvent.click(choices()[0]!);
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(0);
    expect(typeButton()).toHaveFocus();
    fireEvent.click(typeButton());
    await waitFor(() => expect(choices()).toHaveLength(4));
    fireEvent.click(choices()[3]!);
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ issue_type: 'custom', type_id: OWN_TYPE });
    expect(screen.getByTestId('task.type.pending')).toBeInTheDocument();
    expect(typeButton()).toHaveAttribute('aria-disabled', 'true');
    expect(typeButton()).toHaveFocus();
    // while it waits the button opens nothing, and a second write is not sent
    fireEvent.click(typeButton());
    expect(screen.queryByTestId('task.type.button.menu')).toBeNull();
    expect(screen.getByTestId('task.type.name')).toHaveTextContent('Task');
    await act(async () => answer.resolve({ task: { ...row, issue_type: 'custom', type_id: OWN_TYPE } }));
    await waitFor(() => expect(screen.queryByTestId('task.type.pending')).toBeNull());
    expect(screen.getByTestId('task.type.live')).toHaveTextContent('#9 Fix the login now has the type Research spike.');
    expect(t.store.getState().tasks.tasks[TASK]).toMatchObject({ type_id: OWN_TYPE });
  });

  it('says each event in words of a type change, also the same refusal twice in a row', async () => {
    const { t, row } = await world({ issue_type: 'task' });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('request_invalid', 400);
    });
    mountWork(t, <TypeField row={row} writer />);
    const said = heard(screen.getByTestId('task.type.live'));
    for (let round = 0; round < 2; round += 1) {
      fireEvent.click(typeButton());
      await waitFor(() => expect(choices()).toHaveLength(4));
      fireEvent.click(choices()[2]!);
      fireEvent.click(within(await screen.findByTestId('task.type.refused')).getByTestId('task.type.refused.dismiss'));
    }
    await waitFor(() => expect(said.texts).toHaveLength(4));
    said.stop();
    expect(said.texts).toEqual([
      '#9 Fix the login gets the type Bug, waiting for confirmation.',
      '#9 Fix the login keeps its type: its topic does not offer Bug.',
      '#9 Fix the login gets the type Bug, waiting for confirmation.',
      '#9 Fix the login keeps its type: its topic does not offer Bug.',
    ]);
  });

  it('writes a built-in type by its code alone', async () => {
    const { t, row } = await world({ issue_type: 'custom', type_id: OWN_TYPE });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => ({ task: { ...row, issue_type: 'bug', type_id: null } }));
    mountWork(t, <TypeField row={row} writer />);
    fireEvent.click(typeButton());
    await waitFor(() => expect(choices()).toHaveLength(3));
    fireEvent.click(within(screen.getByTestId('task.type.button.menu')).getByText('Bug'));
    await waitFor(() => expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(1));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ issue_type: 'bug' });
  });

  it('says the hub refusals in words and gives the focus back on dismissal', async () => {
    for (const [error, words] of [
      [new HubError('request_invalid', 400), '#9 Fix the login keeps its type: its topic does not offer Bug.'],
      [
        new HubError('conflict', 409, { reason: 'hierarchy' }),
        '#9 Fix the login keeps its type: as Bug it would break the hierarchy of its parent and children.',
      ],
      [new HubError('conflict', 409, { reason: 'condition' }), 'it changed meanwhile'],
      [new HubError('not_found', 404), 'it no longer exists or you can no longer read it.'],
    ] as const) {
      const { t, row } = await world({ issue_type: 'task' });
      t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
        throw error;
      });
      mountWork(t, <TypeField row={row} writer />);
      fireEvent.click(typeButton());
      await waitFor(() => expect(choices()).toHaveLength(4));
      fireEvent.click(choices()[2]!);
      const refused = await screen.findByTestId('task.type.refused');
      expect(refused).toHaveTextContent(words);
      expect(screen.queryByRole('alert')).toBeNull();
      fireEvent.click(within(refused).getByTestId('task.type.refused.dismiss'));
      expect(screen.queryByTestId('task.type.refused')).toBeNull();
      expect(typeButton()).toHaveFocus();
      cleanup();
    }
  });

  it('says while the types are read and when they cannot be read', async () => {
    const { t, row } = await world({ topic_id: TOPIC });
    const offer = held<unknown>();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => offer.promise);
    mountWork(t, <TypeField row={row} writer />);
    fireEvent.click(typeButton());
    expect(screen.getByTestId('task.type.button.note')).toHaveTextContent('Loading the types …');
    await act(async () => offer.reject(new HubError('unavailable', 503)));
    await waitFor(() => expect(screen.getByTestId('task.type.button.note')).toHaveTextContent('could not be read'));
  });

  it('offers the built-in and live own types to a task without a topic, and waits for the own types', async () => {
    const { t, row } = await world({ topic_id: null });
    const types = held<unknown>();
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => types.promise);
    mountWork(t, <TypeField row={row} writer />);
    fireEvent.click(typeButton());
    expect(screen.getByTestId('task.type.button.note')).toBeInTheDocument();
    await act(async () =>
      types.resolve({
        types: [{ type_id: OWN_TYPE, level: 'standard', icon: 'research', color: null, archived_at: null }],
      }),
    );
    await waitFor(() => expect(choices()).toHaveLength(6));
    // an answer of the own types out of form: the built-in types alone
    cleanup();
    const second = await world({ topic_id: null });
    second.t.client.on(`GET /v1/orgs/${second.t.org}/issue-types`, () => ({}));
    mountWork(second.t, <TypeField row={second.row} writer />);
    fireEvent.click(screen.getByTestId('task.type.button'));
    await waitFor(() => expect(choices()).toHaveLength(5));
  });

  it('shows ten of more types and finds the others by their name', async () => {
    const { t, row } = await world({ issue_type: 'task' });
    const own = Array.from({ length: 10 }, (_, n) => `0190f000-0000-7000-8000-00000000e1${String(n).padStart(2, '0')}`);
    putSealed(
      t.store,
      t.org,
      own.map((id, n) => sealed(t.org, 300 + n, 'type.profile', id, { name: `Own type ${n + 1}` })),
    );
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({
      types: own.map((id) => ({ type_id: id, level: 'standard', icon: 'research', color: null, archived_at: null })),
    }));
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({
      topic: {
        listed: true,
        types: [
          { issue_type: 'story', type_id: null, hidden: false },
          { issue_type: 'bug', type_id: null, hidden: false },
          ...own.map((id) => ({ issue_type: 'custom', type_id: id, hidden: false })),
        ],
      },
    }));
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => ({ task: { ...row, issue_type: 'custom', type_id: own[9] } }));
    mountWork(t, <TypeField row={row} writer />);
    fireEvent.click(typeButton());
    await waitFor(() => expect(choices()).toHaveLength(10));
    expect(choices().map((choice) => choice.textContent)).not.toContain('Own type 10');
    fireEvent.change(screen.getByTestId('task.type.button.menu.search'), { target: { value: 'own type 10' } });
    expect(choices().map((choice) => choice.textContent)).toEqual(['Own type 10']);
    fireEvent.click(choices()[0]!);
    await waitFor(() => expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(1));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ issue_type: 'custom', type_id: own[9] });
  });

  it('gives the focus to the type the task holds when the menu opens, also where it is not the first choice', async () => {
    const { t, row } = await world({ issue_type: 'bug' });
    mountWork(t, <TypeField row={row} writer />);
    fireEvent.click(typeButton());
    await waitFor(() => expect(choices().length).toBeGreaterThan(1));
    const held = choices().find((choice) => choice.getAttribute('aria-checked') === 'true')!;
    expect(held).toHaveAttribute('data-choice', 'bug ');
    expect(held).not.toBe(choices()[0]);
    await waitFor(() => expect(held).toHaveFocus());
  });

  it('keeps the menu the keyboard menu of the drag and drop: arrows, Home, End, Escape, closed on leaving it', async () => {
    const { t, row } = await world({ issue_type: 'task' });
    mountWork(t, <TypeField row={row} writer />);
    fireEvent.click(typeButton());
    await waitFor(() => expect(choices()).toHaveLength(4));
    const menu = screen.getByTestId('task.type.button.menu');
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(choices()[1]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'End' });
    expect(choices()[3]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'Home' });
    expect(choices()[0]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'ArrowUp' });
    expect(choices()[3]).toHaveFocus();
    fireEvent.keyDown(menu, { key: 'x' });
    fireEvent.keyDown(menu, { key: 'Escape' });
    expect(screen.queryByTestId('task.type.button.menu')).toBeNull();
    expect(typeButton()).toHaveFocus();
    fireEvent.click(typeButton());
    await waitFor(() => expect(choices()).toHaveLength(4));
    fireEvent.blur(screen.getByTestId('task.type.button.menu'), { relatedTarget: typeButton() });
    expect(screen.getByTestId('task.type.button.menu')).toBeInTheDocument();
    fireEvent.blur(screen.getByTestId('task.type.button.menu'), { relatedTarget: null });
    expect(screen.queryByTestId('task.type.button.menu')).toBeNull();
  });
});

describe('the epic and its colour', () => {
  it('names the epic of a task by the shared badge, and no epic where it has none', async () => {
    const { t, row } = await world({ epic_id: EPIC });
    stored(t, { task_id: EPIC, issue_type: 'epic', color: 'green' }, 'Payments revamp');
    // the task itself again (the epic replaced the stored row of `TASK` only by its own ID)
    const view = mountWork(t, <EpicField row={row} writer />);
    expect(screen.getByTestId('task.epic.badge')).toHaveTextContent('Epic: Payments revamp');
    view.unmount();
    mountWork(t, <EpicField row={{ ...row, epic_id: null }} writer />);
    expect(screen.getByTestId('task.epic')).toHaveTextContent('No epic');
  });

  it('lets a writer pick an epic colour from the closed list, pending until the hub answers', async () => {
    const { t, row } = await world({ issue_type: 'epic', color: 'green' });
    const answer = held<unknown>();
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => answer.promise);
    mountWork(t, <EpicField row={row} writer />);
    const group = screen.getByRole('group', { name: 'Colour of the epic' });
    const buttons = within(group).getAllByTestId(/^task\.color\.choices\./);
    expect(buttons.map((button) => button.textContent)).toEqual([
      'Gray',
      'Red',
      'Orange',
      'Yellow',
      'Green',
      'Blue',
      'Purple',
      'Pink',
    ]);
    expect(buttons[4]).toHaveAttribute('aria-pressed', 'true');
    // the colour it holds changes nothing
    fireEvent.click(buttons[4]!);
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(0);
    buttons[5]!.focus();
    fireEvent.click(buttons[5]!);
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)[0]!.body).toEqual({ color: 'blue' });
    expect(group).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByTestId('task.color.pending')).toBeInTheDocument();
    // nothing the hub has not answered: still green, and a second choice waits
    expect(buttons[4]).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(buttons[6]!);
    expect(t.client.of(`PUT /v1/tasks/${TASK}/fields`)).toHaveLength(1);
    await act(async () => answer.resolve({ task: { ...row, color: 'blue' } }));
    await waitFor(() =>
      expect(screen.getByTestId('task.color.live')).toHaveTextContent('#9 Fix the login is now Blue.'),
    );
    expect(buttons[5]).toHaveFocus();
  });

  it('keeps the colour when the hub refuses and gives the focus back to the chosen colour', async () => {
    const { t, row } = await world({ issue_type: 'epic', color: null });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('request_invalid', 400);
    });
    mountWork(t, <EpicField row={row} writer />);
    const buttons = screen.getAllByTestId(/^task\.color\.choices\./);
    // no colour: the neutral one
    expect(buttons[0]).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(buttons[1]!);
    const refused = await screen.findByTestId('task.color.refused');
    expect(refused).toHaveTextContent('#9 Fix the login was not changed: the hub did not take the value.');
    fireEvent.click(within(refused).getByTestId('task.color.refused.dismiss'));
    expect(buttons[1]).toHaveFocus();
  });

  it('says a colour change in its own words, and the same refusal twice in a row twice', async () => {
    const { t, row } = await world({ issue_type: 'epic', color: null });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('request_invalid', 400);
    });
    mountWork(t, <EpicField row={row} writer />);
    const said = heard(screen.getByTestId('task.color.live'));
    for (let round = 0; round < 2; round += 1) {
      fireEvent.click(screen.getAllByTestId(/^task\.color\.choices\./)[1]!);
      fireEvent.click(
        within(await screen.findByTestId('task.color.refused')).getByTestId('task.color.refused.dismiss'),
      );
    }
    await waitFor(() => expect(said.texts).toHaveLength(4));
    said.stop();
    expect(said.texts[0]).toBe('The colour of #9 Fix the login becomes Red, waiting for confirmation.');
    expect(said.texts[2]).toBe(said.texts[0]);
    expect(said.texts[3]).toBe(said.texts[1]);
  });

  it('says a refusal of the colour in the words of a change made meanwhile', async () => {
    const { t, row } = await world({ issue_type: 'epic', color: 'red' });
    t.client.on(`PUT /v1/tasks/${TASK}/fields`, () => {
      throw new HubError('conflict', 409, { reason: 'hierarchy' });
    });
    mountWork(t, <EpicField row={row} writer />);
    fireEvent.click(screen.getAllByTestId(/^task\.color\.choices\./)[2]!);
    expect(await screen.findByTestId('task.color.refused')).toHaveTextContent('it changed meanwhile');
  });

  it('shows a reader the colour in words, and an epic of an own type its colour too', async () => {
    const { t, row } = await world({ issue_type: 'epic', color: 'pink' });
    const view = mountWork(t, <EpicField row={row} writer={false} />);
    expect(screen.getByTestId('task.color.value')).toHaveTextContent('Pink');
    view.unmount();
    putTypes(t.store, t.org, { e1: { level: 'epic', icon: 'feature', color: null } });
    mountWork(t, <EpicField row={{ ...row, issue_type: 'custom', type_id: 'e1', color: 'oops' }} writer={false} />);
    expect(screen.getByTestId('task.color.value')).toHaveAttribute('data-color', 'gray');
  });
});

describe('the key', () => {
  it('shows the key with a copy control, the handle where the topic has no keys, nothing while unnamed', async () => {
    const { t, row } = await world({ key: { topic_id: TOPIC, number: 12 } });
    const copy = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: copy }, configurable: true });
    const view = mountWork(t, <KeyField row={row} />);
    expect(screen.getByTestId('task.key.field')).toHaveTextContent('Key');
    expect(screen.getByTestId('task.key.value')).toHaveTextContent('SEC-12');
    expect(screen.getByTestId('task.key.copy')).toHaveAccessibleName('Copy SEC-12');
    fireEvent.click(screen.getByTestId('task.key.copy'));
    await waitFor(() => expect(screen.getByTestId('task.key.copy.status')).toHaveTextContent('Copied'));
    expect(copy).toHaveBeenCalledWith('SEC-12');
    view.unmount();
    // a reader without the organization key: the handle
    withoutOrgKey(t);
    const second = mountWork(t, <KeyField row={row} />);
    expect(screen.getByTestId('task.key.field')).toHaveTextContent('Number');
    expect(screen.getByTestId('task.key.value')).toHaveAttribute('data-kind', 'handle');
    expect(screen.getByTestId('task.key.value')).toHaveTextContent('#9');
    second.unmount();
    mountWork(t, <KeyField row={{ ...row, number: undefined } as unknown as TaskRow} />);
    expect(screen.queryByTestId('task.key.field')).toBeNull();
  });
});

describe('the detail column', () => {
  it('lists every section in its order, for a later package to add its own', async () => {
    // the prototype's facts first (Number, Person, Repository, Topic, Urgency), the fields of work management after
    expect(DETAIL_SECTIONS.map((section) => section.id)).toEqual([
      'key',
      'person',
      'github',
      'topic',
      'urgency',
      'type',
      'parent',
      'epic',
      'created-by',
      // WM-17: the watchers and the time
      'watchers',
      'time',
      // WM-22: the start and the due date
      'dates',
      // WM-21: the sprint and the story points
      'sprint',
      // WM-15b: the offer of a rule and the runs of the rules
      'automation',
    ]);
    const { t, row } = await world({ assignee_id: null, urgency: 'urgent' });
    putSealed(t.store, t.org, [sealed(t.org, 240, 'topic.profile', TOPIC, { name: 'Payments' })]);
    mountWork(t, <DetailColumn row={row} writer={false} directory={EMPTY_DIRECTORY} />);
    // the facts grid of "About this task": no card or heading of its own
    const column = screen.getByTestId('task.detail');
    expect(within(column).queryByRole('heading')).toBeNull();
    expect(screen.getByTestId('task.detail.person')).toHaveTextContent('Nobody');
    expect(screen.getByTestId('task.detail.urgency')).toHaveTextContent('Urgent');
    expect(screen.getByTestId('task.detail.github-org')).toHaveTextContent('–');
    cleanup();
    // a task whose sealed fields are not read: none of them
    mountWork(t, <DetailColumn row={{ ...row, task_id: 'unread' }} writer={false} directory={EMPTY_DIRECTORY} />);
    expect(screen.getByTestId('task.detail.github-repo')).toHaveTextContent('–');
    expect(screen.getByTestId('task.detail.created-by')).toBeInTheDocument();
  });

  it('names the person with the avatar, the topic, no topic, and the GitHub fields of the sealed meta', async () => {
    const { t, row } = await world({ assignee_id: null, topic_id: null, urgency: 'odd' });
    putSealed(t.store, t.wg, [
      {
        ...sealed(t.wg, 500, 'task.meta', 'unused', {
          title: 'Fix the login',
          github_org: 'acme',
          github_repo: 'acme/web',
        }),
        header: { id: 'e500', kind: 'task.meta', task: TASK, author: t.me.id },
      },
    ]);
    const view = mountWork(
      t,
      <DetailColumn row={{ ...row, assignee_id: t.me.id }} writer={false} directory={EMPTY_DIRECTORY} />,
    );
    expect(screen.getByTestId('task.detail.person.avatar')).toBeInTheDocument();
    expect(screen.getByTestId('task.detail.topic')).toHaveTextContent('No topic');
    expect(screen.getByTestId('task.detail.github-org')).toHaveTextContent('acme');
    expect(screen.getByTestId('task.detail.github-repo')).toHaveTextContent('acme/web');
    expect(screen.getByRole('img', { name: /Priority/ })).toBeInTheDocument();
    view.unmount();
    mountWork(t, <DetailColumn row={{ ...row, topic_id: TOPIC }} writer={false} directory={EMPTY_DIRECTORY} />);
    expect(screen.getByTestId('task.detail.topic')).not.toHaveTextContent('No topic');
  });
});
