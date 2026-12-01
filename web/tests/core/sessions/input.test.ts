// Keys typed into a local session (ADR-114 sections 6 and 8): pieces, who may type, the sealed `session.input` event
// and the queue that sends typed keys in order.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { openEvent } from '../../../src/core/crypto/event';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  INPUT_DELAY_MS,
  INPUT_MAX,
  InputQueue,
  inputPieces,
  localSession,
  sendInput,
} from '../../../src/core/sessions/input';
import type { SessionEntry } from '../../../src/core/store/slices/tasks';
import { workgroupKey } from '../../../src/core/tasks/send';
import { taskWorld } from '../tasks/world';

const SESSION = '0190f000-0000-7000-8000-0000000000a1';
const TASK = '0190f000-0000-7000-8000-000000000001';
const ME = '0190f000-0000-7000-8000-0000000000e1';

const entry = (row: Record<string, unknown>): SessionEntry =>
  ({ row: { state: 'working', ...row }, transitions: [], estimatedAt: null }) as unknown as SessionEntry;

afterEach(() => vi.useRealTimers());

describe('inputPieces', () => {
  it('keeps short text whole and gives nothing for no text', () => {
    expect(inputPieces('ls\r')).toEqual(['ls\r']);
    expect(inputPieces('')).toEqual([]);
    expect(inputPieces('x'.repeat(INPUT_MAX))).toEqual(['x'.repeat(INPUT_MAX)]);
  });

  it('cuts long text into pieces of at most the limit, never inside a surrogate pair', () => {
    expect(inputPieces('abcdefg', 3)).toEqual(['abc', 'def', 'g']);
    // '😀' is two code units: a cut after its first half moves it to the next piece
    expect(inputPieces('ab😀cd', 3)).toEqual(['ab', '😀c', 'd']);
    expect(inputPieces('x'.repeat(INPUT_MAX + 1)).map((piece) => piece.length)).toEqual([INPUT_MAX, 1]);
  });
});

describe('localSession', () => {
  it('tells a local session, whether it lives and whether the user may type', () => {
    expect(localSession(null, ME)).toEqual({ local: false, live: false, typing: false });
    expect(localSession(entry({ triggered_by: ME }), ME)).toEqual({ local: false, live: false, typing: false });
    expect(localSession(entry({ local_session: true, triggered_by: ME }), ME)).toEqual({
      local: true,
      live: true,
      typing: true,
    });
    expect(localSession(entry({ local_session: true, triggered_by: 'other' }), ME)).toEqual({
      local: true,
      live: true,
      typing: false,
    });
    expect(localSession(entry({ local_session: true, triggered_by: ME }), null)).toEqual({
      local: true,
      live: true,
      typing: false,
    });
    for (const state of ['stopped', 'failed']) {
      expect(localSession(entry({ local_session: true, triggered_by: ME, state }), ME)).toEqual({
        local: true,
        live: false,
        typing: false,
      });
    }
  });
});

describe('sendInput', () => {
  it("seals the keys as the user's session.input event of the session and posts it", async () => {
    const t = await taskWorld();
    const posted: unknown[] = [];
    t.client.on(`POST /v1/sessions/${SESSION}/input`, (body) => {
      posted.push(body);
      return { scope_seq: 4 };
    });
    await sendInput(t.context, { org_id: t.org, wg_id: t.wg, task_id: TASK }, SESSION, 'ls\r');
    expect(posted).toHaveLength(1);
    const event = (posted[0] as { event: { header: Record<string, unknown> } }).event;
    expect(event.header).toMatchObject({
      kind: 'session.input',
      scope: 'wg',
      scope_id: t.wg,
      wg: t.wg,
      task: TASK,
      session: SESSION,
      ref: '',
      author: t.me.id,
    });
    const [, key] = await workgroupKey(t.context, t.org, t.wg);
    const plain = await openEvent(key, event, b64uDecode(t.me.identity.public().sig));
    expect(JSON.parse(new TextDecoder().decode(plain))).toEqual({ data: 'ls\r' });
  });
});

describe('InputQueue', () => {
  /** A queue whose timers run when the test says so and whose sends wait for the test. */
  function queue(fail: (data: string) => unknown = () => null) {
    const timers: (() => void)[] = [];
    const sent: string[] = [];
    const errors: string[] = [];
    const pending: (() => void)[] = [];
    const subject = new InputQueue({
      send: (data) =>
        new Promise<void>((resolve, reject) => {
          sent.push(data);
          const failure = fail(data);
          pending.push(() => (failure === null ? resolve() : reject(failure)));
        }),
      onError: (code) => errors.push(code),
      setTimer: (run, ms) => {
        expect(ms).toBe(INPUT_DELAY_MS);
        timers.push(run);
      },
    });
    const settle = async () => {
      while (pending.length > 0) {
        pending.shift()!();
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
    };
    return { subject, timers, sent, errors, settle };
  }

  it('collects keys for one timer, sends in order and sends what was typed during a request afterwards', async () => {
    const q = queue();
    q.subject.push('');
    expect(q.timers).toHaveLength(0);
    q.subject.push('l');
    q.subject.push('s');
    expect(q.timers).toHaveLength(1);
    q.timers.shift()!();
    await Promise.resolve();
    expect(q.sent).toEqual(['ls']);
    // typed while the request runs: no timer, it goes with the next request
    q.subject.push('\r');
    expect(q.timers).toHaveLength(0);
    await q.settle();
    expect(q.sent).toEqual(['ls', '\r']);
    expect(q.errors).toEqual([]);
    // idle again: the next key starts a timer
    q.subject.push('x');
    expect(q.timers).toHaveLength(1);
  });

  it('reports the code of a refusal, drops the rest of that text and keeps going', async () => {
    const long = 'a'.repeat(INPUT_MAX) + 'b';
    const q = queue((data) =>
      data.startsWith('a') ? new HubError('input_forbidden', 403) : data === 'z' ? new Error('offline') : null,
    );
    q.subject.push(long);
    q.timers.shift()!();
    await Promise.resolve();
    q.subject.push('z');
    await q.settle();
    // the second piece of the long text was never sent; 'z' failed without a hub code
    expect(q.sent).toEqual(['a'.repeat(INPUT_MAX), 'z']);
    expect(q.errors).toEqual(['input_forbidden', 'unavailable']);
  });

  it('waits the default delay with the window timer', async () => {
    vi.useFakeTimers();
    const sent: string[] = [];
    const subject = new InputQueue({ send: async (data) => void sent.push(data), onError: () => undefined });
    subject.push('q');
    await vi.advanceTimersByTimeAsync(INPUT_DELAY_MS - 1);
    expect(sent).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(sent).toEqual(['q']);
  });
});
