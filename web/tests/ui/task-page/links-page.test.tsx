// U-WEB-task-links-page (ADR-455 section 4; calm pages C4): the full list of the links of a task - read page by page
// with the cursor of the hub, each row with the other task and "Remove" for a writer, the search over what the rows
// say, a failed further page said above the list and read again, a failed first read instead of the list, an older hub.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { setPage } from '../../../src/core/store/slices/pages';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { titleList } from '../../../src/core/tasks/list';
import { pagesKey } from '../../../src/core/tasks/pages';
import { LinksScreen } from '../../../src/ui/screens/task/LinksScreen';
import { taskRow } from '../../core/tasks/world';
import { readOn, toEnd } from '../reach';
import { meta, mountPath, OTHER, TASK, ticketWorld } from '../ticketing-kit';

afterEach(() => vi.restoreAllMocks());

const LINKS = `GET /v1/tasks/${TASK}/links`;
const other = (n: number) => `0190f000-0000-7000-8000-000000006${String(n).padStart(3, '0')}`;
const link = (id: string, to: string, kind = 'relates') => ({
  link_id: id,
  from_task_id: TASK,
  to_task_id: to,
  kind,
  created_by: null,
  created_at: '2026-11-21T12:00:00.000Z',
  direction: 'out',
});

async function world() {
  const { t } = await ticketWorld();
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow, taskRow(t, { task_id: OTHER, number: 12 }) as TaskRow]);
  meta(t, 10, TASK, { title: 'Own task' });
  meta(t, 11, OTHER, { title: 'Alpha invoices' });
  for (let n = 0; n < 101; n += 1)
    t.client.on(`GET /v1/tasks/${other(n)}`, () => {
      throw new HubError('not_found', 404);
    });
  return t;
}

const show = (t: Awaited<ReturnType<typeof world>>, query = '') =>
  mountPath(t, '/o/:org/t/:task/links', <LinksScreen />, `/o/${t.org}/t/${TASK}/links${query}`);
const items = () => screen.getAllByTestId('task.links.item');

describe('the full list of the links of a task', () => {
  it('reads the pages by the cursor and says a failed further page with Read again', async () => {
    const t = await world();
    let fail = true;
    t.client.on(LINKS, (_body, target) => {
      if (!target.includes('before='))
        return { links: Array.from({ length: 100 }, (_, n) => link(`l${n}`, other(n))), next_before: 'c1', total: 101 };
      if (fail) throw new HubError('unavailable', 503);
      return { links: [link('last', other(100))], next_before: null, total: 101 };
    });
    show(t);
    await waitFor(() => expect(items().length).toBeGreaterThan(0));
    expect(screen.getByTestId('task.links.page.title')).toHaveTextContent('Links of Own task');
    expect(screen.getByTestId('task.links.page.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    // the end is watched once the page is settled
    await waitFor(() => toEnd('task.links.page.rows'));
    await waitFor(() => readOn('task.links.page.rows'));
    const failed = await screen.findByTestId('task.links.page.more-failed');
    expect(failed).toHaveTextContent('The links could not be read');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.links.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.links.page.more-failed')).toBeNull());
    expect(t.client.of(LINKS).map((call) => call.target.split('?')[1])).toEqual([
      'limit=100',
      'limit=100&before=c1',
      'limit=100&before=c1',
    ]);
  });

  it('finds a link by the title of its other task and removes it', async () => {
    const t = await world();
    let links = [link('a', OTHER, 'blocks'), link('b', other(1))];
    t.client.on(LINKS, () => ({ links, next_before: null, total: links.length }));
    t.client.on(`DELETE /v1/tasks/${TASK}/links/a`, () => {
      links = links.filter((item) => item.link_id !== 'a');
      return {};
    });
    show(t);
    await waitFor(() => expect(items()).toHaveLength(2));
    const linked = items().find((item) => item.dataset.task === OTHER)!;
    await waitFor(() => expect(within(linked).getByTestId('task.links.other')).toHaveTextContent('#12 Alpha invoices'));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'invoices' } });
    await waitFor(() => expect(items()).toHaveLength(1));
    await act(async () => fireEvent.click(screen.getByTestId('task.links.remove')));
    await waitFor(() => expect(screen.queryByTestId('task.links.item')).toBeNull());
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: '' } });
    await waitFor(() => expect(items()).toHaveLength(1));
    expect(items()[0]).toHaveAttribute('data-task', other(1));
  });

  it('says a refused removal above the links and reads them again', async () => {
    const t = await world();
    t.client.on(LINKS, () => ({ links: [link('a', OTHER), link('b', other(1))], next_before: null, total: 2 }));
    t.client.on(`DELETE /v1/tasks/${TASK}/links/a`, () => {
      throw new HubError('forbidden', 403);
    });
    show(t);
    await waitFor(() => expect(items()).toHaveLength(2));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'invoices' } });
    await waitFor(() => expect(items().map((item) => item.dataset.task)).toEqual([OTHER]));
    fireEvent.click(screen.getByTestId('task.links.remove'));
    const refused = await screen.findByTestId('task.links.remove-error');
    expect(refused).toHaveAttribute('data-code', 'forbidden');
    expect(refused).toHaveTextContent('No access');
    // still there; the search still knows which link matches
    await waitFor(() => expect(t.client.of(LINKS)).toHaveLength(2));
    await waitFor(() => expect(screen.getByTestId('task.links.remove')).toBeEnabled());
    expect(items().map((item) => item.dataset.task)).toEqual([OTHER]);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: '' } });
    await waitFor(() => expect(items()).toHaveLength(2));
  });

  it('orders the links by the name of the other task on demand', async () => {
    const t = await world();
    putTasks(t.store, [taskRow(t, { task_id: other(1), number: 13 }) as TaskRow]);
    meta(t, 12, other(1), { title: 'Beta payroll' });
    const links = [link('a', other(1)), link('b', other(2)), link('c', OTHER)];
    t.client.on(LINKS, () => ({ links, next_before: null, total: 3 }));
    show(t, '?sort=name');
    // the task this reader may not read has no name and stands last
    await waitFor(() => expect(items().map((item) => item.dataset.task)).toEqual([OTHER, other(1), other(2)]));
  });

  it('keeps a link in the search while its task cannot be read, says so and reads it again', async () => {
    const t = await world();
    let fail = true;
    t.client.on(`GET /v1/tasks/${other(1)}`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { task: taskRow(t, { task_id: other(1), number: 13 }), sessions: [] };
    });
    meta(t, 12, other(1), { title: 'Beta payroll' });
    t.client.on(LINKS, () => ({ links: [link('a', OTHER), link('b', other(1))], next_before: null, total: 2 }));
    show(t);
    await waitFor(() => expect(items()).toHaveLength(2));
    expect(screen.queryByTestId('task.links.page.titles-failed')).toBeNull();
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'payroll' } });
    // the search does not know the title: it says so and drops only the link it knows not to match
    const failed = await screen.findByTestId('task.links.page.titles-failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    await waitFor(() => expect(items().map((item) => item.dataset.task)).toEqual([other(1)]));
    expect(screen.queryByTestId('task.links.page.none')).toBeNull();
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.links.page.titles-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.links.page.titles-failed')).toBeNull());
    await waitFor(() => expect(items()[0]).toHaveTextContent('#13 Beta payroll'));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'nowhere' } });
    expect(await screen.findByTestId('task.links.page.none')).toBeInTheDocument();
  });

  it('says no failure of a search that ended before its answer in the next one, which reads the task itself', async () => {
    const t = await world();
    let refusals: (() => void)[] = [];
    t.client.on(
      `GET /v1/tasks/${other(1)}`,
      () => new Promise((_, reject) => refusals.push(() => reject(new HubError('unavailable', 503)))),
    );
    /** The hub refuses every read that waits. */
    const refuse = () =>
      act(async () => {
        const waiting = refusals;
        refusals = [];
        for (const one of waiting) one();
        await new Promise((resolve) => setTimeout(resolve));
      });
    const search = (value: string) => fireEvent.change(screen.getByRole('searchbox'), { target: { value } });
    t.client.on(LINKS, () => ({ links: [link('a', OTHER), link('b', other(1))], next_before: null, total: 2 }));
    show(t);
    await waitFor(() => expect(items()).toHaveLength(2));
    search('payroll');
    await waitFor(() => expect(items().map((item) => item.dataset.task)).toEqual([other(1)]));
    search('');
    await waitFor(() => expect(items()).toHaveLength(2));
    await refuse();
    search('payroll');
    await waitFor(() => expect(items().map((item) => item.dataset.task)).toEqual([other(1)]));
    expect(screen.queryByTestId('task.links.page.titles-failed')).toBeNull();
    await waitFor(() => expect(refusals.length).toBeGreaterThan(0));
    await refuse();
    expect(await screen.findByTestId('task.links.page.titles-failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('keeps a link in the search while only the title of its task cannot be read, says so and reads it again', async () => {
    const t = await world();
    // the task itself is known; its title is not
    putTasks(t.store, [taskRow(t, { task_id: other(1), number: 13 }) as TaskRow]);
    let fail = true;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      if (fail) throw new HubError('unavailable', 503);
      meta(t, 12, other(1), { title: 'Beta payroll' });
      return { events: [], next_before: null, head: 12 };
    });
    t.client.on(LINKS, () => ({ links: [link('a', OTHER), link('b', other(1))], next_before: null, total: 2 }));
    show(t);
    await waitFor(() => expect(items()).toHaveLength(2));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'payroll' } });
    const failed = await screen.findByTestId('task.links.page.titles-failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    await waitFor(() => expect(items().map((item) => item.dataset.task)).toEqual([other(1)]));
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.links.page.titles-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.links.page.titles-failed')).toBeNull());
    await waitFor(() => expect(items()[0]).toHaveTextContent('#13 Beta payroll'));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'nowhere' } });
    expect(await screen.findByTestId('task.links.page.none')).toBeInTheDocument();
  });

  /** A world whose title of the second link is not read yet; the title pages come from `answer`, by their `before`. */
  async function untitled(
    answer: (
      before: number,
      read: number,
      t: Awaited<ReturnType<typeof world>>,
    ) => number | null | Promise<number | null>,
    query = '',
  ) {
    const t = await world();
    putTasks(t.store, [taskRow(t, { task_id: other(1), number: 13 }) as TaskRow]);
    let reads = 0;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, async (_body, target) => {
      const next = await answer(Number(new URLSearchParams(target.split('?')[1]).get('before')), (reads += 1), t);
      if (next === null) meta(t, 12, other(1), { title: 'Beta payroll' });
      return { events: [], next_before: next, head: 5000 };
    });
    t.client.on(LINKS, () => ({ links: [link('a', OTHER), link('b', other(1))], next_before: null, total: 2 }));
    const { view } = show(t, query);
    await waitFor(() => expect(items()).toHaveLength(2));
    return { t, view, reads: () => reads };
  }

  it('reads no title pages after the pull under way once the page is left', async () => {
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    // the order by name needs every title, as a search does: a pull that gets further is followed by the next one
    const { view, reads } = await untitled(async (_before, read) => {
      if (read === 1) await held;
      return 5000 - read * 100;
    }, '?sort=name');
    await waitFor(() => expect(reads()).toBe(1), { timeout: 5000 });
    view.unmount();
    release();
    await waitFor(() => expect(reads()).toBe(10), { timeout: 5000 });
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(reads()).toBe(10);
  }, 20_000);

  it('reads the title pages on while a search misses a title, past what one pull reads', async () => {
    const { reads } = await untitled((_before, read) => (read < 25 ? 5000 - read * 100 : null));
    // without a search one pull is enough: ten pages
    await waitFor(() => expect(reads()).toBe(10), { timeout: 5000 });
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(reads()).toBe(10);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'nowhere' } });
    // the link stays while its title is not known, and goes once it is
    await waitFor(() => expect(items().map((item) => item.dataset.task)).toEqual([other(1)]));
    expect(await screen.findByTestId('task.links.page.none', {}, { timeout: 5000 })).toBeInTheDocument();
    expect(reads()).toBe(25);
    expect(screen.queryByTestId('task.links.page.titles-failed')).toBeNull();
  }, 20_000);

  it('says that a title is missing once the title pages get no further, and tries again', async () => {
    let stuck = true;
    const { reads } = await untitled((before, _read, t) => {
      if (!stuck) return null;
      // the store drops what this page brought: the next read starts above it again
      const list = titleList(t.org, t.wg);
      if (before === 4000)
        setPage(t.store, pagesKey(list), { status: 'ready', list: { scope: t.wg, query: list.query }, before: 4500 });
      return Math.min(before - 1, 4000);
    });
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'payroll' } });
    const failed = await screen.findByTestId('task.links.page.titles-failed', {}, { timeout: 5000 });
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(items().map((item) => item.dataset.task)).toEqual([other(1)]);
    const before = reads();
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(reads()).toBe(before);
    stuck = false;
    fireEvent.click(within(failed).getByTestId('task.links.page.titles-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.links.page.titles-failed')).toBeNull(), { timeout: 5000 });
    await waitFor(() => expect(items()[0]).toHaveTextContent('#13 Beta payroll'));
  }, 20_000);

  it('takes the failure back once another read brought the linked task', async () => {
    const t = await world();
    t.client.on(`GET /v1/tasks/${other(1)}`, () => {
      throw new HubError('unavailable', 503);
    });
    meta(t, 12, other(1), { title: 'Beta payroll' });
    t.client.on(LINKS, () => ({ links: [link('a', OTHER), link('b', other(1))], next_before: null, total: 2 }));
    show(t);
    await waitFor(() => expect(items()).toHaveLength(2));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'nowhere' } });
    expect(await screen.findByTestId('task.links.page.titles-failed')).toBeInTheDocument();
    await waitFor(() => expect(items().map((item) => item.dataset.task)).toEqual([other(1)]));
    act(() => putTasks(t.store, [taskRow(t, { task_id: other(1), number: 13 }) as TaskRow]));
    await waitFor(() => expect(screen.queryByTestId('task.links.page.titles-failed')).toBeNull());
    expect(await screen.findByTestId('task.links.page.none')).toBeInTheDocument();
  });

  it('says a failed first read instead of the list, then no links, and an older hub in its own words', async () => {
    const t = await world();
    let failure: HubError | null = new HubError('unavailable', 503);
    t.client.on(LINKS, () => {
      if (failure !== null) throw failure;
      return { links: [], next_before: null, total: 0 };
    });
    const page = show(t);
    const failed = await screen.findByTestId('task.links.page.failed');
    expect(screen.queryByTestId('task.links.page.empty')).toBeNull();
    failure = null;
    fireEvent.click(within(failed).getByTestId('task.links.page.failed.retry'));
    await waitFor(() => expect(screen.getByTestId('task.links.page.empty')).toHaveTextContent('No links.'));
    page.view.unmount();
    failure = new HubError('not_found', 404);
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t, { number: 7 }), sessions: [] }));
    show(t);
    expect(await screen.findByTestId('task.links.page.unsupported')).toHaveTextContent('does not support links');
  });
});
