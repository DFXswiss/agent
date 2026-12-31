// The state of a pull request as the hub keeps it (ADR-1137, ADR-1316 work package P2): the hub's row as far as the
// view reads it, and that row in the view's form - the merge state only while the hub holds it as current.
import { describe, expect, it } from 'vitest';
import { fromHub, type HubPull, isHubPull, migrationStatus } from '../../../src/core/pulls/checks';

const SHA = 'a'.repeat(40);
const REF = { repo: 'Octo/Repo', number: 5 };

const row = (extra: Partial<Record<keyof HubPull | 'extra', unknown>> = {}): Record<string, unknown> => ({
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

  it('takes the commit status agent/migrations of the head from the hub row (ADR-386, ADR-1316)', () => {
    const status = (conclusion: string | null, status = 'completed', kind = 'status', name = 'agent/migrations') => ({
      kind,
      name,
      status,
      conclusion,
    });
    expect(migrationStatus(undefined)).toBeUndefined();
    expect(migrationStatus([])).toBeUndefined();
    expect(
      migrationStatus([
        'x',
        status('success', 'completed', 'check_run'),
        status('success', 'completed', 'status', 'lint'),
      ]),
    ).toBeUndefined();
    expect(migrationStatus([status('success')])).toBe('passed');
    expect(migrationStatus([status('failure')])).toBe('failed');
    expect(migrationStatus([status('error')])).toBe('failed');
    expect(migrationStatus([status(null, 'pending')])).toBe('pending');
    expect(fromHub(REF, row({ checks: [status('failure')] }) as unknown as HubPull)).toMatchObject({
      migrations: 'failed',
    });
    expect(fromHub(REF, row({ checks: [] }) as unknown as HubPull)).not.toHaveProperty('migrations');
    expect(isHubPull(row({ checks: [status('success')] }))).toBe(true);
    expect(isHubPull(row({ checks: 'x' }))).toBe(false);
  });

  it('takes the check run of the CI controller as well, and the worse of it and the status (ADR-871)', () => {
    const entry = (kind: string, conclusion: string | null, workflow = '') => ({
      kind,
      name: 'agent/migrations',
      workflow,
      status: conclusion === null ? 'in_progress' : 'completed',
      conclusion,
    });
    expect(migrationStatus([{ ...entry('check_run', null), status: 'queued' }])).toBe('pending');
    expect(migrationStatus([entry('check_run', null)])).toBe('pending');
    expect(migrationStatus([entry('check_run', 'success')])).toBe('passed');
    for (const conclusion of ['failure', 'timed_out', 'cancelled'])
      expect(migrationStatus([entry('check_run', conclusion)])).toBe('failed');
    // both stand: neither hides a failed or unfinished other one
    expect(migrationStatus([entry('status', 'success'), entry('check_run', 'success')])).toBe('passed');
    expect(migrationStatus([entry('status', 'success'), entry('check_run', null)])).toBe('pending');
    expect(migrationStatus([entry('status', null), entry('check_run', 'success')])).toBe('pending');
    expect(migrationStatus([entry('status', 'success'), entry('check_run', 'failure')])).toBe('failed');
    expect(migrationStatus([entry('status', 'failure'), entry('check_run', null)])).toBe('failed');
    // a job of a GitHub workflow of that name is not the migration check
    expect(migrationStatus([entry('check_run', 'failure', 'CI')])).toBeUndefined();
  });

  it('passes over an unfinished check run a clearly newer green status outlived, never a failed one (ADR-4550)', () => {
    const entry = (kind: string, conclusion: string | null, started_at: string | null) => ({
      kind,
      name: 'agent/migrations',
      workflow: '',
      status: conclusion === null ? 'in_progress' : 'completed',
      conclusion,
      started_at,
    });
    const run = (conclusion: string | null, at: string | null) => entry('check_run', conclusion, at);
    const status = (conclusion: string, at: string | null) => entry('status', conclusion, at);
    const began = '2026-12-30T10:00:00.000Z';
    expect(migrationStatus([run(null, began), status('success', '2026-12-30T10:01:01.000Z')])).toBe('passed');
    // within a minute, older, or without a time on either side the unfinished run counts
    expect(migrationStatus([run(null, began), status('success', '2026-12-30T10:01:00.000Z')])).toBe('pending');
    expect(migrationStatus([run(null, began), status('success', '2026-12-30T09:00:00.000Z')])).toBe('pending');
    expect(migrationStatus([run(null, null), status('success', '2026-12-30T10:05:00.000Z')])).toBe('pending');
    expect(migrationStatus([run(null, began), status('success', null)])).toBe('pending');
    // what failed is never lifted
    expect(migrationStatus([run('failure', began), status('success', '2026-12-30T10:05:00.000Z')])).toBe('failed');
    expect(migrationStatus([run(null, began), status('failure', '2026-12-30T10:05:00.000Z')])).toBe('failed');
  });
});
