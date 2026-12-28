// U-WEB-core-chat-session-files (HOT-05): the pages of the file changes of one run - only the events of its span, the
// newest first, and the end of the list at its first event.
import { describe, expect, it } from 'vitest';
import { FILES_READ, filesPath, loadSessionFiles } from '../../../src/core/chat/session-files';
import type { StoredEvent } from '../../../src/core/net/sse';
import type { EventEntry } from '../../../src/core/store/slices/events';

const span = { org: 'o', wg: 'w', task: 't', session: 's', from: 10, to: 40 };

/** A context whose hub answers `seqs` and `next`, events of `task`; `targets` holds the addresses asked for. */
function world(seqs: readonly number[], next: number | null, task = 't') {
  const targets: string[] = [];
  const context = {
    client: {
      request: async (_method: string, target: string) => {
        targets.push(target);
        return { events: seqs.map((seq) => ({ scope_seq: seq, received_at: null, event: {} })), next_before: next };
      },
    },
    read: async (_org: string, _scope: string, items: readonly StoredEvent[]) =>
      items.map((item) => ({
        scopeSeq: item.scope_seq,
        status: 'verified',
        header: { ts: '2026-12-27T10:00:00.000Z', task },
        body: { path: `f${item.scope_seq}` },
      })) as unknown as EventEntry[],
  };
  return { targets, context: context as unknown as Parameters<typeof loadSessionFiles>[0] };
}

describe('loadSessionFiles', () => {
  it('starts at the last event of the span and goes on with the page of the hub', async () => {
    const { targets, context } = world([40, 39, 30], 30);
    const page = await loadSessionFiles(context, span, null);
    expect(targets[0]).toContain('kinds=session.file');
    expect(targets[0]).toContain('session=s');
    expect(targets[0]).toContain('task=t');
    expect(targets[0]).toContain('before=41');
    expect(targets[0]).toContain(`limit=${FILES_READ}`);
    expect(page.rows.map((row) => row.seq)).toEqual([40, 39, 30]);
    expect(page.nextBefore).toBe('30');
  });

  it('ends at the first event of the span', async () => {
    const { targets, context } = world([29, 10, 9, 8], 8);
    const page = await loadSessionFiles(context, span, '30');
    expect(targets[0]).toContain('before=30');
    expect(page.rows.map((row) => row.seq)).toEqual([29, 10]);
    expect(page.nextBefore).toBeNull();
  });

  it('shows no change of a session of another task, whatever the hub answers', async () => {
    const { context } = world([40, 39], null, 'other');
    expect((await loadSessionFiles(context, span, null)).rows).toEqual([]);
  });
});

it('filesPath names the run below the address of the task', () => {
  expect(filesPath('/o/o/t/t', 's', 3, 9)).toBe('/o/o/t/t/sessions/s/files?from=3&to=9');
  expect(filesPath('/support/o/w/t', 's', 3, 9)).toBe('/support/o/w/t/sessions/s/files?from=3&to=9');
});
