// The action record of a session's platform browser: the newest page on opening (one request for any length of
// record), older pages on demand, the newest page again after a reconnect (and further back only over what was
// missed), entries without pictures (an older stored event with its former picture fields reads like any other one),
// live entries, neutral rows for unreadable entries, de-duplication, retry after a failed read and stop.
import { describe, expect, it } from 'vitest';
import { ActionRecord, NEWEST, RECORD_PAGE, recordTarget, RETRY_MS } from '../../../src/core/browser/record';
import { HubError } from '../../../src/core/net/signedFetch';
import { ManualTimers } from '../net/stream';
import { action, legacyAction, OTHER, read, RecordHub, SESSION, settle, stored, TARGET, WG } from './world';

const range = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, index) => from + index);
const seqs = (record: ActionRecord) => record.state.entries.map((entry) => entry.scopeSeq);

/** A record of `numbers`, read in pages of `size`: `RECORD_PAGE` as in the tab, another size as on the list page. */
function setup(numbers: number[] = [], size?: number) {
  const hub = new RecordHub(numbers.map((seq) => read(seq)));
  const timers = new ManualTimers();
  const record = new ActionRecord(hub.context(timers), TARGET, size);
  return { hub, timers, record };
}

/** The hub answers the next request with what it has then; the answer arrives once the returned function is called. */
function delayNext(hub: RecordHub): () => void {
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  const answer = hub.request.getMockImplementation()!;
  hub.request.mockImplementationOnce(async (method, target) => {
    const page = await answer(method, target);
    await held;
    return page;
  });
  return () => release();
}

describe('reading the record', () => {
  it('builds the page target of the events route, newest first', () => {
    expect(recordTarget(TARGET, NEWEST)).toBe(
      `/v1/scopes/${WG}/events?before=${NEWEST}&limit=${RECORD_PAGE}&kinds=browser.action&session=${SESSION}`,
    );
    expect(recordTarget(TARGET, 7, 1)).toContain('before=7&limit=1');
  });

  it('opens with the newest page only, whatever the length of the record, and reads older pages on demand', async () => {
    const { hub, record } = setup(range(1, 5000));
    const changes: number[] = [];
    const unsubscribe = record.subscribe(() => changes.push(record.state.entries.length));
    await record.pull();
    unsubscribe();
    expect(hub.requests).toEqual([recordTarget(TARGET, NEWEST)]);
    expect(seqs(record)).toEqual(range(5000 - RECORD_PAGE + 1, 5000));
    expect(record.state).toMatchObject({ loading: false, more: true, error: null });
    expect(record.state.entries[0]!.action).toEqual(action(5000 - RECORD_PAGE + 1));
    expect(record.state.entries[0]!.at).toBe(Date.parse('2026-11-25T12:00:00.000Z'));
    expect(changes.at(-1)).toBe(RECORD_PAGE);
    await record.older();
    expect(hub.requests.at(-1)).toBe(recordTarget(TARGET, 5000 - RECORD_PAGE + 1));
    expect(seqs(record)).toEqual(range(5000 - 2 * RECORD_PAGE + 1, 5000));
    expect(hub.requests).toHaveLength(2);
  });

  it('knows when nothing older exists and then reads no further page', async () => {
    const { hub, record } = setup(range(1, RECORD_PAGE + 3));
    await record.pull();
    await record.older();
    expect(seqs(record)).toEqual(range(1, RECORD_PAGE + 3));
    expect(record.state.more).toBe(false);
    await record.older();
    expect(hub.requests).toHaveLength(2);
    const empty = setup();
    await empty.record.older();
    expect(empty.hub.requests).toHaveLength(0);
    await empty.record.pull();
    expect(empty.record.state).toMatchObject({ entries: [], more: false });
  });

  it('keeps unreadable entries as neutral rows and leaves out other sessions and kinds', async () => {
    const hub = new RecordHub([
      read(1, { status: 'unverifiable' }),
      read(2, { status: 'locked' }),
      read(3, { body: { broken: true } }),
      read(4, { session: OTHER }),
      read(5, { kind: 'session.output' }),
      read(6),
    ]);
    const record = new ActionRecord(hub.context(), TARGET);
    await record.pull();
    expect(record.state.entries.map((entry) => [entry.scopeSeq, entry.code, entry.action === null])).toEqual([
      [1, 'signature_invalid', true],
      [2, 'locked', true],
      [3, 'body_invalid', true],
      [6, null, false],
    ]);
    expect(hub.requests).toHaveLength(1);
  });

  it('reads older stored actions with their former picture fields like any other entry, without the picture', async () => {
    const hub = new RecordHub([
      read(1, { body: legacyAction(1) }),
      read(2, { body: legacyAction(2, { image: null, image_omitted: 'too_large' }) }),
      read(3, { body: legacyAction(3, { image: null, image_omitted: 'unavailable' }) }),
      read(4),
    ]);
    const record = new ActionRecord(hub.context(), TARGET);
    await record.pull();
    expect(record.state.error).toBeNull();
    expect(record.state.entries.map((entry) => [entry.scopeSeq, entry.code])).toEqual([
      [1, null],
      [2, null],
      [3, null],
      [4, null],
    ]);
    for (const entry of record.state.entries) {
      expect(entry.action).toEqual(action(entry.scopeSeq));
      expect(entry.action).not.toHaveProperty('image');
      expect(entry.action).not.toHaveProperty('image_omitted');
    }
    // a live frame of an older form reads the same way
    await record.receive({ scope_id: WG, ...stored(read(5, { body: legacyAction(5) })) });
    expect(record.state.entries.at(-1)!.action).toEqual(action(5));
    expect(hub.requests).toHaveLength(1);
  });

  it('reads the newest page again after a reconnect and further back only over what was missed', async () => {
    const { hub, record } = setup(range(1, 30), 20);
    await record.pull();
    expect(seqs(record)).toEqual(range(11, 30));
    // nothing new: one request
    await record.pull();
    expect(hub.requests).toHaveLength(2);
    // 45 actions missed: the newest page and back until the held ones are met; the older pages stay on demand
    hub.put(range(31, 75).map((seq) => read(seq)));
    await record.pull();
    expect(hub.requests.slice(2)).toEqual([
      recordTarget(TARGET, NEWEST, 20),
      recordTarget(TARGET, 56, 20),
      recordTarget(TARGET, 36, 20),
    ]);
    expect(seqs(record)).toEqual(range(11, 75));
    expect(record.state.more).toBe(true);
    await record.older();
    expect(hub.requests.at(-1)).toBe(recordTarget(TARGET, 11, 20));
    expect(seqs(record)).toEqual(range(1, 75));
  });

  it('drops events at or above `before` and de-duplicates', async () => {
    const { hub, record } = setup([1, 2]);
    hub.request.mockImplementationOnce(async () => ({
      events: [stored(read(2)), stored(read(2)), stored(read(1))],
      next_before: 5,
    }));
    await record.pull();
    expect(seqs(record)).toEqual([1, 2]);
    hub.request.mockImplementationOnce(async () => ({ events: [stored(read(9))], next_before: 5 }));
    await record.older();
    expect(seqs(record)).toEqual([1, 2]);
  });

  it('reads once more when asked while reading, and not older while reading', async () => {
    const { hub, record } = setup(range(1, 50), 20);
    const first = record.pull();
    void record.pull();
    void record.older();
    await first;
    await settle();
    expect(hub.requests).toEqual([recordTarget(TARGET, NEWEST, 20), recordTarget(TARGET, NEWEST, 20)]);
    // a pull asked during an older read follows it
    const older = record.older();
    void record.pull();
    await older;
    await settle();
    expect(hub.requests.slice(2)).toEqual([recordTarget(TARGET, 31, 20), recordTarget(TARGET, NEWEST, 20)]);
  });

  it('reads a failed page again after RETRY_MS and reports the code', async () => {
    const { hub, timers, record } = setup([1]);
    hub.fail = new HubError('rate_limited', 429);
    await record.pull();
    expect(record.state).toMatchObject({ loading: false, error: 'rate_limited' });
    expect(timers.pending).toEqual([RETRY_MS]);
    hub.fail = null;
    hub.malformed = true;
    timers.advance(RETRY_MS);
    await settle();
    expect(record.state.error).toBe('unavailable');
    hub.request.mockRejectedValueOnce(new Error('network'));
    hub.malformed = false;
    timers.advance(RETRY_MS);
    await settle();
    expect(record.state.error).toBe('unavailable');
    // a read before the retry cancels it
    await record.pull();
    expect(timers.pending).toEqual([]);
    expect(record.state).toMatchObject({ error: null, more: false });
    expect(seqs(record)).toEqual([1]);
  });

  it('reads a failed older page again after RETRY_MS', async () => {
    const { hub, timers, record } = setup(range(1, 25), 20);
    await record.pull();
    hub.fail = new HubError('unavailable', 503);
    await record.older();
    expect(record.state.error).toBe('unavailable');
    hub.fail = null;
    timers.advance(RETRY_MS);
    await settle();
    expect(seqs(record)).toEqual(range(1, 25));
    expect(record.state.error).toBeNull();
  });

  it('still reads what a reconnect missed when an older page is read before the retry of its failed read', async () => {
    const { hub, timers, record } = setup(range(1, 50), 20);
    await record.pull();
    hub.put([read(51)]);
    hub.fail = new HubError('unavailable', 503);
    await record.pull();
    expect(record.state).toMatchObject({ error: 'unavailable', more: true });
    hub.fail = null;
    await record.older();
    await settle();
    expect(hub.requests.slice(2)).toEqual([recordTarget(TARGET, 31, 20), recordTarget(TARGET, NEWEST, 20)]);
    expect(seqs(record)).toEqual(range(11, 51));
    expect(record.state.error).toBeNull();
    expect(timers.pending).toEqual([]);
  });

  it('closes the gap of a catch-up whose second page failed', async () => {
    const { hub, timers, record } = setup(range(1, 30), 20);
    await record.pull();
    hub.put(range(31, 75).map((seq) => read(seq)));
    const answer = hub.request.getMockImplementation()!;
    hub.request.mockImplementationOnce(answer).mockRejectedValueOnce(new HubError('unavailable', 503));
    await record.pull();
    // the newest page is there, the actions between it and the held ones are not
    expect(seqs(record)).toEqual([...range(11, 30), ...range(56, 75)]);
    expect(record.state.error).toBe('unavailable');
    timers.advance(RETRY_MS);
    await settle();
    expect(seqs(record)).toEqual(range(11, 75));
    expect(record.state).toMatchObject({ error: null, more: true });
    // the next catch-up reads back to what is held now: one page
    const asked = hub.requests.length;
    await record.pull();
    expect(hub.requests.slice(asked)).toEqual([recordTarget(TARGET, NEWEST, 20)]);
  });

  it('closes the gap of a failed catch-up also when a live action arrives before its retry', async () => {
    const { hub, timers, record } = setup(range(1, 30), 20);
    await record.pull();
    hub.put(range(31, 76).map((seq) => read(seq)));
    hub.fail = new HubError('unavailable', 503);
    await record.pull();
    await record.receive({ scope_id: WG, ...stored(read(76)) });
    expect(seqs(record)).toEqual([...range(11, 30), 76]);
    hub.fail = null;
    timers.advance(RETRY_MS);
    await settle();
    expect(seqs(record)).toEqual(range(11, 76));
  });

  it.each([
    ['an older page', 'older', 1],
    ['an earlier catch-up', 'pull', 11],
  ] as const)('closes the gap when a live action arrives while %s delays the catch-up', async (_name, busy, from) => {
    const { hub, record } = setup(range(1, 30), 20);
    await record.pull();
    const release = delayNext(hub);
    const reading = record[busy]();
    await settle();
    hub.put(range(31, 76).map((seq) => read(seq)));
    await record.pull();
    await record.receive({ scope_id: WG, ...stored(read(76)) });
    release();
    await reading;
    await settle();
    expect(seqs(record)).toEqual(range(from, 76));
  });

  it.each([
    ['with actions', 30, 11],
    ['without any action', 0, 1],
  ])('closes the gap when a live action arrives before the first page, one %s', async (_name, count, from) => {
    const { hub, record } = setup(range(1, count), 20);
    const release = delayNext(hub);
    const reading = record.pull();
    await settle();
    // the stream connects after 45 missed actions, brings one, and connects once more
    hub.put(range(count + 1, count + 46).map((seq) => read(seq)));
    await record.pull();
    await record.receive({ scope_id: WG, ...stored(read(count + 46)) });
    await record.pull();
    release();
    await reading;
    await settle();
    expect(seqs(record)).toEqual(range(from, count + 46));
    expect(record.state).toMatchObject({ loading: false, error: null });
  });

  it('ignores answers and failures after stop', async () => {
    const { hub, timers, record } = setup([1]);
    const pending = record.pull();
    record.stop();
    await pending;
    expect(record.state.entries).toEqual([]);
    await record.pull();
    await record.older();
    expect(hub.requests).toHaveLength(1);
    const paging = setup(range(1, 25));
    await paging.record.pull();
    const older = paging.record.older();
    paging.record.stop();
    await older;
    expect(paging.record.state.entries).toHaveLength(RECORD_PAGE);
    const failing = setup([1]);
    failing.hub.fail = new HubError('unavailable', 503);
    const failed = failing.record.pull();
    failing.record.stop();
    await failed;
    expect(failing.timers.pending).toEqual([]);
    expect(failing.record.state.error).toBeNull();
    // stop also cancels a waiting retry
    const retrying = setup([1]);
    retrying.hub.fail = new HubError('unavailable', 503);
    await retrying.record.pull();
    retrying.record.stop();
    expect(retrying.timers.pending).toEqual([]);
    expect(timers.pending).toEqual([]);
  });
});

describe('live entries', () => {
  it('adds a browser_action frame of the scope and ignores malformed ones', async () => {
    const { record } = setup([1]);
    await record.pull();
    for (const data of [
      null,
      { scope_id: 'other', scope_seq: 5, event: {} },
      { scope_id: WG, scope_seq: -1, event: {} },
      { scope_id: WG, scope_seq: 5, event: null },
    ]) {
      await record.receive(data);
    }
    expect(record.state.entries).toHaveLength(1);
    await record.receive({ scope_id: WG, ...stored(read(5)) });
    await record.receive({ scope_id: WG, ...stored(read(3)) });
    await record.receive({ scope_id: WG, ...stored(read(5)) });
    expect(seqs(record)).toEqual([1, 3, 5]);
    record.stop();
    await record.receive({ scope_id: WG, ...stored(read(6)) });
    expect(record.state.entries).toHaveLength(3);
  });
});
