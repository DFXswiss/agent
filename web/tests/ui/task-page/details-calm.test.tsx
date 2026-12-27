// U-WEB-task-details-calm (calm pages C3/C6, ADR-796; ADR-906 section 10; WM-17): the landing view of the detail
// column lists no more than 10 repeated rows - neither a list's items, nor siblings of one kind, nor choices of one
// picker - for a writer in a large organization with many watchers and work logs. A picker of a person ("Add a
// watcher") opens only on request; its bounded rows are the opened panel's, never the landing view's.
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { putReaders } from '../../../src/core/store/slices/readers';
import { selectDirectory } from '../../../src/core/tasks/directory';
import type { WorkRow } from '../../../src/core/work/naming';
import { DetailColumn } from '../../../src/ui/screens/task/work/DetailColumn';
import { setSwitch, TOPIC } from '../../core/work/fixtures';
import { taskWorld } from '../../core/tasks/world';
import { appStandIn } from '../app-stand-in';
import { mountWork, type WorkWorld } from '../work/world';
import { named, stored, TASK } from './kit';

/** People a test adds to those who read the workgroup (a large organization). */
const more = vi.hoisted(() => ({ people: [] as string[] }));

vi.mock('../../../src/core/work/watchers', async (original) => {
  const real = await original<typeof import('../../../src/core/work/watchers')>();
  return {
    ...real,
    nameable: (...args: Parameters<typeof real.nameable>) => [...real.nameable(...args), ...more.people],
  };
});

afterEach(() => {
  cleanup();
  more.people = [];
});

/** The most rows of the calm bound (C3 of `e2e/volume/calm.ts`, `MAX_ROWS`). */
const MAX_ROWS = 10;

/** What is a list by its markup (C3 of the calm guard), and the groups of choices of a picker. */
const LISTS =
  'ul, ol, tbody, [role="list"], [role="rowgroup"], [data-calm-list], [role="listbox"], [role="radiogroup"]';

/**
 * The largest group of repeated rows under `root`, as the calm guard counts them on a page (C3) without a layout: the
 * direct items of a list (or the rows it says it shows), siblings that share one `data-testid` (an item's ID or number in
 * it names the same kind), and the choices of one picker - radio and check boxes of one name, options of one listbox.
 */
function repeatedRows(root: HTMLElement): { readonly rows: number; readonly where: string } {
  let best = { rows: 0, where: '' };
  const take = (rows: number, where: string) => {
    if (rows > best.rows) best = { rows, where };
  };
  for (const list of root.querySelectorAll<HTMLElement>(LISTS)) {
    take(
      Math.max(list.children.length, Number(list.dataset.shown) || 0),
      `list ${list.dataset.testid ?? list.tagName}`,
    );
  }
  const siblings = new Map<string, number>();
  const parents = new Map<Element, number>();
  for (const item of root.querySelectorAll<HTMLElement>('[data-testid]')) {
    const parent = item.parentElement!;
    if (!parents.has(parent)) parents.set(parent, parents.size);
    const kind = item.dataset
      .testid!.replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/g, '*')
      .replace(/([.:-])\d+$/, '$1*');
    const key = `${parents.get(parent)}|${kind}`;
    siblings.set(key, (siblings.get(key) ?? 0) + 1);
    take(siblings.get(key)!, `siblings ${kind}`);
  }
  const choices = new Map<string, number>();
  for (const input of root.querySelectorAll<HTMLInputElement>('input[type="radio"], input[type="checkbox"]')) {
    const key = `input ${input.name}`;
    choices.set(key, (choices.get(key) ?? 0) + 1);
    take(choices.get(key)!, key);
  }
  for (const box of root.querySelectorAll<HTMLElement>('[role="listbox"], [role="menu"]')) {
    take(box.querySelectorAll('[role="option"], [role="menuitem"], [role="menuitemradio"]').length, 'options');
  }
  return best;
}

const id = (n: number) => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`;
const time = { original: 28800, remaining: 21600, spent: 3600 };

describe('the detail column of a writer in a large organization (C3/C6)', () => {
  it('lists no more than 10 repeated choice rows on its landing view; the picker of a person opens on request', async () => {
    const base = await taskWorld({ member: true });
    setSwitch(base.store, true);
    const t: WorkWorld = { ...base, app: appStandIn({ store: base.store, tasks: base.context }) };
    named(t);
    const row = stored(t, { topic_id: TOPIC, time }) as WorkRow;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
    putReaders(t.store, [{ task_id: TASK, watching: true }]);
    // 31 people read the workgroup beside the writer, 200 watch the task, the task has 250 work logs
    more.people = Array.from({ length: 30 }, (_, n) => id(800 + n));
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, (_body, target) => {
      const limit = Number(new URL(target, 'https://hub.test').searchParams.get('limit'));
      return {
        watchers: more.people
          .slice(0, limit)
          .map((user) => ({ user_id: user, since: '2026-12-11T10:00:00.000Z', source: 'manual' })),
        next_before: 'more',
        total: 200,
      };
    });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, (_body, target) => {
      const limit = Number(new URL(target, 'https://hub.test').searchParams.get('limit'));
      return {
        worklogs: Array.from({ length: limit }, (_, n) => ({
          worklog_id: id(n + 1),
          user_id: t.me.id,
          started_at: '2026-12-14T08:00:00.000Z',
          seconds: 3600,
          created_at: '2026-12-14T10:00:00.000Z',
          created_by: t.me.id,
          voided_at: null,
          voided_by: null,
          replaces_id: null,
        })),
        next_before: 'more',
        time,
      };
    });
    mountWork(t, <DetailColumn row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />);
    // every section has read what it shows: the watchers, the logs and the people of the organization
    await waitFor(() => expect(screen.getByTestId('task.watchers.count')).toHaveTextContent('200'));
    await waitFor(() => expect(screen.getAllByTestId('task.time.log.item').length).toBeGreaterThan(0));
    await waitFor(() => expect(screen.getByTestId('task.watchers.add')).toBeInTheDocument());
    const column = screen.getByTestId('task.detail');
    const landing = repeatedRows(column);
    expect(landing.rows, landing.where).toBeLessThanOrEqual(MAX_ROWS);
    expect(screen.queryAllByTestId('task.watchers.add.person.choice')).toHaveLength(0);
    // on request the picker shows its bounded rows (at most ten, a search beyond) - the opened panel, not the landing view
    fireEvent.click(screen.getByTestId('task.watchers.add.open'));
    expect(await screen.findAllByTestId('task.watchers.add.person.choice')).toHaveLength(10);
    expect(repeatedRows(column).rows).toBe(10);
  });
});
