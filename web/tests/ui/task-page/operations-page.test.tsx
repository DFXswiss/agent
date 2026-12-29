// U-WEB-task-operations-page (06-web.md section 5.4; calm pages C4): the full list of the operations of a task - read
// page by page behind the hub's cursor, no operation shown that the read range has not reached, the search over the
// operation and its state, the detail opened on the page's own address, a failed further page said above the list and
// read again, a failed first read instead of the list.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { type OperationRow, putOperations } from '../../../src/core/store/slices/operations';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { OperationsScreen } from '../../../src/ui/screens/task/OperationsScreen';
import { taskRow } from '../../core/tasks/world';
import { readOn, toEnd } from '../reach';
import { meta, mountPath, TASK, ticketWorld } from '../ticketing-kit';

afterEach(() => vi.restoreAllMocks());

const OPERATIONS = `GET /v1/tasks/${TASK}/operations`;
const at = (n: number) => new Date(Date.UTC(2026, 10, 20) + n * 1000).toISOString();

async function world() {
  const { t } = await ticketWorld();
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow]);
  meta(t, 10, TASK, { title: 'Own task' });
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return t;
}

type World = Awaited<ReturnType<typeof world>>;

const operation = (t: World, n: number, overrides: Partial<OperationRow> = {}): OperationRow => ({
  operation_id: `op-${n}`,
  org_id: t.org,
  wg_id: t.wg,
  task_id: TASK,
  session_id: '0190f000-0000-7000-8000-0000000000e1',
  device_id: '0190f000-0000-7000-8000-0000000000d1',
  actor_id: t.me.id,
  type: 'github.push',
  state: 'succeeded',
  error_code: null,
  retryable: false,
  duplicate_of: null,
  attempt: 1,
  params_event_id: null,
  result_event_id: null,
  created_at: at(n),
  decided_at: null,
  started_at: null,
  finished_at: null,
  ...overrides,
});

const show = (t: World) =>
  mountPath(t, '/o/:org/t/:task/operations', <OperationsScreen />, `/o/${t.org}/t/${TASK}/operations`);
const items = () => screen.getAllByTestId('operations.item');

describe('the full list of the operations of a task', () => {
  it('reads the pages behind the cursor and says a failed further page with Read again', async () => {
    const t = await world();
    // a card of the chat loaded an old one: it stands in the list only once the read range has reached it
    act(() => putOperations(t.store, [operation(t, 0)]));
    let fail = true;
    t.client.on(OPERATIONS, (_body, target) => {
      if (!target.includes('before='))
        return {
          operations: Array.from({ length: 100 }, (_, n) => operation(t, 101 - n)),
          next_before: 'c1',
          total: 102,
        };
      if (fail) throw new HubError('unavailable', 503);
      return { operations: [operation(t, 1), operation(t, 0)], next_before: null, total: 102 };
    });
    show(t);
    await waitFor(() => expect(items()[0]).toHaveAttribute('data-operation', 'op-101'));
    expect(screen.getByTestId('task.operations.page.title')).toHaveTextContent('Operations of Own task');
    expect(screen.getByTestId('task.operations.page.rows')).toHaveAttribute('data-total', '100');
    // the end is watched once the page is settled
    await waitFor(() => toEnd('task.operations.page.rows'));
    await waitFor(() => readOn('task.operations.page.rows'));
    const failed = await screen.findByTestId('task.operations.page.more-failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.operations.page.more-failed.retry'));
    await waitFor(() => expect(screen.getByTestId('task.operations.page.rows')).toHaveAttribute('data-total', '102'));
    expect(screen.queryByTestId('task.operations.page.more-failed')).toBeNull();
    expect(t.client.of(OPERATIONS).map((call) => call.target.split('?')[1])).toEqual([
      'limit=100',
      'limit=100&before=c1',
      'limit=100&before=c1',
    ]);
  });

  it('keeps the rows beside a failed read after a reconnect and reads the list again from its start', async () => {
    const t = await world();
    let fail = false;
    t.client.on(OPERATIONS, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { operations: [operation(t, 2), operation(t, 1)], next_before: 'c1', total: 12 };
    });
    show(t);
    await waitFor(() => expect(items()).toHaveLength(2));
    fail = true;
    // every (re)connect of the live channel counts the round up
    act(() => t.store.update('operations', (operations) => ({ ...operations, round: operations.round + 1 })));
    const failed = await screen.findByTestId('task.operations.page.more-failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(items()).toHaveLength(2);
    fail = false;
    const asked = t.client.of(OPERATIONS).length;
    fireEvent.click(within(failed).getByTestId('task.operations.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.operations.page.more-failed')).toBeNull());
    expect(t.client.of(OPERATIONS)[asked]!.target.split('?')[1]).toBe('limit=100');
  });

  it('opens an operation on its own address and closes it', async () => {
    const t = await world();
    t.client.on(OPERATIONS, () => ({ operations: [operation(t, 1)], next_before: null, total: 1 }));
    t.client.on('GET /v1/operations/op-1', () => ({ operation: operation(t, 1), transitions: [] }));
    show(t);
    await waitFor(() => expect(items()).toHaveLength(1));
    fireEvent.click(within(items()[0]!).getByTestId('operations.menu.more'));
    fireEvent.click(within(items()[0]!).getByTestId('operations.open'));
    const detail = await screen.findByTestId('operations.detail');
    fireEvent.click(within(detail).getByTestId('operations.detail.close'));
    await waitFor(() => expect(screen.queryByTestId('operations.detail')).toBeNull());
    expect(screen.getByTestId('task.operations.page.title')).toBeVisible();
  });

  it('says a failed first read instead of the list, then that there is none', async () => {
    const t = await world();
    let fail = true;
    t.client.on(OPERATIONS, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { operations: [], next_before: null, total: 0 };
    });
    show(t);
    const failed = await screen.findByTestId('task.operations.page.failed');
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.operations.page.failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.operations.page.failed')).toBeNull());
    expect(screen.getByTestId('task.operations.page.empty')).toBeVisible();
  });
});
