// The task list ordered by a head (`TaskCardList`, 06-web.md section 12.4): the head orders all loaded tasks, so whoever
// goes down the list and back, by scrolling or by the Tab key, sees every one of them and comes back to the first. The
// frame of the table is laid out here: rows of 40 px in a view of 120 px, whose ends the browser would report.
import { act, fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TaskCardList } from '../../src/ui/screens/tasks/TaskCardTable';
import type { TaskItemData } from '../../src/ui/screens/tasks/TaskItem';
import { taskRow, taskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const TASKS = 30;
const MOST = 20;
const ROW = 40;
const VIEW = 120;

const rows = () => [...document.querySelectorAll<HTMLElement>('[data-key]')];
const frame = () => document.querySelector<HTMLElement>('[data-capped]')!;
const deepest = () => Math.max(0, rows().length * ROW - VIEW);
const scrollTo = (top: number) => {
  frame().scrollTop = Math.min(deepest(), Math.max(0, top));
};
const box = (top: number, height: number) => ({ top, bottom: top + height, height }) as DOMRect;

/** What an observer was last told of its target; undefined before the first report. */
interface Watching {
  readonly report: IntersectionObserverCallback;
  target?: Element;
  near?: boolean;
}
let watching: Watching[] = [];

/** Reports the ends as the browser does, until the list changes no more. */
async function settle(): Promise<void> {
  for (let round = 0; round < 50; round += 1) {
    const due = watching.filter((one) => {
      const { top, bottom } = one.target!.getBoundingClientRect();
      const near = bottom > -VIEW / 2 && top < VIEW * 1.5;
      if (one.near === near) return false;
      one.near = near;
      return true;
    });
    if (due.length === 0) return;
    await act(async () => {
      for (const { report, near } of due)
        report([{ isIntersecting: near } as IntersectionObserverEntry], null as never);
    });
    expect(rows().length).toBeLessThanOrEqual(MOST + 1);
  }
  throw new Error('the list moves on without the reader');
}

beforeEach(() => {
  watching = [];
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      readonly one: Watching;
      constructor(report: IntersectionObserverCallback) {
        this.one = { report };
      }
      observe(target: Element) {
        this.one.target = target;
        watching.push(this.one);
      }
      disconnect() {
        watching = watching.filter((other) => other !== this.one);
      }
    },
  );
  const style = document.createElement('style');
  style.textContent = '[data-capped] { overflow-y: auto }';
  document.head.append(style);
  vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockImplementation(() => rows().length * ROW);
  vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(VIEW);
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    const at = rows().indexOf(this as HTMLElement);
    return at < 0 ? box(0, VIEW) : box(at * ROW - frame().scrollTop, ROW);
  });
  Element.prototype.scrollBy = ((_left: number, top: number) => scrollTo(frame().scrollTop + top)) as never;
  return () => {
    style.remove();
    Reflect.deleteProperty(Element.prototype, 'scrollBy');
  };
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

/** A click on the head of the titles: the first orders by them, each further one turns the order round. */
async function turn(): Promise<void> {
  const head = screen.getAllByTestId('tasks.card-table.sort').find((one) => one.dataset.column === 'title')!;
  await act(async () => void fireEvent.click(head));
  await settle();
}

/** The list of thirty tasks the hub sends in an order of its own, ordered by their title. */
async function ordered(direction: 'ascending' | 'descending'): Promise<readonly string[]> {
  const t = await taskWorld();
  const name = (at: number) => `Task ${at}`;
  const items = Array.from({ length: TASKS }, (_, at): TaskItemData => {
    const title = name((at * 7) % TASKS);
    return {
      org: 'o',
      row: taskRow({ org: 'o', wg: 'w', me: { id: 'u' } as never }, { task_id: title }),
      title: { status: 'verified', text: title },
      owner: 'Ada',
      workgroup: 'Default',
      now: 0,
    } as TaskItemData;
  });
  const paging = { hasMore: false, loading: false, failed: false, loadMore: vi.fn() };
  const list = <TaskCardList listId="tasks.overview" items={items} page={10} maxRows={MOST} paging={paging} />;
  mount(t, [{ path: '/', element: list }], '/');
  await settle();
  await turn();
  if (direction === 'descending') await turn();
  const all = Array.from({ length: TASKS }, (_, at) => name(at));
  return direction === 'descending' ? all.reverse() : all;
}

const inView = () =>
  rows()
    .filter((row) => {
      const { top, bottom } = row.getBoundingClientRect();
      return bottom > 0 && top < VIEW;
    })
    .map((row) => row.dataset.task!);

describe.each(['ascending', 'descending'] as const)('the task list ordered by a head, %s', (direction) => {
  it('shows every task to a reader who scrolls down and back, the first one at the top again', async () => {
    const all = await ordered(direction);
    expect(inView()[0]).toBe(all[0]);
    /** Scrolls row by row until the frame stands still; what came into view on the way. */
    const go = async (by: number) => {
      const seen = new Set(inView());
      for (let step = 0; step < 200; step += 1) {
        const before = `${frame().scrollTop} ${inView().join()}`;
        scrollTo(frame().scrollTop + by);
        await settle();
        for (const task of inView()) seen.add(task);
        if (before === `${frame().scrollTop} ${inView().join()}`) break;
      }
      return seen;
    };
    expect((await go(ROW)).size).toBe(TASKS);
    expect(inView().at(-1)).toBe(all.at(-1));
    expect((await go(-ROW)).size).toBe(TASKS);
    expect(frame().scrollTop).toBe(0);
    expect(inView()[0]).toBe(all[0]);
  });

  it('brings the focus to every task with the Tab key, and back to the first one', async () => {
    const all = await ordered(direction);
    const user = userEvent.setup();
    const focused = () => (document.activeElement as HTMLElement).closest<HTMLElement>('[data-key]')?.dataset.task;
    /** The browser scrolls the focused row into view. */
    const follow = async () => {
      const top = rows().findIndex((row) => row.contains(document.activeElement)) * ROW;
      if (top >= 0) scrollTo(Math.min(top, Math.max(frame().scrollTop, top + ROW - VIEW)));
      await settle();
    };
    const go = async (shift: boolean) => {
      const seen: string[] = [];
      for (let step = 0; step < 300; step += 1) {
        await user.tab({ shift });
        await follow();
        const task = focused();
        if (task === undefined && seen.length > 0) break;
        if (task !== undefined && task !== seen.at(-1)) seen.push(task);
      }
      return seen;
    };
    expect(await go(false)).toEqual(all);
    expect(await go(true)).toEqual([...all].reverse());
  });

  it('shows the first task of the other order to a reader who turns it round while scrolled', async () => {
    const all = await ordered(direction);
    scrollTo(deepest());
    await settle();
    scrollTo(deepest());
    await settle();
    expect(inView()).not.toContain(all[0]);
    await turn();
    expect(frame().scrollTop).toBe(0);
    expect(inView()[0]).toBe(all.at(-1));
  });
});
