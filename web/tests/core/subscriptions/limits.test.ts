// U-WEB-subscriptions (limits, SUB-LIMITS): the history of the limits of one own subscription – the target of a page
// (the first without a cursor, the next with the hub's `next_cursor`), the answer of
// `GET /v1/subscriptions/{id}/limits` checked limit by limit and taken as it is (every state is the hub's), and
// `unavailable` for a malformed answer.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { limitsTarget, loadLimits, parseLimits } from '../../../src/core/subscriptions/limits';

const SUB = '0190f000-0000-7000-8000-000000000601';
const at = (text: string) => Date.parse(text);

const BLOCKED = {
  id: '0190f000-0000-7000-8000-000000000701',
  at: '2026-12-01T12:30:00.000Z',
  kind: 'blocked',
  status: '401',
  model: null,
  reason: null,
  identity: '3',
  until: null,
  session_id: '0190f000-0000-7000-8000-000000000801',
  task_id: '0190f000-0000-7000-8000-000000000901',
  readable: true,
  wg_id: '0190f000-0000-7000-8000-000000000a01',
  org_id: '0190f000-0000-7000-8000-000000000b01',
  device_id: '0190f000-0000-7000-8000-000000000c01',
  end: null,
};
const REFUSED = {
  ...BLOCKED,
  id: '0190f000-0000-7000-8000-000000000702',
  kind: 'runner_refused',
  status: null,
  reason: 'record_unreadable',
  until: '2026-12-01T12:35:00.000Z',
  readable: false,
  task_id: null,
  wg_id: null,
  org_id: null,
  device_id: null,
  end: { cause: 'until', at: '2026-12-01T12:35:00.000Z' },
};
const MODEL = {
  ...BLOCKED,
  id: '0190f000-0000-7000-8000-000000000703',
  kind: 'refused_model',
  status: 'model_not_in_plan',
  model: 'model-x',
  end: { cause: 'version', at: null },
};

const page = (limits: readonly unknown[], next: string | null = null) => ({
  subscription_id: SUB,
  primary: false,
  version: 3,
  at: '2026-12-01T13:00:00.000Z',
  limits,
  next_cursor: next,
});

describe('the limits of a subscription', () => {
  it('reads the first page without a cursor and the next with the hub’s', () => {
    expect(limitsTarget(SUB, null)).toBe(`/v1/subscriptions/${SUB}/limits`);
    expect(limitsTarget(SUB, 'abc-_1')).toBe(`/v1/subscriptions/${SUB}/limits?cursor=abc-_1`);
    expect(limitsTarget('a/b', null)).toBe('/v1/subscriptions/a%2Fb/limits');
  });

  it('takes every limit as the hub names it', () => {
    expect(parseLimits(page([BLOCKED, REFUSED, MODEL], 'next'))).toEqual({
      primary: false,
      nextCursor: 'next',
      limits: [
        {
          id: BLOCKED.id,
          at: at(BLOCKED.at),
          kind: 'blocked',
          status: '401',
          model: null,
          reason: null,
          identity: '3',
          until: null,
          sessionId: BLOCKED.session_id,
          taskId: BLOCKED.task_id,
          readable: true,
          orgId: BLOCKED.org_id,
          deviceId: BLOCKED.device_id,
          end: null,
        },
        {
          id: REFUSED.id,
          at: at(REFUSED.at),
          kind: 'runner_refused',
          status: null,
          model: null,
          reason: 'record_unreadable',
          identity: '3',
          until: at('2026-12-01T12:35:00.000Z'),
          sessionId: REFUSED.session_id,
          taskId: null,
          readable: false,
          orgId: null,
          deviceId: null,
          end: { cause: 'until', at: at('2026-12-01T12:35:00.000Z') },
        },
        expect.objectContaining({
          kind: 'refused_model',
          status: 'model_not_in_plan',
          model: 'model-x',
          end: { cause: 'version', at: null },
        }),
      ],
    });
    expect(parseLimits({ ...page([]), primary: true })).toEqual({ primary: true, limits: [], nextCursor: null });
  });

  it.each([
    ['no object', null],
    ['no list', { ...page([]), limits: null }],
    ['no primary flag', { ...page([]), primary: 'no' }],
    ['a cursor that is no text', page([], 5 as never)],
    ['an empty cursor', page([], '')],
    ['a limit that is no object', page(['noise'])],
    ['no readable flag', page([{ ...BLOCKED, readable: 'yes' }])],
    ['no ID', page([{ ...BLOCKED, id: null }])],
    ['an unknown kind', page([{ ...BLOCKED, kind: 'guessed' }])],
    ['an unknown status', page([{ ...BLOCKED, status: '500' }])],
    ['a time that is none', page([{ ...BLOCKED, at: 'yesterday' }])],
    ['an end time that is no text', page([{ ...BLOCKED, until: 5 }])],
    ['an empty model', page([{ ...BLOCKED, model: '' }])],
    ['an end that is no object', page([{ ...BLOCKED, end: 'until' }])],
    ['an unknown cause of an end', page([{ ...BLOCKED, end: { cause: 'guessed', at: null } }])],
    ['an end at no time', page([{ ...BLOCKED, end: { cause: 'until', at: 'soon' } }])],
  ])('is unavailable with %s', (_name, body) => {
    expect(() => parseLimits(body)).toThrow(HubError);
  });

  it('loads a page through the request client', async () => {
    const asked: string[] = [];
    const context = {
      client: {
        request: async (method: string, target: string) => {
          asked.push(`${method} ${target}`);
          return page([BLOCKED]);
        },
      },
    } as never;
    const loaded = await loadLimits(context, SUB, 'next');
    expect(loaded.limits.map((limit) => limit.id)).toEqual([BLOCKED.id]);
    expect(asked).toEqual([`GET /v1/subscriptions/${SUB}/limits?cursor=next`]);
  });
});
