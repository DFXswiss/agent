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
const TO = '2026-12-27T11:00:00.000Z';
const ANSWER = {
  to: TO,
  times: [60, 120],
  lines: [LINE, OTHER],
  held: 12,
  scarcest: 'installation:31',
  next_after: null,
};

describe('the GitHub quota over time', () => {
  it('keeps the figures of the hub: a zero stays a zero and a gap a gap', () => {
    const found = parseGitHubQuota(ANSWER);
    expect(found.lines.map((line) => line.values)).toEqual([
      [null, 0],
      [100, 0.1],
    ]);
    expect(found.lines[0]?.now).toEqual({ percent: 0, resetAt: Date.parse('2026-12-27T11:00:00.000Z') });
    expect([found.held, found.scarcest, found.after]).toEqual([12, 'installation:31', null]);
    expect(quotaChart({ ...found, scarcest: null })).toEqual({
      x: [60, 120],
      series: [
        { metric: 'installation:31', values: [null, 0] },
        { metric: 'account:7', values: [100, 0.1] },
      ],
    });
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

  /** A hub that answers page by page, by the `after` of the request. */
  const paged = (pages: Record<string, unknown>) => {
    const asked: string[] = [];
    const client = {
      request: (_method: string, target: string) => {
        const { searchParams } = new URL(target, 'https://hub.test');
        const after = searchParams.get('after') ?? '';
        asked.push(`${after} ${searchParams.get('to') ?? ''}`);
        return Promise.resolve(pages[after]);
      },
    };
    return { asked, load: () => loadGitHubQuota({ client } as unknown as RequestsContext, '1h') };
  };

  it('names the scarcest identity of the hub, none while none has a running window', async () => {
    expect((await paged({ '': ANSWER }).load()).scarcest?.identity).toBe('installation:31');
    expect((await paged({ '': { ...ANSWER, scarcest: null } }).load()).scarcest).toBeNull();
  });

  it("shows the lines of every page in the window of the first, with the hub's figures of all", async () => {
    const last = { ...LINE, identity: 'installation:32', now: null, values: [20, 10] };
    const { asked, load } = paged({
      // the scarcest identity is on the next page
      '': { ...ANSWER, lines: [OTHER], next_after: 'account:7' },
      'account:7': { ...ANSWER, to: 'x', lines: [LINE], next_after: 'installation:31' },
      'installation:31': { ...ANSWER, lines: [last] },
    });
    const found = await load();
    expect(asked).toEqual([' ', `account:7 ${TO}`, `installation:31 ${TO}`]);
    expect(found.lines.map((line) => [line.identity, line.values])).toEqual([
      ['installation:31', [null, 0]],
      ['installation:32', [20, 10]],
      ['account:7', [100, 0.1]],
    ]);
    expect([found.held, found.scarcest?.identity]).toEqual([12, 'installation:31']);
  });

  it('refuses a page that leads back to itself and one of another window', async () => {
    const page = { ...ANSWER, next_after: 'account:7' };
    await expect(paged({ '': page, 'account:7': page }).load()).rejects.toThrow(HubError);
    const moved = { ...ANSWER, times: [120, 180] };
    await expect(paged({ '': page, 'account:7': moved }).load()).rejects.toThrow(HubError);
  });

  it('refuses a page with another number of steps that begins at the same time', async () => {
    const longer = { ...ANSWER, times: [60, 120, 180], lines: [{ ...LINE, values: [null, 0, 0] }] };
    const { asked, load } = paged({ '': { ...ANSWER, next_after: 'account:7' }, 'account:7': longer });
    await expect(load()).rejects.toThrow(HubError);
    expect(asked).toHaveLength(2);
  });

  it('keeps the order of the pages for lines the order cannot tell apart', async () => {
    const again = { ...OTHER, values: [50, 40] };
    const { load } = paged({
      '': { ...ANSWER, lines: [OTHER], next_after: 'account:7' },
      'account:7': { ...ANSWER, lines: [again] },
    });
    expect((await load()).lines.map((line) => line.values)).toEqual([
      [100, 0.1],
      [50, 40],
    ]);
  });

  it.each([
    ['no object', null],
    ['no end of the window', { ...ANSWER, to: undefined }],
    ['no times', { ...ANSWER, times: 'x' }],
    ['a time that is no count', { ...ANSWER, times: [60, -1] }],
    ['no lines', { ...ANSWER, lines: null }],
    ['no count of held requests', { ...ANSWER, held: 1.5 }],
    ['a next page that is no text', { ...ANSWER, next_after: undefined }],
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
