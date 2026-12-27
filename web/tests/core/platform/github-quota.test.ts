// U-WEB-platform (GitHub quota, the owner's order of 2026-12-27): the target of `GET /v1/platform/github-quota`, the
// hub's answer line by line with its zeros and gaps, the scarcest identity as the hub names it, one series per identity,
// and a malformed answer as `unavailable`.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { loadGitHubQuota, parseGitHubQuota, quotaChart } from '../../../src/core/platform/github-quota';
import type { RequestsContext } from '../../../src/core/requests/client';

const LINE = {
  identity: 'installation:31',
  kind: 'installation',
  app: 'dfx-agent',
  account: 'example-org',
  now: { limit: 6750, remaining: 0, percent: 0, reset_at: '2026-12-27T11:00:00.000Z' },
  held: 12,
  values: [null, 0],
};
const OTHER = { ...LINE, identity: 'account:7', kind: 'account', app: null, now: null, held: 0, values: [100, 0.1] };
const ANSWER = { times: [60, 120], lines: [LINE, OTHER], held: 12, scarcest: 'installation:31', left_out: 2 };

describe('the GitHub quota over time', () => {
  it('keeps the figures of the hub: a zero stays a zero and a gap a gap', () => {
    const found = parseGitHubQuota(ANSWER);
    expect(found.lines.map((line) => line.values)).toEqual([
      [null, 0],
      [100, 0.1],
    ]);
    expect(found.scarcest?.now).toEqual({ percent: 0, resetAt: Date.parse('2026-12-27T11:00:00.000Z') });
    expect([found.held, found.leftOut]).toEqual([12, 2]);
    expect(quotaChart(found)).toEqual({
      x: [60, 120],
      series: [
        { metric: 'installation:31', values: [null, 0] },
        { metric: 'account:7', values: [100, 0.1] },
      ],
    });
  });

  it('names no scarcest identity while none has a running window', () => {
    expect(parseGitHubQuota({ ...ANSWER, lines: [OTHER], scarcest: null }).scarcest).toBeNull();
  });

  it('asks the hub for the period', async () => {
    const asked: string[] = [];
    const client = {
      request: (method: string, target: string) => {
        asked.push(`${method} ${target}`);
        return Promise.resolve(ANSWER);
      },
    };
    await loadGitHubQuota({ client } as unknown as RequestsContext, '90d');
    expect(asked).toEqual(['GET /v1/platform/github-quota?range=90d']);
  });

  it.each([
    ['no object', null],
    ['no times', { ...ANSWER, times: 'x' }],
    ['a time that is no count', { ...ANSWER, times: [60, -1] }],
    ['no lines', { ...ANSWER, lines: null }],
    ['no count of held requests', { ...ANSWER, held: 1.5 }],
    ['no count of the identities left out', { ...ANSWER, left_out: undefined }],
    ['a scarcest identity that is no text', { ...ANSWER, scarcest: 7 }],
    ['a line that is no object', { ...ANSWER, lines: [1] }],
    ['a line without an identity', { ...ANSWER, lines: [{ ...LINE, identity: 1 }] }],
    ['an unknown kind', { ...ANSWER, lines: [{ ...LINE, kind: 'robot' }] }],
    ['an App that is no text', { ...ANSWER, lines: [{ ...LINE, app: 1 }] }],
    ['an account that is no text', { ...ANSWER, lines: [{ ...LINE, account: 1 }] }],
    ['no values', { ...ANSWER, lines: [{ ...LINE, values: 'x' }] }],
    ['a value too few', { ...ANSWER, lines: [{ ...LINE, values: [0] }] }],
    ['a value above 100', { ...ANSWER, lines: [{ ...LINE, values: [0, 101] }] }],
    ['a current figure that is no object', { ...ANSWER, lines: [{ ...LINE, now: 1 }] }],
    ['a current share below 0', { ...ANSWER, lines: [{ ...LINE, now: { ...LINE.now, percent: -1 } }] }],
    ['a reset that is no text', { ...ANSWER, lines: [{ ...LINE, now: { ...LINE.now, reset_at: 1 } }] }],
    ['a reset that is no time', { ...ANSWER, lines: [{ ...LINE, now: { ...LINE.now, reset_at: 'x' } }] }],
  ])('refuses %s', (_name, body) => {
    expect(() => parseGitHubQuota(body)).toThrow(HubError);
  });
});
