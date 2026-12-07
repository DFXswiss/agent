// ADR-455 section 3 (labels of the org): the newest verified `label.profile` of each ref names the label (sorted by
// name, archived ones included), the pull once per sign-in, the name check and the write by any member.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, ORG } from '../../../src/core/log/state';
import { type EventEntry, MAX_EVENTS, putEvents } from '../../../src/core/store/slices/events';
import {
  LABEL_KIND,
  labelName,
  loadLabels,
  selectLabels,
  writeLabel,
  type LabelColor,
} from '../../../src/core/tasks/labels';
import { eventsTarget, NEWEST, PAGE_MAX } from '../../../src/core/net/pages';
import { readToStart } from '../../../src/core/tasks/org-events';
import { sendErrorCode } from '../../../src/core/tasks/send';
import { type TaskWorld, taskWorld } from './world';

const A = '0190f000-0000-7000-8000-0000000000b1';
const B = '0190f000-0000-7000-8000-0000000000b2';
const C = '0190f000-0000-7000-8000-0000000000b3';
const D = '0190f000-0000-7000-8000-0000000000b4';
const E = '0190f000-0000-7000-8000-0000000000b5';

/** The code of the refusal of `run` (thrown at once or as a rejected promise). */
async function rejects(run: () => Promise<unknown>): Promise<string> {
  try {
    await run();
  } catch (error) {
    return sendErrorCode(error);
  }
  throw new Error('expected a rejection');
}

function entry(t: TaskWorld, seq: number, ref: string, body: unknown, kind = LABEL_KIND): EventEntry {
  return {
    org: t.org,
    scopeId: t.org,
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `e${seq}` } },
    status: 'verified',
    code: null,
    header: { id: `e${seq}`, author: t.me.id, kind, ref },
    body,
  };
}

async function opened(t: TaskWorld, index: number): Promise<unknown> {
  const event = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!.event;
  const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
  return JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
}

describe('labels', () => {
  it('names each label by its newest verified label.profile, sorted by name, archived ones included', async () => {
    const t = await taskWorld();
    expect(selectLabels(t.org)(t.store.getState())).toEqual([]);
    putEvents(t.store, t.org, [
      entry(t, 1, A, { name: 'Old' }),
      entry(t, 2, A, { name: 'Bug', color: 'red' }),
      entry(t, 3, B, { name: 'Bug', archived: true }),
      // a newest version outside the contract is never shown in part: the one before it names the label (the agent
      // tool's `newest_labels`), and a label with none that fits is not shown
      entry(t, 4, B, { name: 'Bug', color: 'teal' }),
      entry(t, 5, C, { name: 'Accepted', archived: 'yes' }),
      entry(t, 6, D, 'broken'),
      entry(t, 7, E, { name: 7 }),
      entry(t, 8, C, { name: 'Ignored' }, 'topic.profile'),
    ]);
    const labels = selectLabels(t.org)(t.store.getState());
    expect(labels).toEqual([
      { id: A, name: 'Bug', color: 'red', archived: false },
      { id: B, name: 'Bug', color: null, archived: true },
    ]);
    expect(selectLabels(t.org)(t.store.getState())).toBe(labels);
    // the same name sorts by ID either way round
    putEvents(t.store, t.org, [
      entry(t, 9, E, { name: 'Bug' }),
      entry(t, 10, D, { name: 'Bug' }),
      entry(t, 11, C, { name: 'Accepted' }),
    ]);
    expect(selectLabels(t.org)(t.store.getState()).map((label) => label.id)).toEqual([C, A, B, D, E]);
  });

  it('pulls the labels of the org once', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    expect(await loadLabels(t.context, t.org)).toBe(0);
    await loadLabels(t.context, t.org);
    const calls = t.client.of(`GET /v1/scopes/${t.org}/events`);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.target).toContain('kinds=label.profile');
    // no page bound: the labels count as read to the start
    expect(readToStart(t.store.getState(), t.org, 'label.profile')).toBe(true);
  });

  it('reads every label of the org past the first page before a new name: a clash on the second is duplicate', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 9 }] }));
    const targets: string[] = [];
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      targets.push(target);
      if (targets.length === 1) {
        putEvents(t.store, t.org, [entry(t, 8, A, { name: 'Docs' })]);
        return { events: [{ scope_seq: 8, received_at: null, event: { header: { ref: A } } }], next_before: 8 };
      }
      // the older label named "Bug" lies on the second page
      putEvents(t.store, t.org, [entry(t, 2, B, { name: 'Bug' })]);
      return { events: [{ scope_seq: 2, received_at: null, event: { header: { ref: B } } }], next_before: null };
    });
    expect(await rejects(() => writeLabel(t.context, t.org, { name: 'bug', color: null, archived: false }))).toBe(
      'duplicate',
    );
    expect(targets).toEqual([
      eventsTarget(t.org, { kinds: ['label.profile'] }, { before: NEWEST }, PAGE_MAX),
      eventsTarget(t.org, { kinds: ['label.profile'] }, { before: 8 }, PAGE_MAX),
    ]);
    expect(t.client.of('POST /v1/events')).toEqual([]);
  });

  it('refuses a new name when the read of the labels stopped before the start (names_unchecked)', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 9 }] }));
    let page = 0;
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      page += 1;
      // more label events than the store keeps enter it meanwhile: the oldest are evicted, the read stops
      if (page === 2)
        putEvents(
          t.store,
          t.org,
          Array.from({ length: MAX_EVENTS + 1 }, (_, index) => entry(t, 9000 + index, A, { name: 'Filler' })),
        );
      return { events: [], next_before: page === 1 ? 9000 : 50 };
    });
    expect(await rejects(() => writeLabel(t.context, t.org, { name: 'bug', color: null, archived: false }))).toBe(
      'names_unchecked',
    );
    expect(page).toBe(2);
    expect(readToStart(t.store.getState(), t.org, LABEL_KIND)).toBe(false);
    expect(t.client.of('POST /v1/events')).toEqual([]);
  });

  it('checks label names', () => {
    expect(labelName('  Bug ')).toBe('Bug');
    expect(labelName(' ')).toBeNull();
    expect(labelName('x'.repeat(51))).toBeNull();
    expect(labelName('x'.repeat(50))).toBe('x'.repeat(50));
    expect(labelName('a\rb')).toBeNull();
  });

  it('writes a label as any member, with the color and the archive flag only when set', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 3 }] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    const id = await writeLabel(t.context, t.org, { name: ' Bug ', color: null, archived: false });
    expect(await opened(t, 0)).toEqual({ name: 'Bug' });
    const base = { name: 'Bug', color: null, archived: false };
    expect(await writeLabel(t.context, t.org, { name: 'Bug', color: 'blue', archived: true }, { id, base })).toBe(id);
    expect(await opened(t, 1)).toEqual({ name: 'Bug', color: 'blue', archived: true });
    const header = (t.client.of('POST /v1/events')[1]!.body as { events: { event: { header: { ref: string } } }[] })
      .events[0]!.event.header;
    expect(header.ref).toBe(id);
  });

  it('refuses an invalid name or color', async () => {
    const t = await taskWorld();
    expect(await rejects(() => writeLabel(t.context, t.org, { name: '', color: null, archived: false }))).toBe(
      'request_invalid',
    );
    expect(
      await rejects(() => writeLabel(t.context, t.org, { name: 'Bug', color: 'teal' as LabelColor, archived: false })),
    ).toBe('request_invalid');
    expect(t.client.calls).toEqual([]);
  });

  it('refuses a name another label has already, in any case, archived ones included', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 9 }] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.org, [entry(t, 1, A, { name: 'Bug' }), entry(t, 2, B, { name: 'Old', archived: true })]);
    const write = (name: string, id?: string) =>
      writeLabel(
        t.context,
        t.org,
        { name, color: null, archived: false },
        id === undefined ? undefined : { id, base: { name: 'Before', color: null, archived: false } },
      );
    expect(await rejects(() => write(' bug '))).toBe('duplicate');
    expect(await rejects(() => write('OLD'))).toBe('duplicate');
    expect(await rejects(() => write('Bug', B))).toBe('duplicate');
    expect(t.client.of('POST /v1/events')).toEqual([]);
    // the label keeps its own name (recolored, renamed in case), a new name is free
    expect(await write('BUG', A)).toBe(A);
    await write('Docs');
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
  });

  it("checks a change against the label's newest version and the names read with it, and refuses a locked one", async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 9 }] }));
    putEvents(t.store, t.org, [entry(t, 1, A, { name: 'Bug' })]);
    // reading A's newest page brings B, named "Docs" meanwhile
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      expect(target).toContain('kinds=label.profile');
      putEvents(t.store, t.org, [entry(t, 5, B, { name: 'Docs' })]);
      return { events: [{ scope_seq: 5, received_at: null, event: { header: { ref: A } } }], next_before: null };
    });
    const change = { id: A, base: { name: 'Bug', color: null, archived: false } };
    expect(
      await rejects(() => writeLabel(t.context, t.org, { name: 'docs', color: null, archived: false }, change)),
    ).toBe('duplicate');
    putEvents(t.store, t.org, [{ ...entry(t, 6, A, null), status: 'locked', code: 'key_missing', body: null }]);
    expect(
      await rejects(() => writeLabel(t.context, t.org, { name: 'Bugs', color: null, archived: false }, change)),
    ).toBe('label_locked');
    // a newest version outside the contract (a key or color this client does not know, an archive mark that is no
    // boolean) is like a locked one: a change over it would drop what it holds
    for (const [seq, body] of [
      [7, { name: 'Bug', extra: 1 }],
      [8, { name: 'Bug', color: 'teal' }],
      [9, { name: 'Bug', archived: 'yes' }],
    ] as const) {
      putEvents(t.store, t.org, [entry(t, seq, A, body)]);
      expect(
        await rejects(() => writeLabel(t.context, t.org, { name: 'Bugs', color: null, archived: false }, change)),
      ).toBe('label_locked');
    }
    expect(t.client.of('POST /v1/events')).toEqual([]);
  });

  it("applies only the user's change over the label's newest version: a change saved meanwhile stays", async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 9 }] }));
    // the form started from "Bug" without a color; meanwhile someone colored it red and renamed it "Bugs"
    putEvents(t.store, t.org, [entry(t, 1, A, { name: 'Bug' })]);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      putEvents(t.store, t.org, [entry(t, 5, A, { name: 'Bugs', color: 'red' })]);
      return { events: [{ scope_seq: 5, received_at: null, event: { header: { ref: A } } }], next_before: null };
    });
    const base = { name: 'Bug', color: null, archived: false };
    // the user archived it only: the newer name and color stay
    await writeLabel(t.context, t.org, { ...base, archived: true }, { id: A, base });
    expect(await opened(t, 0)).toEqual({ name: 'Bugs', color: 'red', archived: true });
    // the user renamed it and chose a color: those win
    await writeLabel(t.context, t.org, { name: 'Defect', color: 'blue', archived: false }, { id: A, base });
    expect(await opened(t, 1)).toEqual({ name: 'Defect', color: 'blue' });
  });
});

describe('label names beyond U+FFFF', () => {
  it('counts code points: 50 astral characters are a name, 51 are not', () => {
    const smile = '\u{1F600}';
    expect(labelName(smile.repeat(50))).toBe(smile.repeat(50));
    expect(labelName(smile.repeat(51))).toBeNull();
  });
});
