// U-WEB-task-queue-page (ADR-083 section 3; calm pages C4): the full list of the waiting instructions of a task - read
// page by page behind the `scope_seq` the hub names, "Withdraw" of an own instruction with the range read again, a
// failed further page said above the list and read again, a failed first read instead of the list.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { QueueScreen } from '../../../src/ui/screens/task/QueueScreen';
import { taskRow } from '../../core/tasks/world';
import { readOn, toEnd } from '../reach';
import { meta, mountPath, TASK, ticketWorld } from '../ticketing-kit';

afterEach(() => vi.restoreAllMocks());

const QUEUE = `GET /v1/tasks/${TASK}/queue`;
const waiting = (event: string, author: string, seq: number, state = 'waiting') => ({
  event_id: event,
  author_id: author,
  via_agent: false,
  scope_seq: seq,
  received_at: '2026-11-24T10:00:00.000Z',
  session_id: '0190f000-0000-7000-8000-0000000000d1',
  device_id: null,
  state,
});

async function world() {
  const { t } = await ticketWorld();
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow]);
  meta(t, 10, TASK, { title: 'Own task' });
  return t;
}

const show = (t: Awaited<ReturnType<typeof world>>) =>
  mountPath(t, '/o/:org/t/:task/queue', <QueueScreen />, `/o/${t.org}/t/${TASK}/queue`);
const items = () => screen.getAllByTestId('chat.queue.item');

describe('the full list of the waiting instructions of a task', () => {
  it('reads the pages behind the cursor and says a failed further page with Read again', async () => {
    const t = await world();
    let fail = true;
    t.client.on(QUEUE, (_body, target) => {
      if (!target.includes('after='))
        return {
          prompts: Array.from({ length: 100 }, (_, n) => waiting(`e${n}`, 'someone', n + 1)),
          next_after: 100,
          total: 101,
          withdrawals: [],
        };
      if (fail) throw new HubError('unavailable', 503);
      return { prompts: [waiting('last', 'someone', 101)], next_after: null, total: 101, withdrawals: [] };
    });
    show(t);
    await waitFor(() => expect(items().length).toBeGreaterThan(0));
    expect(screen.getByTestId('task.queue.page.title')).toHaveTextContent('Waiting instructions of Own task');
    // the end is watched once the page is settled
    await waitFor(() => toEnd('task.queue.page.rows'));
    await waitFor(() => readOn('task.queue.page.rows'));
    const failed = await screen.findByTestId('task.queue.page.more-failed');
    expect(failed).toHaveTextContent('The waiting instructions could not be read');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.queue.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.queue.page.more-failed')).toBeNull());
    expect(t.client.of(QUEUE).map((call) => call.target.split('?')[1])).toEqual([
      'limit=100',
      'limit=100&after=100',
      'limit=100&after=100',
    ]);
  });

  it('withdraws an own instruction and reads the list again', async () => {
    const t = await world();
    let prompts = [waiting('e1', t.me.id, 1), waiting('e2', 'someone', 2)];
    t.client.on(QUEUE, () => ({ prompts, next_after: null, total: prompts.length, withdrawals: [] }));
    t.client.on(`POST /v1/tasks/${TASK}/prompts/e1/withdraw`, () => {
      prompts = prompts.slice(1);
      return { state: 'withdrawn' };
    });
    show(t);
    await waitFor(() => expect(items()).toHaveLength(2));
    expect(within(items()[1]!).queryByTestId('chat.queue.withdraw')).toBeNull();
    await act(async () => fireEvent.click(within(items()[0]!).getByTestId('chat.queue.withdraw')));
    await waitFor(() => expect(items()).toHaveLength(1));
    expect(items()[0]).toHaveAttribute('data-event', 'e2');
  });

  it('says a failed first read instead of the list, then that nothing waits', async () => {
    const t = await world();
    let fail = true;
    t.client.on(QUEUE, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { prompts: [], next_after: null, total: 0, withdrawals: [] };
    });
    show(t);
    const failed = await screen.findByTestId('task.queue.page.failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.queue.page.failed.retry'));
    await waitFor(() => expect(screen.getByTestId('task.queue.page.empty')).toHaveTextContent('No instruction waits.'));
  });
});
