// U-WEB-subscriptions (workspace hours, WS-HOURS, ADR-896 section 8): the token use per hour of a whole workspace –
// the target of the read for the active organization and the span of the range switch, the answer of
// `GET /v1/orgs/{org}/usage/hours` checked hour by hour and line by line (oldest hour first, every line in the order of
// the hours), one series per person or per access kind in the hub's order with the hub's values, no series when nobody
// used anything, and a malformed answer as `unavailable`.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { historyRange } from '../../../src/core/subscriptions/summary';
import {
  ACCESS_KINDS,
  loadWorkspaceHours,
  parseWorkspaceHours,
  REST,
  SERIES,
  SPLITS,
  workspaceChart,
  workspaceHoursTarget,
  workspaceParts,
  workspaceSeriesOf,
} from '../../../src/core/subscriptions/workspace-hours';

const T = Date.parse('2026-12-02T12:07:30.000Z');
const at = (text: string) => Date.parse(text);
const ORG = '0190f000-0000-7000-8000-0000000000a1';
const ANA = '0190f000-0000-7000-8000-0000000000b1';
const BEN = '0190f000-0000-7000-8000-0000000000b2';
const ZONE = process.env.TZ;

afterEach(() => {
  process.env.TZ = ZONE ?? 'UTC';
  vi.useRealTimers();
});

/** An answer of the hub whose hours come newest first (the client orders them). */
const answer = {
  since: '2026-12-02T10:00:00.000Z',
  until: '2026-12-02T12:07:30.000Z',
  minute: 0,
  total: 1311,
  hours: [
    { start: '2026-12-02T12:00:00.000Z', tokens: 11 },
    { start: '2026-12-02T10:00:00.000Z', tokens: 1300 },
    { start: '2026-12-02T11:00:00.000Z', tokens: 0 },
  ],
  people: [
    { user_id: ANA, total: 1210, tokens: [10, 1200, 0] },
    { user_id: BEN, total: 101, tokens: [1, 100, 0] },
  ],
  categories: [
    { category: 'pool', total: 1200, tokens: [0, 1200, 0] },
    { category: 'own_key', total: 111, tokens: [11, 100, 0] },
  ],
  people_rest: null,
  categories_rest: null,
};

describe('every answer the hub gives for a range of a workspace', () => {
  const ORDER = 'w'.repeat(22);
  const people = Array.from({ length: 6 }, (_, index) => `0190f000-0000-7000-8000-0000000000c${index}`);

  /** The hub's answer (`agent_hub.subscriptions.tokens.answer`): first the order with its figures null, then every hour
   *  of the span, six people and every access kind, each split beyond `SERIES` lines with the hub's rest. */
  async function request(_method: string, target: string) {
    const query = new URL(target, 'https://hub.invalid').searchParams;
    const since = Date.parse(query.get('since')!);
    const until = Date.parse(query.get('until')!);
    const head = { since: new Date(since).toISOString(), until: new Date(until).toISOString() };
    const minute = Number(query.get('minute'));
    if (!query.has('order')) {
      const nulls = {
        total: null,
        hours: null,
        people: null,
        categories: null,
        people_rest: null,
        categories_rest: null,
      };
      return { ...head, minute, ...nulls, order: { id: ORDER, state: 'working' } };
    }
    const count = Math.ceil((until - since) / 3_600_000);
    const tokens = (seed: number) => Array.from({ length: count }, (_, index) => ((index + 1) * seed) % 11);
    const lines = (key: string, keys: readonly string[]) =>
      keys.map((value, index) => {
        const found = tokens(index + 1);
        return { [key]: value, total: found.reduce((sum, item) => sum + item, 0), tokens: found };
      });
    const persons = lines('user_id', people);
    const kinds = lines('category', ACCESS_KINDS);
    const hours = Array.from({ length: count }, (_, index) =>
      persons.reduce((sum, line) => sum + line.tokens[index]!, 0),
    );
    const rest = (split: typeof persons) => {
      const left = hours.map((hour, index) =>
        split.slice(0, SERIES - 1).reduce((sum, line) => sum - line.tokens[index]!, hour),
      );
      return { count: split.length - SERIES + 1, total: left.reduce((sum, item) => sum + item, 0), tokens: left };
    };
    return {
      ...head,
      minute,
      total: hours.reduce((sum, item) => sum + item, 0),
      hours: hours.map((found, index) => ({ start: new Date(since + index * 3_600_000).toISOString(), tokens: found })),
      people: persons,
      // the access kinds' lines add up to the same hours only in the hub; the client takes them as they come
      categories: kinds,
      people_rest: rest(persons),
      categories_rest: rest(persons),
      prepared: count % 2 === 0,
    };
  }

  it.each(['1h', '5h', '24h', '7d', '30d', '90d'].flatMap((range) => [0, 330, 345, -210].map((zone) => [range, zone])))(
    'reads the bars of %s in a zone %i minutes east without a failure',
    async (range, zone) => {
      vi.useFakeTimers({ now: T });
      const context = { client: { request } } as never;
      const read = loadWorkspaceHours(
        context,
        ORG,
        historyRange(range as string),
        T,
        () => true,
        () => -zone,
      );
      await vi.advanceTimersByTimeAsync(100);
      const found = await read;
      expect(found.people).toHaveLength(6);
      expect(found.categories.map((line) => line.key)).toEqual([...ACCESS_KINDS]);
      expect(found.peopleRest?.count).toBe(3);
      for (const split of SPLITS) expect(workspaceChart(found, split).series).toHaveLength(SERIES);
    },
  );
});

describe('the read of a workspace', () => {
  it('asks the hub for the organization and the span of the range in the hours of the viewer', async () => {
    expect(workspaceHoursTarget(ORG, { since: at('2026-12-02T06:30:00.000Z'), until: T, minute: 30 })).toBe(
      `/v1/orgs/${ORG}/usage/hours?since=2026-12-02T06%3A30%3A00.000Z&until=2026-12-02T12%3A07%3A30.000Z&minute=30`,
    );
    expect(workspaceHoursTarget('a/b', { since: T, until: T, minute: 0 })).toContain('/v1/orgs/a%2Fb/usage/hours?');
    const asked: string[] = [];
    const context = {
      client: {
        request: async (method: string, target: string) => {
          asked.push(`${method} ${target}`);
          return answer;
        },
      },
    } as never;
    const east = () => -330;
    const found = await loadWorkspaceHours(context, ORG, historyRange('5h'), T, undefined, east);
    expect(found).toEqual(parseWorkspaceHours(answer));
    expect(asked).toEqual([
      `GET ${workspaceHoursTarget(ORG, { since: at('2026-12-02T06:30:00.000Z'), until: T, minute: 30 })}`,
    ]);
    process.env.TZ = 'UTC';
    await loadWorkspaceHours(context, ORG, historyRange('1h'), T);
    expect(asked.at(-1)).toBe(
      `GET ${workspaceHoursTarget(ORG, { since: at('2026-12-02T11:00:00.000Z'), until: T, minute: 0 })}`,
    );
  });

  it('asks again by the order until the hub has made the figures, and no longer once the read was replaced', async () => {
    vi.useFakeTimers();
    const asked: string[] = [];
    const none = { total: null, hours: null, people: null, categories: null };
    const placed = { ...answer, ...none, order: { id: 'a'.repeat(22), state: 'working' } };
    let answers: unknown[] = [placed, answer];
    const context = {
      client: {
        request: async (_method: string, target: string) => {
          asked.push(target);
          return answers.length > 1 ? answers.shift() : answers[0];
        },
      },
    } as never;
    const target = workspaceHoursTarget(ORG, { since: at('2026-12-02T11:00:00.000Z'), until: T, minute: 0 });
    let live = true;
    const load = () =>
      loadWorkspaceHours(
        context,
        ORG,
        historyRange('1h'),
        T,
        () => live,
        () => 0,
      );
    const read = load();
    await vi.advanceTimersByTimeAsync(100);
    expect(await read).toEqual(parseWorkspaceHours(answer));
    expect(asked).toEqual([target, `${target}&order=${'a'.repeat(22)}`]);
    asked.length = 0;
    answers = [placed];
    const replaced = expect(load()).rejects.toMatchObject({ code: 'unavailable' });
    live = false;
    await vi.advanceTimersByTimeAsync(5000);
    await replaced;
    expect(asked).toEqual([target]);
    // a read nobody can replace is asked for to its end
    process.env.TZ = 'UTC';
    answers = [placed, answer];
    const alone = loadWorkspaceHours(context, ORG, historyRange('1h'), T);
    await vi.advanceTimersByTimeAsync(100);
    expect(await alone).toEqual(parseWorkspaceHours(answer));
    // a page from before the orders reads the answer without figures as malformed, never as no use
    expect(() => parseWorkspaceHours(placed)).toThrow(HubError);
  });

  it("orders the hours oldest first and every line with them, keeping the hub's totals", () => {
    const found = parseWorkspaceHours(answer);
    expect(found.hours).toEqual([
      { start: at('2026-12-02T10:00:00.000Z'), tokens: 1300 },
      { start: at('2026-12-02T11:00:00.000Z'), tokens: 0 },
      { start: at('2026-12-02T12:00:00.000Z'), tokens: 11 },
    ]);
    expect(found.total).toBe(1311);
    expect(found.people).toEqual([
      { key: ANA, total: 1210, tokens: [1200, 0, 10] },
      { key: BEN, total: 101, tokens: [100, 0, 1] },
    ]);
    expect(found.categories).toEqual([
      { key: 'pool', total: 1200, tokens: [1200, 0, 0] },
      { key: 'own_key', total: 111, tokens: [100, 0, 11] },
    ]);
  });

  it("draws one series per line of the chosen split in the hub's order, none when nothing was used", () => {
    const found = parseWorkspaceHours(answer);
    expect(SPLITS).toEqual(['person', 'category']);
    const people = workspaceChart(found, 'person');
    expect(people.x).toEqual([
      at('2026-12-02T10:00:00.000Z') / 1000,
      at('2026-12-02T11:00:00.000Z') / 1000,
      at('2026-12-02T12:00:00.000Z') / 1000,
    ]);
    expect(people.series).toEqual([
      { metric: workspaceSeriesOf('person', ANA), values: [1200, 0, 10] },
      { metric: workspaceSeriesOf('person', BEN), values: [100, 0, 1] },
    ]);
    expect(workspaceChart(found, 'category').series.map((series) => series.metric)).toEqual([
      'category:pool',
      'category:own_key',
    ]);
    const unused = parseWorkspaceHours({
      ...answer,
      total: 0,
      people: [],
      categories: [],
      hours: answer.hours.map((hour) => ({ ...hour, tokens: 0 })),
    });
    expect(workspaceChart(unused, 'person')).toEqual({ x: people.x, series: [] });
  });

  it("draws at most four parts a bar: beyond four lines the first three and the hub's sum of the others", () => {
    expect(SERIES).toBe(4);
    const line = (key: string, total: number) => ({ user_id: key, total, tokens: [0, total, 0] });
    const five = {
      ...answer,
      people: ['a', 'b', 'c', 'd', 'e'].map((key, index) => line(key, 50 - index * 10)),
      people_rest: { count: 2, total: 30, tokens: [0, 30, 0] },
      categories_rest: null,
    };
    const found = parseWorkspaceHours(five);
    expect(found.peopleRest).toEqual({ count: 2, total: 30, tokens: [30, 0, 0] });
    expect(workspaceParts(found, 'person')).toEqual([
      { key: 'a', count: null, tokens: [50, 0, 0] },
      { key: 'b', count: null, tokens: [40, 0, 0] },
      { key: 'c', count: null, tokens: [30, 0, 0] },
      { key: REST, count: 2, tokens: [30, 0, 0] },
    ]);
    expect(workspaceChart(found, 'person').series.map((series) => series.metric)).toEqual([
      'person:a',
      'person:b',
      'person:c',
      'person:rest',
    ]);
    // the other split has no sum: every line
    expect(workspaceParts(found, 'category').map((part) => part.key)).toEqual(['pool', 'own_key']);
    const kinds = parseWorkspaceHours({
      ...answer,
      categories: ACCESS_KINDS.map((category) => ({ category, total: 1, tokens: [0, 1, 0] })),
      categories_rest: { count: 3, total: 3, tokens: [0, 3, 0] },
    });
    expect(kinds.categoriesRest).toEqual({ count: 3, total: 3, tokens: [3, 0, 0] });
    expect(workspaceParts(kinds, 'category').map((part) => [part.key, part.count])).toEqual([
      ['pool', null],
      ['shared', null],
      ['own_subscription', null],
      [REST, 3],
    ]);
  });

  it('says whether the hub summed every hour; an older hub, which sends nothing, did', () => {
    expect(parseWorkspaceHours(answer).prepared).toBe(true);
    expect(parseWorkspaceHours({ ...answer, prepared: true }).prepared).toBe(true);
    expect(parseWorkspaceHours({ ...answer, prepared: false }).prepared).toBe(false);
  });

  it('knows every access kind of the hub', () => {
    expect(ACCESS_KINDS).toEqual(['pool', 'shared', 'own_subscription', 'own_key', 'platform', 'unknown']);
    for (const category of ACCESS_KINDS) {
      const one = { ...answer, categories: [{ category, total: 1311, tokens: [11, 1300, 0] }] };
      expect(parseWorkspaceHours(one).categories[0]!.key).toBe(category);
    }
  });

  it('is unavailable when it is malformed', () => {
    const person = answer.people[0]!;
    const broken: unknown[] = [
      null,
      [],
      { ...answer, hours: null },
      { ...answer, people: null },
      { ...answer, categories: {} },
      { ...answer, total: -1 },
      { ...answer, total: 1.5 },
      { ...answer, prepared: null },
      { ...answer, prepared: 0 },
      { ...answer, hours: [{ start: 'never', tokens: 1 }] },
      { ...answer, hours: [{ start: 7, tokens: 1 }] },
      { ...answer, hours: [null] },
      { ...answer, hours: [{ start: answer.since, tokens: -1 }] },
      { ...answer, people: [{ ...person, user_id: '' }] },
      { ...answer, people: [{ ...person, user_id: 7 }] },
      { ...answer, people: [{ ...person, total: -1 }] },
      { ...answer, people: [{ ...person, tokens: [1, 2] }] },
      { ...answer, people: [{ ...person, tokens: [1, 2, -3] }] },
      { ...answer, people: [{ ...person, tokens: null }] },
      { ...answer, people: [null] },
      { ...answer, categories: [{ category: 'workspace', total: 1, tokens: [0, 1, 0] }] },
      { ...answer, people_rest: undefined },
      { ...answer, people_rest: 7 },
      { ...answer, categories_rest: { count: 1, total: 1, tokens: [0, 1, 0] } },
      { ...answer, categories_rest: { count: 2.5, total: 1, tokens: [0, 1, 0] } },
      { ...answer, people_rest: { count: 2, total: -1, tokens: [0, 1, 0] } },
      { ...answer, people_rest: { count: 2, total: 1, tokens: [0, 1] } },
      { ...answer, people_rest: { count: 2, total: 1, tokens: [0, 1, -1] } },
      { ...answer, people_rest: { count: 2, total: 1, tokens: null } },
    ];
    for (const body of broken) {
      expect(() => parseWorkspaceHours(body), JSON.stringify(body)).toThrow(HubError);
    }
  });
});
