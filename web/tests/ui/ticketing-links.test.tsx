// ADR-455 section 4 in jsdom: the links of a task on the task page (TaskLinks.tsx) – both sides with the other task's
// number and title, "Remove", "Add link" with a task picked by number or title, a retry with the same link, an older
// hub without the routes and a failed reading.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { TITLE_PAGES } from '../../src/core/tasks/list';
import { TaskLinks } from '../../src/ui/screens/task/TaskLinks';
import { taskRow, type TaskWorld } from '../core/tasks/world';
import { meta, mount, OTHER, STRANGER, TASK, THIRD, ticketWorld } from './ticketing-kit';

const FOURTH = '0190f000-0000-7000-8000-000000000004';

function link(id: string, from: string, to: string, kind: string, direction: 'out' | 'in', minute = 0) {
  return {
    link_id: id,
    from_task_id: from,
    to_task_id: to,
    kind,
    created_by: null,
    created_at: `2026-11-21T12:${String(minute).padStart(2, '0')}:00.000Z`,
    direction,
  };
}

async function world() {
  const { t } = await ticketWorld();
  const own = taskRow(t, { number: 7 }) as TaskRow;
  const other = taskRow(t, { task_id: OTHER, number: 12 }) as TaskRow;
  const third = taskRow(t, { task_id: THIRD }) as TaskRow;
  putTasks(t.store, [own, other]);
  meta(t, 10, TASK, { title: 'Own task' });
  meta(t, 11, OTHER, { title: 'Alpha invoices' });
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [own, other, third], next_before: null }));
  t.client.on(`GET /v1/tasks/${THIRD}`, () => ({ task: third, sessions: [] }));
  return { t, own };
}

const items = () => screen.getAllByTestId('task.links.item');

function show(t: TaskWorld, row: TaskRow, writer = true) {
  return mount(t, <TaskLinks row={row} writer={writer} />);
}

describe('the links of a task', () => {
  it('shows every link from both sides, newest first, with the other task and removes one', async () => {
    const { t, own } = await world();
    // an older hub answers the oldest first: the page shows the newest first all the same
    let links = [
      link('10dacdcc-fe87-77dc-8064-d57442e6fa7a', FOURTH, TASK, 'relates', 'in', 1),
      link('2804bad6-fe94-7a55-8f18-b2b37e300919', TASK, OTHER, 'blocks', 'out', 3),
      { link_id: 'bad' },
      link('8a1cee43-6cba-7c14-889a-1883c9d886fc', THIRD, TASK, 'blocks', 'in', 2),
    ];
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links }));
    let refuse = true;
    t.client.on(`DELETE /v1/tasks/${TASK}/links/2804bad6-fe94-7a55-8f18-b2b37e300919`, () => {
      if (refuse) throw new HubError('forbidden', 403);
      links = links.filter((item) => item.link_id !== '2804bad6-fe94-7a55-8f18-b2b37e300919');
      return {};
    });
    const { router } = show(t, own);
    expect(screen.getByTestId('task.links.loading')).toBeInTheDocument();
    await waitFor(() => expect(items()).toHaveLength(3));
    expect(items().map((node) => node.getAttribute('data-side'))).toEqual(['blocks', 'blocked-by', 'relates']);
    // the third task is read from the hub (no number, no title), the fourth stays unknown
    await waitFor(() =>
      expect(screen.getAllByTestId('task.links.other').map((node) => node.textContent)).toEqual([
        '#12 Alpha invoices',
        'Task',
        'Another task',
      ]),
    );
    expect(t.client.of(`GET /v1/tasks/${FOURTH}`)).toHaveLength(1);
    expect(t.client.of(`GET /v1/tasks/${OTHER}`)).toHaveLength(0);
    expect(screen.queryByTestId('task.links.empty')).toBeNull();
    // each "Remove" names the link it removes, so a screen reader tells the buttons apart
    const names = screen.getAllByTestId('task.links.remove').map((node) => node.getAttribute('aria-label'));
    expect(new Set(names).size).toBe(3);
    expect(names[0]).toMatch(/^Remove the link: .*#12 Alpha invoices/);

    fireEvent.click(within(items()[0]!).getByTestId('task.links.remove'));
    expect(await screen.findByTestId('task.links.remove-error')).toHaveAttribute('data-code', 'forbidden');
    refuse = false;
    fireEvent.click(within(items()[0]!).getByTestId('task.links.remove'));
    await waitFor(() => expect(items()).toHaveLength(2));
    expect(screen.queryByTestId('task.links.remove-error')).toBeNull();

    fireEvent.click(screen.getAllByTestId('task.links.other')[0]!);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${THIRD}`));
  });

  it('reads at most 8 linked tasks at a time and shows a running removal, with every Remove waiting', async () => {
    const { t, own } = await world();
    const others = Array.from(
      { length: 10 },
      (_, index) => `0190f000-0000-7000-8000-0000000005${String(index).padStart(2, '0')}`,
    );
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({
      links: others.map((other, index) => link(`k${index}`, TASK, other, 'relates', 'out', index)),
    }));
    let running = 0;
    let most = 0;
    for (const other of others) {
      t.client.on(`GET /v1/tasks/${other}`, async () => {
        running += 1;
        most = Math.max(most, running);
        await new Promise((resolve) => setTimeout(resolve, 5));
        running -= 1;
        throw new HubError('not_found', 404);
      });
    }
    let release: () => void = () => undefined;
    t.client.on(`DELETE /v1/tasks/${TASK}/links/k9`, () => new Promise((resolve) => (release = () => resolve({}))));
    show(t, own);
    await waitFor(() => expect(items()).toHaveLength(10));
    await waitFor(() => expect(others.every((other) => t.client.of(`GET /v1/tasks/${other}`).length === 1)).toBe(true));
    expect(most).toBe(8);
    // the newest link (k9) is first: while it is removed its button says so and no Remove can be clicked
    const removes = () => screen.getAllByTestId('task.links.remove');
    fireEvent.click(removes()[0]!);
    await waitFor(() => expect(removes()[0]).toHaveTextContent('Removing …'));
    expect(removes()[0]).toHaveAttribute('aria-busy', 'true');
    expect(removes().every((button) => (button as HTMLButtonElement).disabled)).toBe(true);
    fireEvent.click(removes()[1]!);
    expect(t.client.of(`DELETE /v1/tasks/${TASK}/links/k8`)).toHaveLength(0);
    await act(async () => release());
    await waitFor(() => expect(removes()[0]).toHaveTextContent('Remove'));
    expect(removes().some((button) => (button as HTMLButtonElement).disabled)).toBe(false);
  });

  it('adds a link to a task picked by number or title, retrying the same link', async () => {
    const { t, own } = await world();
    let links: unknown[] = [];
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links }));
    let refuse = true;
    t.client.on(`POST /v1/tasks/${TASK}/links`, (body) => {
      if (refuse) throw new HubError('unavailable', 503);
      // "is blocked by": the hub stores the link from the other task to this one, seen from this task `in`
      const sent = body as { link_id: string };
      const stored = link(sent.link_id, OTHER, TASK, 'blocks', 'in');
      links = [stored];
      return { link: stored };
    });
    show(t, own);
    expect(await screen.findByTestId('task.links.empty')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('task.links.open'));
    expect(screen.queryByTestId('task.links.open')).toBeNull();
    expect(screen.queryByTestId('task.links.candidates')).toBeNull();

    // a number picks among the loaded tasks (never the task itself)
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: '#12' } });
    await waitFor(() =>
      expect(screen.getAllByTestId('task.links.candidate').map((node) => node.textContent)).toEqual([
        '#12 Alpha invoices',
      ]),
    );
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: '7' } });
    expect(await screen.findByTestId('task.links.no-match')).toBeInTheDocument();
    // a text searches the titles
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: 'alpha' } });
    await waitFor(() =>
      expect(screen.getAllByTestId('task.links.candidate').map((node) => node.getAttribute('data-task'))).toEqual([
        OTHER,
      ]),
    );

    // "is blocked by" is written on this task with direction in; a failed send is repeated with the same link ID
    fireEvent.change(screen.getByTestId('task.links.kind'), { target: { value: 'blocked-by' } });
    fireEvent.click(screen.getAllByTestId('task.links.candidate')[0]!);
    expect(await screen.findByTestId('task.links.error')).toHaveAttribute('data-code', 'unavailable');
    refuse = false;
    fireEvent.click(screen.getAllByTestId('task.links.candidate')[0]!);
    await waitFor(() => expect(screen.queryByTestId('task.links.add')).toBeNull());
    const [first, second] = t.client.of(`POST /v1/tasks/${TASK}/links`);
    expect(second!.body).toEqual(first!.body);
    expect(first!.body).toMatchObject({ to_task_id: OTHER, kind: 'blocks', direction: 'in' });
    await waitFor(() => expect(items()).toHaveLength(1));
    expect(items()[0]).toHaveAttribute('data-side', 'blocked-by');

    // cancel
    fireEvent.click(screen.getByTestId('task.links.open'));
    fireEvent.click(screen.getByTestId('task.links.cancel'));
    expect(screen.queryByTestId('task.links.add')).toBeNull();
  });

  it('says why the hub refused a link: linked so already, or the task has its 1000 links', async () => {
    const { t, own } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [] }));
    let refusal = new HubError('conflict', 409);
    t.client.on(`POST /v1/tasks/${TASK}/links`, () => {
      throw refusal;
    });
    show(t, own);
    expect(await screen.findByTestId('task.links.empty')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('task.links.open'));
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: 'alpha' } });
    const pick = async () => {
      await waitFor(() => expect(screen.getAllByTestId('task.links.candidate')).toHaveLength(1));
      fireEvent.click(screen.getAllByTestId('task.links.candidate')[0]!);
      return screen.findByTestId('task.links.error');
    };
    // the reverse pair of a "relates to" link is the same link: not retried, the links are read again to show it
    const reads = t.client.of(`GET /v1/tasks/${TASK}/links`).length;
    let error = await pick();
    expect(error).toHaveAttribute('data-code', 'conflict');
    expect(error).toHaveTextContent(
      'already linked this way, or the other way round: a "relates to" link counts in both directions, and a task cannot block or duplicate a task that blocks or duplicates it.',
    );
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/links`)).toHaveLength(reads + 1));
    expect(t.client.of(`POST /v1/tasks/${TASK}/links`)).toHaveLength(1);
    refusal = new HubError('quota_exceeded', 413, { quota: { scope: 'task', limit: 1000 } });
    fireEvent.click(screen.getAllByTestId('task.links.candidate')[0]!);
    await waitFor(() => expect(screen.getByTestId('task.links.error')).toHaveAttribute('data-code', 'link_quota'));
    error = screen.getByTestId('task.links.error');
    expect(error).toHaveTextContent('A task can have at most 1,000 links.');
  });

  it('finds a task by number or title that is not loaded yet, with the count of the tasks searched', async () => {
    const { t, own } = await world();
    const FIFTH = '0190f000-0000-7000-8000-000000000005';
    const fourth = taskRow(t, { task_id: FOURTH, number: 40 }) as TaskRow;
    const fifth = taskRow(t, { task_id: FIFTH, number: 41 }) as TaskRow;
    meta(t, 12, FIFTH, { title: 'Gamma report' });
    const other = taskRow(t, { task_id: OTHER, number: 12 }) as TaskRow;
    // three pages of the workgroup's list: the number 40 and the title "Gamma" are on the second one, held until the
    // test lets it answer
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, async (_body, target) => {
      if (target.includes('before=c2')) return { tasks: [], next_before: null };
      if (target.includes('before=c1')) {
        await held;
        return { tasks: [fourth, fifth], next_before: 'c2' };
      }
      return { tasks: [own, other], next_before: 'c1' };
    });
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [] }));
    show(t, own);
    fireEvent.click(await screen.findByTestId('task.links.open'));
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: '#40' } });
    // while the further page is read: "searching", never "no match"
    expect(await screen.findByTestId('task.links.searching')).toHaveTextContent(
      'Searching the tasks of your workgroups …',
    );
    expect(screen.getByTestId('task.links.candidates')).toHaveAttribute('aria-busy', 'true');
    expect(screen.queryByTestId('task.links.no-match')).toBeNull();
    await act(async () => release());
    await waitFor(() =>
      expect(screen.getAllByTestId('task.links.candidate').map((node) => node.getAttribute('data-task'))).toEqual([
        FOURTH,
      ]),
    );
    // the search stopped at the number's task: four tasks searched, one more page to search
    expect(screen.getByTestId('tasks.search.status')).toHaveTextContent('Searched the 4 most recent tasks.');
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).some((call) => call.target.includes('before=c2'))).toBe(
      false,
    );
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: 'gamma' } });
    await waitFor(() =>
      expect(screen.getAllByTestId('task.links.candidate').map((node) => node.getAttribute('data-task'))).toEqual([
        FIFTH,
      ]),
    );
    // a number no task holds: every page searched, then "no match"
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: '99' } });
    expect(await screen.findByTestId('task.links.no-match')).toHaveTextContent('No task matches.');
    expect(screen.getByTestId('tasks.search.status')).toHaveTextContent('Searched every task.');
  });

  it('starts a search that failed at a further page anew with "Try again"', async () => {
    const { t, own } = await world();
    const fourth = taskRow(t, { task_id: FOURTH, number: 40 }) as TaskRow;
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      if (!target.includes('before=')) return { tasks: [own], next_before: 'c1' };
      if (fail) throw new HubError('unavailable', 503);
      return { tasks: [fourth], next_before: null };
    });
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [] }));
    show(t, own);
    fireEvent.click(await screen.findByTestId('task.links.open'));
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: '#40' } });
    const retry = await screen.findByTestId('tasks.search.status.retry');
    expect(screen.queryByTestId('task.links.candidate')).toBeNull();
    fail = false;
    fireEvent.click(retry);
    expect(await screen.findByTestId('task.links.candidate')).toHaveAttribute('data-task', FOURTH);
    expect(screen.queryByTestId('tasks.search.status.retry')).toBeNull();
  });

  it('says why the hub refused a link: not found, invalid, or an ID of another link (then a new ID)', async () => {
    const { t, own } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [] }));
    let refusal = new HubError('not_found', 404);
    t.client.on(`POST /v1/tasks/${TASK}/links`, () => {
      throw refusal;
    });
    show(t, own);
    fireEvent.click(await screen.findByTestId('task.links.open'));
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: 'alpha' } });
    await waitFor(() => expect(screen.getAllByTestId('task.links.candidate')).toHaveLength(1));
    const pick = async (code: string) => {
      fireEvent.click(screen.getAllByTestId('task.links.candidate')[0]!);
      await waitFor(() => expect(screen.getByTestId('task.links.error')).toHaveAttribute('data-code', code));
      return screen.getByTestId('task.links.error').textContent;
    };
    expect(await pick('not_found')).toBe('The link could not be added: Not found');
    refusal = new HubError('request_invalid', 400);
    expect(await pick('request_invalid')).toBe('The link could not be added: Invalid request');
    refusal = new HubError('id_conflict', 409);
    expect(await pick('id_conflict')).toBe('The link could not be added: Already exists');
    // retried with the same link ID until the hub says the ID is another link's: then a new one
    const ids = t.client.of(`POST /v1/tasks/${TASK}/links`).map((call) => (call.body as { link_id: string }).link_id);
    expect(ids[1]).toBe(ids[0]);
    expect(ids[2]).toBe(ids[0]);
    refusal = new HubError('unavailable', 503);
    await pick('unavailable');
    const next = (t.client.of(`POST /v1/tasks/${TASK}/links`)[3]!.body as { link_id: string }).link_id;
    expect(next).not.toBe(ids[0]);
  });

  it('explains an older hub, a failed reading, and shows links read-only to a reader', async () => {
    const { t, own } = await world();
    // no route for the links: the hub answers 404 while the task itself reads
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: own, sessions: [] }));
    const first = show(t, own);
    expect(await screen.findByTestId('task.links.unsupported')).toBeInTheDocument();
    expect(screen.queryByTestId('task.links.open')).toBeNull();
    first.view.unmount();

    t.client.on(`GET /v1/tasks/${TASK}/links`, () => {
      throw new HubError('unavailable', 503);
    });
    const second = show(t, own);
    expect(await screen.findByTestId('task.links.load-error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('task.links.open')).toBeNull();
    second.view.unmount();

    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({
      links: [link('2804bad6-fe94-7a55-8f18-b2b37e300919', TASK, OTHER, 'duplicates', 'out')],
    }));
    show(t, own, false);
    await waitFor(() => expect(items()).toHaveLength(1));
    expect(screen.queryByTestId('task.links.remove')).toBeNull();
    expect(screen.queryByTestId('task.links.open')).toBeNull();
  });

  it('searches no workgroup where the organization log is not known', async () => {
    const { t } = await world();
    const row = taskRow(t, { org_id: STRANGER }) as TaskRow;
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [] }));
    show(t, row);
    fireEvent.click(await screen.findByTestId('task.links.open'));
    fireEvent.change(screen.getByTestId('task.links.search'), { target: { value: 'alpha' } });
    expect(await screen.findByTestId('task.links.no-match')).toBeInTheDocument();
    await act(async () => undefined);
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`)).toHaveLength(0);
  });

  it('asks for ten links, shows them, and leads to every link with the total of the hub', async () => {
    const { t, own } = await world();
    const others = Array.from(
      { length: 12 },
      (_, index) => `0190f000-0000-7000-8000-000000006${String(index).padStart(3, '0')}`,
    );
    // a hub that ignores the limit answers more: ten are shown all the same
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({
      links: others.map((other, index) => link(`w${index}`, TASK, other, 'relates', 'out', index)),
      next_before: 'c1',
      total: 250,
    }));
    for (const other of others) {
      t.client.on(`GET /v1/tasks/${other}`, () => {
        throw new HubError('not_found', 404);
      });
    }
    show(t, own);
    await waitFor(() => expect(items()).toHaveLength(10));
    expect(t.client.of(`GET /v1/tasks/${TASK}/links`).map((call) => call.target.split('?')[1])).toEqual(['limit=10']);
    const all = screen.getByTestId('task.links.overview.show-all');
    expect(all).toHaveTextContent('Show all 250');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/links`);
    // only the other tasks of the links shown are read
    const read = () => others.filter((other) => t.client.of(`GET /v1/tasks/${other}`).length > 0).length;
    await waitFor(() => expect(read()).toBe(10));
  });

  it('names no link to further links while ten or fewer exist', async () => {
    const { t, own } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({
      links: [link('w0', TASK, OTHER, 'relates', 'out')],
      next_before: null,
      total: 1,
    }));
    show(t, own);
    await waitFor(() => expect(items()).toHaveLength(1));
    expect(screen.queryByTestId('task.links.overview.show-all')).toBeNull();
  });

  it('pulls the titles of the shown links once for the list when it rests, never once per row', async () => {
    const { t, own } = await world();
    const others = Array.from(
      { length: 10 },
      (_, index) => `0190f000-0000-7000-8000-000000007${String(index).padStart(3, '0')}`,
    );
    // the other tasks are known, their titles are not: every link waits for the workgroup's title pages
    putTasks(
      t.store,
      others.map((other) => taskRow(t, { task_id: other }) as TaskRow),
    );
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({
      links: others.map((other, index) => link(`p${index}`, TASK, other, 'relates', 'out', index % 60)),
    }));
    const pages: string[] = [];
    let before = 5000;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
      if (target.includes('kinds=task.meta') && !target.includes('task=')) pages.push(target);
      before -= 100;
      return { events: [], next_before: before, head: 5000 };
    });
    show(t, own);
    await waitFor(() => expect(items()).toHaveLength(10));
    // nothing is pulled while the list is still changing; once it rests, one pull of at most TITLE_PAGES pages
    await waitFor(() => expect(pages.length).toBeGreaterThan(0), { timeout: 3000 });
    await act(async () => new Promise((resolve) => setTimeout(resolve, 1000)));
    expect(pages.length).toBeLessThanOrEqual(TITLE_PAGES);
  });

  it('reads the links again after a refused removal: a link removed elsewhere meanwhile is gone', async () => {
    const { t, own } = await world();
    let links = [
      link('2804bad6-fe94-7a55-8f18-b2b37e300919', TASK, OTHER, 'blocks', 'out', 3),
      link('8a1cee43-6cba-7c14-889a-1883c9d886fc', THIRD, TASK, 'blocks', 'in', 2),
    ];
    t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links }));
    t.client.on(`DELETE /v1/tasks/${TASK}/links/2804bad6-fe94-7a55-8f18-b2b37e300919`, () => {
      // removed by someone else in the meantime
      links = links.filter((item) => item.link_id !== '2804bad6-fe94-7a55-8f18-b2b37e300919');
      throw new HubError('not_found', 404);
    });
    show(t, own);
    await waitFor(() => expect(items()).toHaveLength(2));
    const reads = t.client.of(`GET /v1/tasks/${TASK}/links`).length;
    fireEvent.click(within(items()[0]!).getByTestId('task.links.remove'));
    expect(await screen.findByTestId('task.links.remove-error')).toHaveAttribute('data-code', 'not_found');
    await waitFor(() => expect(items()).toHaveLength(1));
    expect(t.client.of(`GET /v1/tasks/${TASK}/links`)).toHaveLength(reads + 1);
    expect(items()[0]).toHaveAttribute('data-task', THIRD);
  });
});
