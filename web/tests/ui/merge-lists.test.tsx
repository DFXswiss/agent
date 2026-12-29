// The list pages of the merge views in jsdom (`src/ui/merges/Merge…All.tsx`): the merge grants of a workgroup, the
// merge managers of its organization and the decision history of one merge. Each reads the hub's pages one after the
// other while the reader scrolls, asks the hub for the filter of its address, keeps the rows read when a page fails,
// changes a row in its place, and reads nothing while the switch `merge_requests` is off or the address names no list.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { routes as pullRoutes } from '../../src/ui/screens/github-pull/routes';
import { routes as settingsRoutes } from '../../src/ui/screens/wg-settings/routes';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { readOn, toEnd } from './reach';

const TIME = '2026-12-18T17:00:00.000Z';
const OTHER = '0193002d-0000-7000-8000-0000000000c1';
const REQUEST_ID = '0193002d-0000-7000-8000-0000000000a1';
const NEWER_ID = '0193002d-0000-7000-8000-0000000000a2';

const idOf = (index: number) => `0193002d-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`;

const open = (t: TaskWorld, path: string, on = true) => {
  if (on) act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
  return mount(t, [...settingsRoutes, ...pullRoutes] as never, path);
};

const queries = (t: TaskWorld, route: string) =>
  t.client.of(route).map((call) => Object.fromEntries(new URLSearchParams(call.target.split('?')[1])));

const rows = (id: string) => screen.getAllByTestId(id);

/** Chooses a destructive action in the menu of the first row that has one, and confirms it. */
function confirmDanger(prefix: string) {
  fireEvent.click(screen.getAllByTestId(`${prefix}.actions.more`)[0]!);
  fireEvent.click(screen.getByTestId(prefix));
  fireEvent.click(screen.getByTestId(`${prefix}.confirm.confirm`));
}

/** Lets the organization know the name of `user`: a verified `member.profile` of that person. */
function named(t: TaskWorld, user: string, name: string) {
  const header = { id: 'p1', kind: 'member.profile', ref: user, author: user, ts: '2026-12-18T09:00:00.000Z' };
  const entry = {
    org: t.org,
    scopeId: t.org,
    scopeSeq: 1,
    receivedAt: null,
    event: { header },
    status: 'verified',
    code: null,
    header,
    body: { display_name: name },
  } as EventEntry;
  act(() => putEvents(t.store, t.org, [entry]));
}

describe('the list page of the merge grants', () => {
  const page = (t: TaskWorld, query = '') => `/o/${t.org}/w/${t.wg}/settings/merge-grants${query}`;
  const route = (t: TaskWorld) => `GET /v1/workgroups/${t.wg}/merge-grants`;
  const grant = (t: TaskWorld, index: number, changes: Record<string, unknown> = {}) => ({
    id: idOf(index),
    person_id: t.me.id,
    repo: `dfxswiss/repo-${index}`,
    base: 'develop',
    release: false,
    until: null,
    set_by: t.me.id,
    set_at: TIME,
    revoked_by: null,
    revoked_at: null,
    ...changes,
  });
  const many = (t: TaskWorld, count: number, from = 0) =>
    Array.from({ length: count }, (_, index) => grant(t, from + index));

  it('reads the grants page by page, and keeps the rows when a page fails', async () => {
    const t = await taskWorld();
    let up = false;
    t.client.on(route(t), (_body, target) => {
      if (!target.includes('before=')) return { grants: many(t, 12), next_before: 'p2', total: 15, can_manage: false };
      if (!up) throw new HubError('unavailable', 503);
      return { grants: many(t, 3, 12), next_before: null };
    });
    open(t, page(t));
    await waitFor(() => expect(rows('merge.grants.row').length).toBeGreaterThan(0));
    expect(screen.getByTestId('merge.grants.all.title')).toHaveTextContent('Merge grants');
    expect(screen.getByTestId('merge.grants.all.back')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/settings`);
    // how many there are is said once the end is read
    expect(screen.queryByTestId('merge.grants.all.count')).toBeNull();
    toEnd('merge.grants.all.rows');
    readOn('merge.grants.all.rows');
    expect(await screen.findByTestId('merge.grants.all.rows.retry')).toBeVisible();
    expect(rows('merge.grants.row').length).toBeGreaterThan(0);
    up = true;
    readOn('merge.grants.all.rows');
    await waitFor(() => expect(screen.getByTestId('merge.grants.all.count')).toHaveAttribute('data-count', '15'));
    expect(queries(t, route(t))).toEqual([
      { limit: '50' },
      { limit: '50', before: 'p2' },
      { limit: '50', before: 'p2' },
    ]);
    // no control for a reader who is no merge manager
    expect(screen.queryByTestId('merge.grants.revoke.actions.more')).toBeNull();
  });

  it('drops a late further page of a filter chosen again, and keeps the rights of the newer answer', async () => {
    const t = await taskWorld();
    let late = () => {};
    let firsts = 0;
    t.client.on(route(t), async (_body, target) => {
      if (target.includes('before=')) {
        await new Promise<void>((resolve) => (late = resolve));
        return { grants: many(t, 3, 12), next_before: null };
      }
      if (target.includes('state=revoked'))
        return { grants: [grant(t, 90, { revoked_by: t.me.id, revoked_at: TIME })] };
      firsts += 1;
      // the reader is a merge manager when the list is read again, and one grant is gone
      return firsts === 1
        ? { grants: many(t, 12), next_before: 'p2', total: 15, can_manage: false }
        : { grants: many(t, 2), next_before: null, total: 2, can_manage: true };
    });
    const { router } = open(t, page(t));
    await waitFor(() => expect(rows('merge.grants.row').length).toBeGreaterThan(0));
    toEnd('merge.grants.all.rows');
    readOn('merge.grants.all.rows');
    await waitFor(() => expect(queries(t, route(t))).toContainEqual({ limit: '50', before: 'p2' }));
    await act(() => router.navigate(page(t, '?state=revoked')));
    await screen.findByTestId('merge.grants.revoked.line');
    await act(() => router.navigate(page(t)));
    await screen.findAllByTestId('merge.grants.revoke.actions.more');
    await act(async () => late());
    expect(rows('merge.grants.row')).toHaveLength(2);
    expect(screen.getAllByTestId('merge.grants.revoke.actions.more')).toHaveLength(2);
    expect(screen.getByTestId('merge.grants.all.count')).toHaveAttribute('data-count', '2');
  });

  it('reads every page before it orders the grants by name', async () => {
    const t = await taskWorld();
    t.client.on(route(t), (_body, target) =>
      target.includes('before=')
        ? { grants: many(t, 1, 2), next_before: null }
        : { grants: [grant(t, 0, { person_id: OTHER }), grant(t, 1)], next_before: 'p2', total: 3 },
    );
    open(t, page(t, '?sort=name'));
    // nobody scrolls: an order is one of the whole list, never of the rows read so far
    await waitFor(() => expect(rows('merge.grants.row')).toHaveLength(3));
    expect(queries(t, route(t))).toHaveLength(2);
  });

  it('asks the hub for the state of the address, and shows every state for an unknown one', async () => {
    const t = await taskWorld();
    const revoked = grant(t, 1, { revoked_by: t.me.id, revoked_at: TIME });
    t.client.on(route(t), (_body, target) => ({
      grants: target.includes('state=revoked') ? [revoked] : [grant(t, 0), revoked],
    }));
    open(t, page(t, '?state=revoked'));
    expect(await screen.findByTestId('merge.grants.revoked.line')).toHaveTextContent('Revoked');
    expect(rows('merge.grants.row')).toHaveLength(1);
    expect(queries(t, route(t))).toEqual([{ state: 'revoked', limit: '50' }]);
    cleanup();
    open(t, page(t, '?state=other'));
    await waitFor(() => expect(rows('merge.grants.row')).toHaveLength(2));
    expect(queries(t, route(t))[1]).toEqual({ limit: '50' });
  });

  it('lets a merge manager revoke a grant, which says so in its place, and says a refusal', async () => {
    const t = await taskWorld();
    let refused = true;
    t.client.on(route(t), () => ({ grants: many(t, 2), can_manage: true }));
    t.client.on(`POST /v1/workgroups/${t.wg}/merge-grants/${idOf(0)}/revoke`, () => {
      if (refused) throw new HubError('forbidden', 403, { reason: 'not_merge_manager' });
      return grant(t, 0, { revoked_by: t.me.id, revoked_at: TIME });
    });
    open(t, page(t));
    await screen.findAllByTestId('merge.grants.revoke.actions.more');
    confirmDanger('merge.grants.revoke');
    expect(await screen.findByTestId('merge.grants.all.action_failed')).toHaveAttribute('data-code', 'forbidden');
    refused = false;
    confirmDanger('merge.grants.revoke');
    await waitFor(() => expect(rows('merge.grants.row')[0]).toHaveAttribute('data-revoked', 'true'));
    expect(rows('merge.grants.row')[1]).toHaveAttribute('data-revoked', 'false');
    expect(screen.queryByTestId('merge.grants.all.action_failed')).toBeNull();
    // the list is not read again
    expect(t.client.of(route(t))).toHaveLength(1);
  });

  it('says that the hub merges nothing, a failed read and an empty list', async () => {
    const t = await taskWorld();
    t.client.on(route(t), () => {
      throw new HubError('unavailable', 503);
    });
    open(t, page(t), false);
    expect(await screen.findByTestId('merge.grants.all.off')).toHaveTextContent('merges no pull requests');
    expect(t.client.of(route(t))).toHaveLength(0);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    expect(await screen.findByTestId('merge.grants.all.failed')).toHaveAttribute('role', 'alert');
    t.client.on(route(t), () => ({ grants: [] }));
    fireEvent.click(screen.getByTestId('merge.grants.all.retry'));
    await waitFor(() => expect(screen.getByTestId('merge.grants.all.empty')).toHaveAttribute('data-status', 'ready'));
  });

  it('says when a grant ends with its word, since no head of a column names the time', async () => {
    const t = await taskWorld();
    t.client.on(route(t), () => ({
      grants: [grant(t, 0, { until: '2027-01-31T23:00:00.000Z' }), grant(t, 1)],
      total: 2,
    }));
    open(t, page(t));
    // one of the two has an end
    const line = await screen.findByTestId('merge.grants.until.line');
    expect(line).toHaveTextContent('until');
    // the word is there at every width, not for a screen reader alone
    expect(line.querySelector('.md\\:sr-only')).toBeNull();
  });

  it('reads no further page once the hub merges nothing any more, and keeps the rows read', async () => {
    const t = await taskWorld();
    t.client.on(route(t), () => ({ grants: many(t, 2), next_before: 'p2', total: 4 }));
    open(t, page(t));
    await waitFor(() => expect(rows('merge.grants.row')).toHaveLength(2));
    act(() => setConfig(t.store, { features: { merge_requests: false } } as unknown as PlatformConfig));
    toEnd('merge.grants.all.rows');
    readOn('merge.grants.all.rows');
    expect(t.client.of(route(t))).toHaveLength(1);
    expect(rows('merge.grants.row')).toHaveLength(2);
    expect(screen.queryByTestId('merge.grants.all.rows.retry')).toBeNull();
  });
});

describe('the list page of the merge managers', () => {
  const page = (t: TaskWorld, query = '') => `/o/${t.org}/w/${t.wg}/settings/merge-managers${query}`;
  const route = (t: TaskWorld) => `GET /v1/orgs/${t.org}/merge-managers`;
  const manager = (t: TaskWorld, index: number, changes: Record<string, unknown> = {}) => ({
    id: idOf(index),
    person_id: OTHER,
    set_by: t.me.id,
    set_at: TIME,
    ended_by: null,
    ended_at: null,
    ...changes,
  });

  it('lets an admin end a right in its place, and reads on', async () => {
    const t = await taskWorld();
    t.client.on(route(t), (_body, target) =>
      target.includes('before=')
        ? { managers: [manager(t, 2, { ended_by: t.me.id, ended_at: TIME })], next_before: null }
        : { managers: [manager(t, 0), manager(t, 1)], next_before: 'p2', total: 3 },
    );
    t.client.on(`POST /v1/orgs/${t.org}/merge-managers/${idOf(0)}/end`, () =>
      manager(t, 0, { ended_by: t.me.id, ended_at: TIME }),
    );
    open(t, page(t));
    await waitFor(() => expect(rows('merge.managers.row')).toHaveLength(2));
    confirmDanger('merge.managers.end');
    await waitFor(() => expect(rows('merge.managers.row')[0]).toHaveAttribute('data-ended', 'true'));
    toEnd('merge.managers.all.rows');
    readOn('merge.managers.all.rows');
    await waitFor(() => expect(screen.getByTestId('merge.managers.all.count')).toHaveAttribute('data-count', '3'));
    expect(rows('merge.managers.row').map((row) => row.dataset.ended)).toEqual(['true', 'false', 'true']);
    expect(queries(t, route(t))).toEqual([{ limit: '50' }, { limit: '50', before: 'p2' }]);
  });

  it('shows a member the former ones the address asks for, without a control', async () => {
    const t = await taskWorld({ member: true });
    t.client.on(route(t), () => ({ managers: [manager(t, 0, { ended_by: OTHER, ended_at: TIME }), manager(t, 1)] }));
    open(t, page(t, '?state=ended'));
    expect(await screen.findByTestId('merge.managers.ended.line')).toHaveTextContent('Ended');
    expect(queries(t, route(t))).toEqual([{ state: 'ended', limit: '50' }]);
    expect(screen.queryByTestId('merge.managers.end.actions.more')).toBeNull();
    // a person without a known name is named in words, never by the bare ID
    expect(document.body.textContent).not.toContain(OTHER);
  });

  it('orders the managers by name, one without a known name last', async () => {
    const t = await taskWorld();
    named(t, t.me.id, 'Olga');
    t.client.on(route(t), () => ({ managers: [manager(t, 0), manager(t, 1, { person_id: t.me.id })], total: 2 }));
    open(t, page(t));
    await waitFor(() => expect(rows('merge.managers.row')).toHaveLength(2));
    const names = () => rows('merge.managers.person.name').map((name) => name.textContent);
    expect(names()[1]).toContain('Olga');
    fireEvent.change(screen.getByTestId('merge.managers.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(names()[0]).toContain('Olga'));
    expect(names()[1]).toContain('Name not known yet');
  });

  it('says a refused end and keeps the right, and reads nothing while the hub merges nothing', async () => {
    const t = await taskWorld();
    t.client.on(route(t), () => ({ managers: [manager(t, 0)], total: 1 }));
    t.client.on(`POST /v1/orgs/${t.org}/merge-managers/${idOf(0)}/end`, () => {
      throw new HubError('forbidden', 403);
    });
    open(t, page(t), false);
    expect(await screen.findByTestId('merge.managers.all.off')).toHaveTextContent('merges no pull requests');
    expect(t.client.of(route(t))).toHaveLength(0);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    await screen.findByTestId('merge.managers.row');
    confirmDanger('merge.managers.end');
    expect(await screen.findByTestId('merge.managers.all.action_failed')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.getByTestId('merge.managers.row')).toHaveAttribute('data-ended', 'false');
  });
});

describe('the list page of the decision history', () => {
  const page = (t: TaskWorld) => `/github/DFXswiss/agent/pull/42/merge-history/${t.org}/${t.wg}`;
  const requests = (t: TaskWorld) => `GET /v1/workgroups/${t.wg}/merge-requests`;
  const audit = (t: TaskWorld) => `GET /v1/orgs/${t.org}/audit`;
  const request = (t: TaskWorld, id = REQUEST_ID) => ({
    id,
    repo: 'dfxswiss/agent',
    number: 42,
    base: 'develop',
    head_sha: 'a'.repeat(40),
    actor_kind: 'user',
    actor_id: t.me.id,
    origin: 'api',
    state: 'refused',
    reason: null,
    cancel_requested: false,
    created_at: TIME,
    updated_at: TIME,
    merge_sha: null,
  });
  const auditRow = (state: string, second: number) => ({
    seq: second,
    at: `2026-12-18T17:00:${String(second).padStart(2, '0')}.000Z`,
    actor_id: null,
    actor_kind: 'hub',
    action: 'pr.merge_request',
    result: 'ok',
    target_kind: 'merge_request',
    target_id: REQUEST_ID,
    detail: { event: state === 'running' ? 'claimed' : state, origin: 'api', state, reason: null, attempts: 0 },
  });

  it('reads the transitions of the newest merge, newest first, and stays with it', async () => {
    const t = await taskWorld();
    let newest = REQUEST_ID;
    t.client.on(requests(t), () => ({ requests: [request(t, newest)], total: 1 }));
    t.client.on(audit(t), (_body, target) =>
      target.includes('before=')
        ? { rows: [auditRow('queued', 1)], next_before: null }
        : { rows: [auditRow('refused', 3), auditRow('running', 2)], next_before: 'p2' },
    );
    open(t, page(t));
    await waitFor(() => expect(rows('merge.history.row')).toHaveLength(2));
    expect(screen.getByTestId('merge.history.all.title')).toHaveTextContent('agent#42');
    expect(screen.getByTestId('merge.history.all.back')).toHaveAttribute('href', '/github/DFXswiss/agent/pull/42');
    expect(screen.getByTestId('merge.history.all.request')).toHaveAttribute('data-state', 'refused');
    // a new merge began meanwhile: the next page still belongs to the one shown
    newest = NEWER_ID;
    toEnd('merge.history.all.rows');
    readOn('merge.history.all.rows');
    await waitFor(() => expect(rows('merge.history.row')).toHaveLength(3));
    expect(rows('merge.history.row').map((row) => row.dataset.state)).toEqual(['refused', 'running', 'queued']);
    expect(t.client.of(requests(t))).toHaveLength(1);
    expect(queries(t, audit(t)).map((query) => [query.target, query.limit, query.before])).toEqual([
      [REQUEST_ID, '50', undefined],
      [REQUEST_ID, '50', 'p2'],
    ]);
  });

  it('shows the oldest first once every page is read, and searches the words of a row', async () => {
    const t = await taskWorld();
    t.client.on(requests(t), () => ({ requests: [request(t)], total: 1 }));
    t.client.on(audit(t), (_body, target) =>
      target.includes('before=')
        ? { rows: [auditRow('queued', 1)], next_before: null }
        : { rows: [auditRow('refused', 3), auditRow('running', 2)], next_before: 'p2' },
    );
    open(t, page(t));
    await waitFor(() => expect(rows('merge.history.row')).toHaveLength(2));
    const states = () => rows('merge.history.row').map((row) => row.dataset.state);
    fireEvent.change(screen.getByTestId('merge.history.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(states()).toEqual(['queued', 'running', 'refused']));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'refused' } });
    await waitFor(() => expect(states()).toEqual(['refused']));
  });

  it('finds a transition by the person behind it and by the words of its reason', async () => {
    const t = await taskWorld();
    named(t, t.me.id, 'Olga');
    const byPerson = (event: string, state: string, second: number, person: string) => {
      const row = auditRow(state, second);
      return { ...row, actor_kind: 'user', actor_id: person, detail: { ...row.detail, event } };
    };
    // people ask for a merge and cancel it; the hub itself ends a running one, here refused by GitHub before the cancel
    // could take effect
    const refusal = auditRow('refused', 4);
    const refused = { ...refusal, result: 'denied', detail: { ...refusal.detail, reason: 'github_refused' } };
    const asked = { ...request(t), reason: 'github_refused', cancel_requested: true };
    t.client.on(requests(t), () => ({ requests: [asked], total: 1 }));
    t.client.on(audit(t), () => ({
      rows: [
        refused,
        byPerson('cancel', 'running', 3, OTHER),
        auditRow('running', 2),
        byPerson('queued', 'queued', 1, t.me.id),
      ],
      next_before: null,
    }));
    open(t, page(t));
    await waitFor(() => expect(rows('merge.history.row')).toHaveLength(4));
    const found = (words: string) => {
      fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: words } });
      return screen.queryAllByTestId('merge.history.row').map((row) => row.dataset.state);
    };
    expect(found('Olga')).toEqual(['queued']);
    expect(found('GitHub refused the merge')).toEqual(['refused']);
    expect(found('the hub')).toContain('running');
    // the person without a known name is not found by the ID, which no row shows
    expect(found(OTHER)).toEqual([]);
  });

  it('says a history the reader may not see, a pull request without a merge, and a malformed address', async () => {
    const t = await taskWorld();
    t.client.on(requests(t), () => ({ requests: [request(t)] }));
    t.client.on(audit(t), () => {
      throw new HubError('forbidden', 403);
    });
    open(t, page(t));
    expect(await screen.findByTestId('merge.history.all.refused')).toHaveTextContent('You may not read');
    cleanup();
    t.client.on(requests(t), () => ({ requests: [], total: 0 }));
    open(t, page(t));
    await waitFor(() => expect(screen.getByTestId('merge.history.all.empty')).toHaveAttribute('data-status', 'ready'));
    expect(t.client.of(audit(t))).toHaveLength(1);
    cleanup();
    open(t, `/github/DFXswiss/agent/pull/42/merge-history/${t.org}/no-id`);
    expect(await screen.findByTestId('merge.history.all.invalid')).toHaveTextContent('names no merge');
    expect(t.client.of(requests(t))).toHaveLength(2);
  });
});
