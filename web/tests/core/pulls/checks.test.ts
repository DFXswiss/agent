// The state of a pull request as the hub keeps it (ADR-1137, ADR-1316 work package P2): the hub's row as far as the
// view reads it, and that row in the view's form - the merge state only while the hub holds it as current.
import { describe, expect, it } from 'vitest';
import { fromHub, type HubPull, isHubPull } from '../../../src/core/pulls/checks';

const SHA = 'a'.repeat(40);
const REF = { repo: 'Octo/Repo', number: 5 };

const row = (extra: Partial<Record<keyof HubPull | 'checks' | 'extra', unknown>> = {}): Record<string, unknown> => ({
  repo: 'octo/repo',
  number: 5,
  title: 'Add the login',
  author: 'octo-user',
  state: 'open',
  draft: false,
  base: 'develop',
  head: 'feature/login',
  head_sha: SHA,
  mergeable: 'conflict',
  mergeable_current: true,
  updated_at: '2026-12-15T10:00:00.000Z',
  ...extra,
});

describe('isHubPull', () => {
  it('takes a row of the hub with the fields the view reads, more fields as well', () => {
    expect(isHubPull(row())).toBe(true);
    expect(isHubPull(row({ mergeable: null, state: 'merged', extra: 'kept' }))).toBe(true);
    expect(isHubPull(row({ mergeable: 'clean', state: 'closed', head_sha: 'b'.repeat(64) }))).toBe(true);
    for (const migrations of ['passed', 'failed', 'pending', null]) expect(isHubPull(row({ migrations }))).toBe(true);
  });

  it('refuses a row of another form', () => {
    for (const bad of [
      { repo: '' },
      { number: 0 },
      { number: '5' },
      { title: 5 },
      { author: null },
      { state: 'dirty' },
      { draft: 'no' },
      { base: '' },
      { head: 7 },
      { head_sha: 'x' },
      { mergeable: 'dirty' },
      { mergeable_current: null },
      { updated_at: '' },
      { migrations: 'success' },
      { migrations: true },
    ])
      expect(isHubPull(row(bad as Partial<Record<keyof HubPull, unknown>>))).toBe(false);
    expect(isHubPull('row')).toBe(false);
  });
});

describe('fromHub', () => {
  it('names the conflict of an open pull request whose merge state is current', () => {
    expect(fromHub(REF, row() as unknown as HubPull)).toEqual({
      repo: 'Octo/Repo',
      number: 5,
      found: true,
      title: 'Add the login',
      state: 'open',
      draft: false,
      merged: false,
      mergeable: false,
      mergeable_state: 'dirty',
      head_ref: 'feature/login',
      head_sha: SHA,
      head_repo: 'Octo/Repo',
      base_ref: 'develop',
      url: 'https://github.com/Octo/Repo/pull/5',
      updated_at: '2026-12-15T10:00:00.000Z',
      opened_by: 'octo-user',
    });
    expect(fromHub(REF, row({ mergeable: 'clean' }) as unknown as HubPull)).toMatchObject({
      mergeable: true,
      mergeable_state: 'clean',
    });
  });

  it('is "being checked" without a current merge state, and ended for a merged or closed one', () => {
    for (const extra of [{ mergeable: null }, { mergeable_current: false }])
      expect(fromHub(REF, row(extra) as unknown as HubPull)).toMatchObject({
        mergeable: null,
        mergeable_state: 'unknown',
      });
    expect(fromHub(REF, row({ state: 'merged' }) as unknown as HubPull)).toMatchObject({
      state: 'closed',
      merged: true,
      mergeable: null,
    });
    expect(fromHub(REF, row({ state: 'closed' }) as unknown as HubPull)).toMatchObject({
      state: 'closed',
      merged: false,
    });
    // an author that is no GitHub login names nobody
    expect(fromHub(REF, row({ author: 'not a login' }) as unknown as HubPull)).toMatchObject({ opened_by: null });
  });

  it("shows the hub's judgement of the migrations and none for a head without one (ADR-386, ADR-4550)", () => {
    for (const migrations of ['passed', 'failed', 'pending'])
      expect(fromHub(REF, row({ migrations }) as unknown as HubPull)).toMatchObject({ migrations });
    // null: no migration; absent: a hub from before the field
    for (const none of [{ migrations: null }, {}])
      expect(fromHub(REF, row(none) as unknown as HubPull)).not.toHaveProperty('migrations');
  });

  it('takes nothing from a check of the name agent/migrations: anybody may post one, another App as well', () => {
    const check = (kind: string, conclusion: string, started_at: string) => ({
      kind,
      name: 'agent/migrations',
      workflow: '',
      status: 'completed',
      conclusion,
      started_at,
    });
    const green = [
      check('check_run', 'success', '2026-12-30T12:00:00.000Z'),
      check('status', 'success', '2026-12-30T12:00:00.000Z'),
    ];
    expect(fromHub(REF, row({ checks: green }) as unknown as HubPull)).not.toHaveProperty('migrations');
    expect(fromHub(REF, row({ checks: green, migrations: 'failed' }) as unknown as HubPull).migrations).toBe('failed');
    const red = [check('check_run', 'failure', '2026-12-30T12:00:00.000Z')];
    expect(fromHub(REF, row({ checks: red, migrations: 'passed' }) as unknown as HubPull).migrations).toBe('passed');
  });
});
