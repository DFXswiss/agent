// U-WEB-core-chat-session-files (HOT-05): the pages of the file changes of one run - only the events of its span, the
// newest first, and the end of the list at its first event.
import { describe, expect, it } from 'vitest';
import { FILES_READ, filesPath, loadSessionFiles, runIn, runOf } from '../../../src/core/chat/session-files';
import type { StoredEvent } from '../../../src/core/net/sse';
import type { EventEntry } from '../../../src/core/store/slices/events';

const span = { org: 'o', wg: 'w', task: 't', session: 's', from: 10, to: 40, first: null, last: null };
const START = Date.parse('2026-12-27T10:00:00.000Z');

/** A context whose hub answers `seqs` and `next`, events of `task` written `after(seq)` milliseconds after `START`;
 *  `targets` holds the addresses asked for. */
function world(seqs: readonly number[], next: number | null, task = 't', after: (seq: number) => number = () => 0) {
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
        header: { ts: new Date(START + after(item.scope_seq)).toISOString(), task },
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

  it('shows the changes of the run alone when one of another run lies in its range', async () => {
    // the timeline: the files 1 to 10, 13 and 11, a message, then the file 12, which is a run of its own
    const order = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 13, 11, 12];
    const seqs = [...order].sort((a, b) => b - a);
    const { context } = world(seqs, null, 't', (seq) => order.indexOf(seq) * 1000 + (seq === 12 ? 500 : 0));
    const files = order.slice(0, 12).map((seq, index) => ({ seq, at: START + index * 1000 }));
    const run = runOf(files);
    expect(run).toEqual({ from: 1, to: 13, first: files[0], last: files[11] });
    const page = await loadSessionFiles(context, { ...span, ...run }, null);
    expect(page.rows.map((row) => row.seq)).toEqual([13, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1]);
  });

  it('orders the changes of one millisecond by their event, as the timeline does', async () => {
    const { context } = world([40, 39, 38, 37], null);
    const run = runOf([
      { seq: 38, at: START },
      { seq: 39, at: START },
    ]);
    const page = await loadSessionFiles(context, { ...span, ...run, from: 10, to: 40 }, null);
    expect(page.rows.map((row) => row.seq)).toEqual([39, 38]);
  });
});

describe('a change that could not be read', () => {
  const at = (ms: number) => new Date(START + ms).toISOString();
  /** The reader's answer for these events: none of them verified. */
  const unread = (entries: readonly Record<string, unknown>[]) => {
    const { context } = world(
      entries.map((_, index) => 40 - index),
      null,
    );
    const read = async () => entries.map((entry, index) => ({ scopeSeq: 40 - index, ...entry }));
    return { ...context, read } as unknown as Parameters<typeof loadSessionFiles>[0];
  };

  it('stands at the time of its header, else at the time the hub received it, else at the start', async () => {
    const page = await loadSessionFiles(
      unread([
        { status: 'invalid', code: 'bad_signature', event: { header: { ts: at(1000) } }, receivedAt: at(5000) },
        { status: 'invalid', code: null, event: { header: { ts: 'x' } }, receivedAt: at(2000) },
        { status: 'no_key', event: null, receivedAt: null },
      ]),
      span,
      null,
    );
    expect(page.rows.map((row) => [row.seq, row.kind, row.at, row.code])).toEqual([
      [40, 'unverifiable', START + 1000, 'bad_signature'],
      [39, 'unverifiable', START + 2000, 'invalid'],
      [38, 'unverifiable', 0, 'no_key'],
    ]);
  });

  it('is left out when that time lies outside the run', async () => {
    const run = { first: { at: START + 1000, seq: 39 }, last: { at: START + 2000, seq: 38 } };
    const page = await loadSessionFiles(
      unread([
        { status: 'invalid', event: null, receivedAt: at(2001) },
        { status: 'invalid', event: null, receivedAt: at(1000) },
        { status: 'invalid', event: null, receivedAt: at(2000) },
        { status: 'invalid', event: null, receivedAt: at(999) },
        { status: 'invalid', event: null, receivedAt: null },
      ]),
      { ...span, ...run },
      null,
    );
    expect(page.rows.map((row) => row.seq)).toEqual([39, 38]);
  });
});

describe('the address of a run', () => {
  const run = { from: 3, to: 9, first: { at: 1000, seq: 4 }, last: { at: 2000, seq: 3 } };

  it('names the run below the address of the task', () => {
    const query = '/sessions/s/files?from=3&to=9&first=1000.4&last=2000.3';
    expect(filesPath('/o/o/t/t', 's', run)).toBe(`/o/o/t/t${query}`);
    expect(filesPath('/support/o/w/t', 's', run)).toBe(`/support/o/w/t${query}`);
    expect(filesPath('/o/o/t/t', 's', { ...run, first: null })).toBe('/o/o/t/t/sessions/s/files?from=3&to=9');
    expect(filesPath('/o/o/t/t', 's', { ...run, last: null })).toBe('/o/o/t/t/sessions/s/files?from=3&to=9');
  });

  it('is read back as it was written, and what it does not name bounds nothing', () => {
    const read = (query: string) => runIn(new URLSearchParams(query));
    expect(read(filesPath('', 's', run).split('?')[1]!)).toEqual(run);
    const whole = { from: 0, to: Number.MAX_SAFE_INTEGER - 1, first: null, last: null };
    expect(read('')).toEqual(whole);
    expect(read('from=x&to=-1&first=7&last=a.b')).toEqual(whole);
    expect(read('from=1.5&to=&first=.4&last=4.')).toEqual(whole);
    // a time before 1970 is a time as well; no event has a number below 0
    const early = { ...run, first: { at: -2000, seq: 4 }, last: { at: -1, seq: 3 } };
    expect(read(filesPath('', 's', early).split('?')[1]!)).toEqual(early);
    expect(read('first=-2000.-4&last=2000.-3')).toEqual(whole);
  });
});
