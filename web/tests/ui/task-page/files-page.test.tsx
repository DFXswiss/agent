// U-WEB-task-files-page (06-web.md section 5.2, HOT-05; calm pages C3): the full list of the file changes of a run of a
// session - the changes with their path, one that could not be read with its code, the search over the path, a failed
// further page said above the list and read again, a failed first read instead of the list.
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { BrowserContext } from '../../../src/core/browser/watch';
import { HubError } from '../../../src/core/net/signedFetch';
import type { StoredEvent } from '../../../src/core/net/sse';
import type { EventEntry } from '../../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { FilesScreen } from '../../../src/ui/screens/task/FilesScreen';
import { taskRow } from '../../core/tasks/world';
import { emptyBrowser, MAIN, mount } from '../chat-world';
import { readOn, toEnd } from '../reach';
import { meta, TASK, ticketWorld } from '../ticketing-kit';

afterEach(() => vi.restoreAllMocks());

/** A page of the hub: the numbers of its events and the cursor behind them. */
interface Page {
  readonly seqs: readonly number[];
  readonly next: number | null;
}

/** The list page, its hub answering `page(before)`; every change is readable but those of `locked`. */
async function show(page: (before: number) => Page, locked: readonly number[] = []) {
  const { t } = await ticketWorld();
  putTasks(t.store, [taskRow(t, { number: 7 }) as TaskRow]);
  meta(t, 10, TASK, { title: 'Own task' });
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  const targets: string[] = [];
  const request = async (_method: string, target: string) => {
    targets.push(target);
    const { seqs, next } = page(Number(new URL(target, 'https://x').searchParams.get('before')));
    return { events: seqs.map((seq) => ({ scope_seq: seq, received_at: null, event: {} })), next_before: next };
  };
  const read = async (_org: string, _scope: string, items: readonly StoredEvent[]) =>
    items.map(({ scope_seq: seq }) =>
      locked.includes(seq)
        ? { scopeSeq: seq, status: 'unverifiable', code: 'signature_invalid', event: null, receivedAt: null }
        : {
            scopeSeq: seq,
            status: 'verified',
            header: { ts: '2026-12-27T10:00:00.000Z', task: TASK },
            body: { path: `src/file-${seq}.ts`, op: 'write', size: 12 },
          },
    ) as unknown as EventEntry[];
  const browser = { ...emptyBrowser(t), client: { request }, read } as unknown as BrowserContext;
  mount(
    t,
    [{ path: '/o/:org/t/:task/sessions/:session/files', element: <FilesScreen /> }],
    `/o/${t.org}/t/${TASK}/sessions/${MAIN}/files?from=1&to=200`,
    'en',
    browser,
  );
  return { t, targets };
}

const paths = () => screen.queryAllByTestId('chat.file.path').map((node) => node.textContent);
const rows = () => screen.getByTestId('chat.files.page.rows');

describe('the full list of the changed files of a run', () => {
  it('lists the changes with their path, one that could not be read with its code, and searches the paths', async () => {
    const { t, targets } = await show(() => ({ seqs: [5, 4, 3], next: null }), [4]);
    await waitFor(() => expect(paths()).toEqual(['src/file-5.ts', 'src/file-3.ts']));
    expect(screen.getByTestId('chat.files.page.title')).toHaveTextContent('Changed files of Own task');
    expect(screen.getByTestId('chat.files.page.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=chat`);
    expect(rows()).toHaveAttribute('data-total', '3');
    expect(rows()).toHaveTextContent('signature_invalid');
    expect(targets).toHaveLength(1);
    expect(targets[0]).toContain(`session=${MAIN}`);
    expect(targets[0]).toContain('before=201');
    // a change without a readable path is found by no search
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'file-3' } });
    await waitFor(() => expect(paths()).toEqual(['src/file-3.ts']));
    expect(rows()).not.toHaveTextContent('signature_invalid');
  });

  it('says a failed further page above the list and reads it again', async () => {
    let fail = true;
    const { targets } = await show((before) => {
      if (before > 200) return { seqs: Array.from({ length: 100 }, (_, n) => 200 - n), next: 101 };
      if (fail) throw new HubError('unavailable', 503);
      return { seqs: [100, 99], next: null };
    });
    await waitFor(() => expect(rows()).toHaveAttribute('data-total', '100'));
    await waitFor(() => toEnd('chat.files.page.rows'));
    await waitFor(() => readOn('chat.files.page.rows'));
    const failed = await screen.findByTestId('chat.files.page.more-failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('The files could not be loaded');
    expect(rows()).toHaveAttribute('data-total', '100');
    fail = false;
    fireEvent.click(within(failed).getByTestId('chat.files.page.more-failed.retry'));
    await waitFor(() => expect(rows()).toHaveAttribute('data-total', '102'));
    expect(screen.queryByTestId('chat.files.page.more-failed')).toBeNull();
    expect(targets.map((target) => new URL(target, 'https://x').searchParams.get('before'))).toEqual([
      '201',
      '101',
      '101',
    ]);
  });

  it('says a failed first read instead of the list, then that no file was changed', async () => {
    let fail = true;
    await show(() => {
      if (fail) throw new HubError('unavailable', 503);
      return { seqs: [], next: null };
    });
    expect(screen.getByTestId('chat.files.page.empty')).toHaveTextContent('Loading the files…');
    const failed = await screen.findByTestId('chat.files.page.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(within(failed).getByTestId('chat.files.page.failed.retry'));
    await waitFor(() => expect(screen.getByTestId('chat.files.page.empty')).toHaveTextContent('No file was changed.'));
    expect(screen.queryByTestId('chat.files.page.failed')).toBeNull();
  });
});
