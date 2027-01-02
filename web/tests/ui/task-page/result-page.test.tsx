// U-WEB-operation-result-page (06-web.md section 5.4; calm pages C3): the full list an operation answered with - its
// issues with the search over number, title, author and labels, the comments of a read issue, an operation without a
// list, and a failed read said with "Read again" instead of an empty list.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putEvents } from '../../../src/core/store/slices/events';
import { type OperationRow, putOperations } from '../../../src/core/store/slices/operations';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { ResultScreen } from '../../../src/ui/screens/task/ResultScreen';
import { taskRow } from '../../core/tasks/world';
import { entry, meta, mountPath, OTHER, TASK, ticketWorld } from '../ticketing-kit';

afterEach(() => vi.restoreAllMocks());

const READ = 'GET /v1/operations/op-1';
const AT = '2026-11-20T10:00:00.000Z';

async function world(type: string, result: unknown) {
  const { t } = await ticketWorld();
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow]);
  meta(t, 10, TASK, { title: 'Own task' });
  const operation: OperationRow = {
    operation_id: 'op-1',
    org_id: t.org,
    wg_id: t.wg,
    task_id: TASK,
    session_id: '0190f000-0000-7000-8000-0000000000e1',
    device_id: '0190f000-0000-7000-8000-0000000000d1',
    actor_id: t.me.id,
    type,
    state: 'succeeded',
    error_code: null,
    retryable: false,
    duplicate_of: null,
    attempt: 1,
    params_event_id: null,
    result_event_id: null,
    created_at: AT,
    decided_at: null,
    started_at: null,
    finished_at: null,
  };
  // the device of the operation writes its events; the page takes no result of another author
  const author = operation.device_id;
  const answered = (task = TASK) =>
    act(() =>
      putEvents(t.store, t.wg, [
        entry(
          t,
          t.wg,
          20,
          { kind: 'operation.params', task, ref: 'op-1', author },
          {
            operation_id: 'op-1',
            type,
            params: { repo: 'dfx/agent' },
          },
        ),
        entry(
          t,
          t.wg,
          21,
          { kind: 'operation.result', task, ref: 'op-1', author },
          {
            operation_id: 'op-1',
            status: 'succeeded',
            result,
          },
        ),
      ]),
    );
  const show = (query = '') =>
    mountPath(
      t,
      '/o/:org/t/:task/operations/:operation/result',
      <ResultScreen />,
      `/o/${t.org}/t/${TASK}/operations/op-1/result${query}`,
    );
  return { t, answered, show, read: () => ({ operation, transitions: [] }) };
}

const issue = (number: number) => ({
  number,
  title: `Issue ${number}`,
  state: 'open',
  author: 'octo',
  labels: number === 3 ? ['urgent'] : [],
  url: `https://github.com/dfx/agent/issues/${number}`,
});

describe('the full list an operation answered with', () => {
  it('lists every issue and searches over number, title, author and labels', async () => {
    const issues = Array.from({ length: 12 }, (_, n) => issue(12 - n));
    const { t, answered, show, read } = await world('github.list_issues', { issues, next_page: 2, truncated: false });
    t.client.on(READ, read);
    answered();
    show();
    await waitFor(() => expect(screen.getByTestId('task.result.page.rows')).toHaveAttribute('data-total', '12'));
    expect(screen.getByTestId('task.result.page.title')).toHaveTextContent('List issues: the whole list, Own task');
    expect(screen.getByTestId('operation.listing.next')).toHaveTextContent('More on page 2.');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'urgent' } });
    await waitFor(() => expect(screen.getAllByTestId('operation.entry')).toHaveLength(1));
    expect(screen.getByTestId('operation.entry')).toHaveAttribute('data-number', '3');
  });

  it('lists every comment of a read issue', async () => {
    const comments = Array.from({ length: 11 }, (_, n) => ({ id: n + 1, author: 'alice', body: `Comment ${n}` }));
    const result = { ...issue(4), body: null, comments, comments_total: 11, comments_next_page: null };
    const { t, answered, show, read } = await world('github.get_issue', result);
    t.client.on(READ, read);
    answered();
    show();
    await waitFor(() => expect(screen.getByTestId('task.result.page.rows')).toHaveAttribute('data-total', '11'));
    expect(screen.getAllByTestId('operation.issue.comment')[0]).toHaveTextContent('Comment 0');
  });

  it('orders the issues by title on demand and finds one whose author is not named', async () => {
    const issues = [
      { ...issue(1), title: 'Rotate keys' },
      { ...issue(2), title: 'Audit logs', author: null },
      { ...issue(4), title: 'Mend the fence' },
    ];
    const { t, answered, show, read } = await world('github.list_issues', { issues, next_page: null });
    t.client.on(READ, read);
    answered();
    show('?sort=name');
    const numbers = () => screen.queryAllByTestId('operation.entry').map((row) => row.getAttribute('data-number'));
    await waitFor(() => expect(numbers()).toEqual(['2', '4', '1']));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'audit' } });
    await waitFor(() => expect(numbers()).toEqual(['2']));
    // the missing author is no word of the row
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'null' } });
    expect(await screen.findByTestId('task.result.page.none')).toBeInTheDocument();
  });

  it('finds a comment whose author is not named by its text', async () => {
    const comments = [
      { id: 1, author: 'alice', body: 'Looks good' },
      { id: 2, author: null, body: 'Needs a test' },
    ];
    const result = { ...issue(4), body: null, comments, comments_total: 2, comments_next_page: null };
    const { t, answered, show, read } = await world('github.get_issue', result);
    t.client.on(READ, read);
    answered();
    show();
    await waitFor(() => expect(screen.getAllByTestId('operation.issue.comment')).toHaveLength(2));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'needs' } });
    await waitFor(() => expect(screen.getAllByTestId('operation.issue.comment')).toHaveLength(1));
    expect(screen.getByTestId('operation.issue.comment')).toHaveTextContent('Needs a test');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'null' } });
    expect(await screen.findByTestId('task.result.page.none')).toBeInTheDocument();
  });

  it('lists every label of an entry with more than ten, and leads back to the whole list', async () => {
    const labels = Array.from({ length: 12 }, (_, n) => `label-${n}`);
    const issues = [{ ...issue(8), labels }, issue(7)];
    const { t, answered, show, read } = await world('github.list_issues', { issues, next_page: null });
    t.client.on(READ, read);
    answered();
    show();
    await waitFor(() => expect(screen.getAllByTestId('operation.entry.label')).toHaveLength(10));
    fireEvent.click(screen.getByRole('link', { name: 'All labels of #8' }));
    await waitFor(() => expect(screen.getAllByTestId('operation.entry.label')).toHaveLength(12));
    expect(screen.getByTestId('task.result.page.title')).toHaveTextContent('Labels of #8: the whole list, Own task');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'label-11' } });
    await waitFor(() => expect(screen.getAllByTestId('operation.entry.label')).toHaveLength(1));
    expect(screen.getByTestId('operation.entry.label')).toHaveTextContent('label-11');
    fireEvent.click(screen.getByTestId('task.result.page.back'));
    await waitFor(() => expect(screen.getAllByTestId('operation.entry')).toHaveLength(2));
  });

  it('shows nothing of an operation of another task of the workgroup, also when the store holds it', async () => {
    const { t, answered, show, read } = await world('github.list_issues', { issues: [issue(1)], next_page: null });
    const { operation, transitions } = read();
    const foreign = { ...operation, task_id: OTHER };
    t.client.on(READ, () => ({ operation: foreign, transitions }));
    putOperations(t.store, [foreign]);
    answered();
    show();
    expect(await screen.findByTestId('task.result.page.failed')).toHaveAttribute('data-code', 'not_found');
    expect(screen.queryByTestId('operation.entry')).toBeNull();
    expect(screen.getByTestId('task.result.page.title')).not.toHaveTextContent('List issues');
  });

  it('shows the answer the store holds while the operation itself cannot be read, unless it is of another task', async () => {
    const result = { issues: [issue(1)], next_page: null };
    const own = await world('github.list_issues', result);
    own.t.client.on(READ, () => {
      throw new HubError('unavailable', 503);
    });
    own.answered();
    const page = own.show();
    await waitFor(() => expect(own.t.client.of(READ)).toHaveLength(1));
    expect(await screen.findByTestId('operation.entry')).toHaveAttribute('data-number', '1');
    expect(screen.queryByTestId('task.result.page.failed')).toBeNull();
    page.view.unmount();
    const foreign = await world('github.list_issues', result);
    foreign.t.client.on(READ, () => {
      throw new HubError('unavailable', 503);
    });
    foreign.answered(OTHER);
    foreign.show();
    expect(await screen.findByTestId('task.result.page.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('operation.entry')).toBeNull();
  });

  it('shows nothing of events signed for another task than the hub says, and says why', async () => {
    const result = { issues: [issue(1)], next_page: null };
    const { t, answered, show, read } = await world('github.list_issues', result);
    t.client.on(READ, read);
    putOperations(t.store, [read().operation]);
    answered(OTHER);
    show();
    expect(await screen.findByTestId('task.result.page.failed')).toHaveAttribute('data-code', 'header_invalid');
    expect(screen.queryByTestId('operation.entry')).toBeNull();
    expect(screen.queryByTestId('task.result.page.empty')).toBeNull();
  });

  it('says that an answer does not verify instead of that there is no list', async () => {
    const { t, answered, show, read } = await world('github.list_issues', 'no result');
    t.client.on(READ, read);
    answered();
    show();
    expect(await screen.findByTestId('task.result.page.failed')).toHaveAttribute('data-code', 'params_invalid');
    expect(screen.queryByTestId('task.result.page.empty')).toBeNull();
  });

  it('says a failed read with Read again, then that the operation answered with no list', async () => {
    const { t, show, read } = await world('github.push', {});
    let fail = true;
    t.client.on(READ, () => {
      if (fail) throw new HubError('unavailable', 503);
      return read();
    });
    show();
    const failed = await screen.findByTestId('task.result.page.failed');
    expect(screen.queryByTestId('task.result.page.empty')).toBeNull();
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.result.page.failed.retry'));
    await waitFor(() =>
      expect(screen.getByTestId('task.result.page.empty')).toHaveTextContent('This operation answered with no list.'),
    );
  });

  it('says that the list is no longer stored, and since when, instead of that there is none (ADR-3022)', async () => {
    const { t, show, read } = await world('github.list_issues', { issues: [issue(1)], next_page: null });
    const gone = { removed_at: '2026-12-05T10:00:00.000Z', parts: ['params', 'result'] };
    const { operation, transitions } = read();
    t.client.on(READ, () => ({ operation: { ...operation, expired_contents: gone }, transitions }));
    show();
    await waitFor(() =>
      expect(screen.getByTestId('task.result.page.empty')).toHaveTextContent(
        /^Parameters and result are no longer stored: .* removed on .*2026/,
      ),
    );
  });
});
