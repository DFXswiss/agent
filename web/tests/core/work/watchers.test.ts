// Watchers and mentions in the web client (ADR-906 section 9; WM-17): the hub's list in its form (the contract's
// fixtures), the people a person may name (only active people of the log who read the workgroup, invariant 2), and the
// written form of a mention both clients read.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { OrgState } from '../../../src/core/log/state';
import {
  byName,
  MENTION_MAX,
  mentionedIn,
  mentionParts,
  mentionText,
  nameable,
  parseWatcherPage,
  postMentions,
  setWatching,
} from '../../../src/core/work/watchers';

const FIXTURES = join(import.meta.dirname, '../../../../contracts/fixtures/api');
const fixture = (path: string): unknown => JSON.parse(readFileSync(join(FIXTURES, path), 'utf8'));

const A = '01930011-0000-7000-8000-000000000011';
const B = '01930012-0000-7000-8000-000000000012';
const C = '01930013-0000-7000-8000-000000000013';
const D = '01930014-0000-7000-8000-000000000014';
const WG = '01930002-0000-7000-8000-000000000002';

describe('the list of the watchers', () => {
  it('takes the contract valid answers and refuses the invalid ones', () => {
    expect(parseWatcherPage(fixture('task-watchers.response/valid/basic.json'))).toEqual({
      watchers: [
        { user_id: A, since: '2026-12-11T10:00:00.000Z', source: 'manual' },
        { user_id: B, since: '2026-12-11T09:00:00.000Z', source: 'assignee' },
      ],
      next: null,
      total: 2,
    });
    expect(parseWatcherPage(fixture('task-watchers.response/valid/empty.json'))?.total).toBe(0);
    for (const name of ['unknown-source', 'missing-total']) {
      expect(parseWatcherPage(fixture(`task-watchers.response/invalid/${name}.json`)), name).toBeNull();
    }
    const one = { user_id: A, since: '2026-12-11T10:00:00.000Z', source: 'manual' };
    for (const bad of [
      null,
      { watchers: 'none', next_before: null, total: 0 },
      { watchers: Array.from({ length: 201 }, () => one), next_before: null, total: 201 },
      { watchers: [one], next_before: 7, total: 1 },
      { watchers: [one], next_before: null, total: -1 },
    ]) {
      expect(parseWatcherPage(bad)).toBeNull();
    }
  });

  it('takes a watch only when the hub answers what was asked', async () => {
    const client = (answer: unknown) => ({ request: async () => answer }) as never;
    await expect(setWatching({ client: client({ task_id: C, watching: true }) }, C, true)).resolves.toBe(true);
    await expect(setWatching({ client: client({ task_id: C, watching: false }) }, C, true)).rejects.toThrow();
    await expect(setWatching({ client: client({ task_id: D, watching: false }) }, C, false)).rejects.toThrow();
  });
});

describe('whom a person may name', () => {
  // a log with A and B reading the workgroup, C a removed member, D a device
  const state = {
    principals: new Map([
      [A, { id: A, kind: 'user' }],
      [B, { id: B, kind: 'user' }],
      [C, { id: C, kind: 'user' }],
      [D, { id: D, kind: 'device' }],
    ]),
    member: (id: string) => (id === C ? null : { id }),
    wgAccess: (id: string, wg: string) => (wg === WG && (id === A || id === B || id === D) ? 'write' : null),
  } as unknown as OrgState;

  it('offers only active people who read the task workgroup, in a stable order, without the writer', () => {
    expect(nameable(state, WG, null)).toEqual([A, B]);
    expect(nameable(state, WG, A)).toEqual([B]);
    expect(nameable(state, '01930009-0000-7000-8000-000000000009', null)).toEqual([]);
    expect(nameable(null, WG, A)).toEqual([]);
  });
});

describe('a mention in a sealed text', () => {
  it('is written in the form both clients read, without a bracket or a line break of the name', () => {
    expect(mentionText('Ada Lovelace', A)).toBe(`@[Ada Lovelace](user:${A})`);
    expect(mentionText('Ada]\n(x)', A)).toBe(`@[Ada(x)](user:${A})`);
    expect(mentionText(' ] ', A)).toBe(`@[?](user:${A})`);
  });

  it('orders people by their shown name, two of one name by their ID', () => {
    const names: Record<string, string> = { [A]: 'Bob', [B]: 'Ada', [C]: 'Ada' };
    expect(byName([A, C, B], (user) => names[user]!)).toEqual([
      { user: B, name: 'Ada' },
      { user: C, name: 'Ada' },
      { user: A, name: 'Bob' },
    ]);
    expect(byName([C, B], (user) => names[user]!).map((item) => item.user)).toEqual([B, C]);
  });

  it('names each person once, in order, all of them - never cut at the hub bound', () => {
    const text = `Hi ${mentionText('Ada', A)} and ${mentionText('Bob', B)}, ${mentionText('Ada', A)}.`;
    expect(mentionedIn(text)).toEqual([A, B]);
    expect(mentionedIn('@[Ada](user:not-an-id) and plain @Ada')).toEqual([]);
    const many = Array.from({ length: 25 }, (_, index) =>
      mentionText(`P${index}`, `01930011-0000-7000-8000-${String(index).padStart(12, '0')}`),
    ).join(' ');
    // more than the hub takes: all of them, so the composer can refuse the prompt instead of cutting it silently
    expect(mentionedIn(many)).toHaveLength(25);
    expect(MENTION_MAX).toBe(20);
  });

  it('splits a text into its plain parts and its mentions', () => {
    expect(mentionParts(`Ask ${mentionText('Ada', A)} now`)).toEqual([
      { kind: 'text', text: 'Ask ' },
      { kind: 'mention', name: 'Ada', user: A },
      { kind: 'text', text: ' now' },
    ]);
    expect(mentionParts('no mention')).toEqual([{ kind: 'text', text: 'no mention' }]);
    // two mentions side by side, nothing before or after them
    expect(mentionParts(`${mentionText('Ada', A)}${mentionText('Bob', B)}`)).toEqual([
      { kind: 'mention', name: 'Ada', user: A },
      { kind: 'mention', name: 'Bob', user: B },
    ]);
  });

  it('names the people to the hub in IDs only, and nothing for nobody', async () => {
    const sent: unknown[] = [];
    const client = {
      request: async (_method: string, _path: string, options: { body: unknown }) => {
        sent.push(options.body);
        return { mentioned: [A], skipped: [B] };
      },
    } as never;
    await expect(postMentions({ client }, C, D, [A, B])).resolves.toEqual({ mentioned: [A], skipped: [B] });
    expect(sent).toEqual([{ event_id: D, user_ids: [A, B] }]);
    await expect(postMentions({ client }, C, D, [])).resolves.toEqual({ mentioned: [], skipped: [] });
    expect(sent).toHaveLength(1);
  });
});
