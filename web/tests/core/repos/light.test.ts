// The hub's verdict on a branch as the page reads it (ADR-4679): the contract fixture, an older and a newer hub, and
// answers out of the form.
import { describe, expect, it } from 'vitest';
import fixture from '../../../../contracts/fixtures/api/pulls-summary.response/valid/light.json';
import { lightOf } from '../../../src/core/repos/light';
import { loadSummary } from '../../../src/core/repos/overview';
import { taskWorld } from '../tasks/world';
import { summary, summaryRepo } from './answers';

const [develop, staging, main] = fixture.repos[0]!.branches;
const red = develop!.light!;
const [rows, code] = red.red!.causes;

/** The verdict of the fixture's red branch with another cause. */
const withCause = (cause: unknown) => ({ ...red, red: { ...red.red, causes: [cause] } });

describe('the verdict on a branch', () => {
  it('names the causes of a red branch with their commits and pull requests', () => {
    expect(lightOf('develop', red)).toEqual({
      branch: 'develop',
      red: true,
      since: '2026-12-31T00:19:00.000Z',
      checks: ['heavy results check', 'types'],
      causes: [
        {
          kind: 'rows',
          reason: 'list_check_failed',
          since: '2026-12-31T00:19:00.000Z',
          entries: ['repository/contracts'],
          entriesTotal: 1,
          firstRed: null,
          lastGood: 'a'.repeat(40),
          unjudged: 0,
          pulls: [],
          unnamed: 0,
        },
        {
          kind: 'code',
          reason: 'failed_check',
          since: '2026-12-31T01:12:00.000Z',
          entries: [],
          entriesTotal: 0,
          firstRed: 'c'.repeat(40),
          lastGood: 'a'.repeat(40),
          unjudged: 1,
          pulls: [7, 8],
          unnamed: 0,
        },
      ],
    });
    expect(lightOf('staging', staging!.light)).toEqual({
      branch: 'staging',
      red: false,
      since: '2026-12-30T12:00:00.000Z',
      causes: [],
      checks: [],
    });
  });

  it('is none before the hub judged the branch and from a hub that does not say it', () => {
    expect(lightOf('main', main!.light)).toBeNull();
    expect(lightOf('main', undefined)).toBeNull();
  });

  it('reads a kind and a reason of a newer hub as unclear and without a reason', () => {
    const found = lightOf(
      'develop',
      withCause({ ...code, kind: 'weather', reason: 'storm', pulls: null, entries: [1] }),
    );
    expect(found?.causes[0]).toMatchObject({ kind: 'unclear', reason: null, pulls: null, entries: [] });
  });

  it('refuses an answer out of its form', () => {
    for (const bad of [
      'red',
      { ...red, since: 1 },
      { ...red, state: 'blue' },
      { ...red, red: null },
      { ...red, red: { ...red.red, causes: {} } },
      { ...red, red: { ...red.red, checks: 'types' } },
      withCause(null),
      withCause({ ...rows, since: null }),
      withCause({ ...rows, entries: null }),
      withCause({ ...rows, entries_total: -1 }),
      withCause({ ...rows, first_red_sha: 1 }),
      withCause({ ...rows, last_good_sha: undefined }),
      withCause({ ...rows, unjudged: 1.5 }),
      withCause({ ...rows, pulls: ['7'] }),
      withCause({ ...rows, pulls: 7 }),
      withCause({ ...rows, pulls_unnamed: null }),
    ]) {
      expect(lightOf('develop', bad), JSON.stringify(bad)).toBeUndefined();
    }
  });

  it('comes with the summary of the repositories, which it makes unreadable when it is out of its form', async () => {
    const t = await taskWorld();
    let answer: unknown = fixture;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/summary`, () => answer);
    const found = await loadSummary(t.context, t.org);
    expect(found.repos[0]!.lights.map((light) => [light.branch, light.red])).toEqual([
      ['develop', true],
      ['staging', false],
    ]);
    answer = summary([summaryRepo({ branches: [{ ...develop, light: 'red' }] })]);
    await expect(loadSummary(t.context, t.org)).rejects.toThrow();
  });
});
