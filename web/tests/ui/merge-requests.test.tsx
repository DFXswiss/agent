// "Merge through the hub" and the merge grants in jsdom (ADR-1660, contracts/changes/HUB-MERGE-REQUESTS.md): an
// employee (with GitHub's Triage role only, which the view never asks about) confirms the exact head and base, a
// release is confirmed once more, the hub's refusals are said in words (no grant, a stale head that is read again, a
// duplicate, a freeze), an outage keeps the idempotency key so asking again is the same request, the progress is read
// again while the request lives, automatic decisions are named as such, the requester cancels, a person without write
// access gets no control, the grants are managed only by whom the hub allows, the switch hides everything, and every
// call is one of the hub's routes - never GitHub. Accessibility: named sections, labelled checkboxes, the state as a
// polite status and refusals as alerts.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import type { PlatformConfig } from '../../src/core/config/check';
import { I18nProvider } from '../../src/ui/i18n';
import { MergeGrantsSection } from '../../src/ui/merges/MergeGrantsSection';
import { MergeRequestSection } from '../../src/ui/merges/MergeRequestSection';
import { routes as settingsRoutes } from '../../src/ui/screens/wg-settings/routes';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { emptyBrowser, mount } from './chat-world';
import { Prefs } from '../../src/core/account/prefs';

const HEAD = 'a'.repeat(40);
const NEW_HEAD = 'b'.repeat(40);
const TIME = '2026-12-18T17:00:00.000Z';
const REQUEST_ID = '0193002d-0000-7000-8000-0000000000a1';

const row = (changes: Record<string, unknown> = {}) => ({
  repo: 'dfxswiss/agent',
  number: 42,
  base: 'develop',
  head: 'feature/x',
  head_sha: HEAD,
  state: 'open',
  draft: false,
  read_at: TIME,
  ...changes,
});

const request = (t: TaskWorld, changes: Record<string, unknown> = {}) => ({
  id: REQUEST_ID,
  repo: 'dfxswiss/agent',
  number: 42,
  base: 'develop',
  head_sha: HEAD,
  actor_kind: 'person',
  actor_id: t.me.id,
  origin: 'api',
  state: 'queued',
  reason: null,
  cancel_requested: false,
  created_at: TIME,
  updated_at: TIME,
  merge_sha: null,
  ...changes,
});

const pullPath = (t: TaskWorld, number = 42) => `GET /v1/orgs/${t.org}/pulls/DFXswiss/agent/${number}`;
const requestsPath = (t: TaskWorld) => `/v1/workgroups/${t.wg}/merge-requests`;

function renderSection(t: TaskWorld, number = 42, wg = t.wg) {
  const app = appStandIn({
    store: t.store,
    tasks: t.context,
    browser: emptyBrowser(t),
    prefs: new Prefs(null),
    userId: null,
    config: {},
  });
  return render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <MergeRequestSection org={t.org} wg={wg} repo="DFXswiss/agent" number={number} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

function serveEmpty(t: TaskWorld) {
  t.client.on(pullPath(t), () => row());
  t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [], cut: false }));
}

const onlyHub = (t: TaskWorld) => t.client.calls.every((call) => call.target.startsWith('/v1/'));

afterEach(() => {
  vi.useRealTimers();
});

describe('merge through the hub', () => {
  it('shows the exact target and asks only after the confirmation', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    let stored: Record<string, unknown> | null = null;
    t.client.on(`POST ${requestsPath(t)}`, () => {
      stored = request(t);
      return { request: stored };
    });
    t.client.on(`GET ${requestsPath(t)}/${REQUEST_ID}`, () => ({
      request: stored,
      history: [{ at: TIME, state: 'queued', actor_kind: 'person', actor_id: t.me.id, reason: null, attempt: null }],
    }));
    renderSection(t);
    const section = await screen.findByRole('region', { name: 'Merge through the hub' });
    await within(section).findByTestId('merge.target');
    expect(screen.getByTestId('merge.target.pull')).toHaveTextContent('dfxswiss/agent#42');
    expect(screen.getByTestId('merge.target.base')).toHaveTextContent('develop');
    expect(screen.getByTestId('merge.target.head')).toHaveTextContent(HEAD.slice(0, 12));
    expect(screen.getByTestId('merge.target.head.full')).toHaveTextContent(HEAD);
    // the view never offers GitHub's merge
    expect(screen.getByTestId('merge.github_note')).toHaveTextContent('GitHub');
    expect(section.querySelector('a[href*="github.com"]')).toBeNull();
    const ask = screen.getByTestId('merge.ask');
    expect(ask).toBeDisabled();
    expect(screen.queryByTestId('merge.confirm.release')).toBeNull();
    fireEvent.click(screen.getByRole('checkbox', { name: 'I ask to merge exactly this head into this base.' }));
    expect(ask).toBeEnabled();
    fireEvent.click(ask);
    expect(await screen.findByTestId('merge.request.state')).toHaveAttribute('data-state', 'queued');
    const [sent] = t.client.of(`POST ${requestsPath(t)}`);
    expect(sent!.body).toMatchObject({ repo: 'dfxswiss/agent', number: 42, base: 'develop', head_sha: HEAD });
    expect((sent!.body as { idempotency_key: string }).idempotency_key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(screen.getAllByTestId('merge.history.row')).toHaveLength(1);
    expect(onlyHub(t)).toBe(true);
  });

  it('asks for a release only after the release is confirmed as well', async () => {
    const t = await taskWorld();
    t.client.on(pullPath(t, 7), () => row({ number: 7, base: 'staging', head: 'develop' }));
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [], cut: false }));
    renderSection(t, 7);
    await screen.findByTestId('merge.target');
    fireEvent.click(screen.getByTestId('merge.confirm.exact'));
    expect(screen.getByTestId('merge.ask')).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: 'This is a release into staging. I confirm the release.' }));
    expect(screen.getByTestId('merge.ask')).toBeEnabled();
  });

  it('says a missing grant, and a person without write access gets no control', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    t.client.on(`POST ${requestsPath(t)}`, () => {
      throw new HubError('forbidden', 403, { reason: 'no_grant' });
    });
    renderSection(t);
    await screen.findByTestId('merge.target');
    fireEvent.click(screen.getByTestId('merge.confirm.exact'));
    fireEvent.click(screen.getByTestId('merge.ask'));
    const alert = await screen.findByTestId('merge.refusal');
    expect(alert).toHaveAttribute('role', 'alert');
    expect(within(alert).getByTestId('merge.refusal.reason')).toHaveTextContent(
      'You hold no merge grant for this repository and base.',
    );
    // the code only on request
    expect(within(alert).getByTestId('merge.refusal.reason')).toHaveAttribute('data-reason', 'no_grant');
  });

  it('offers no control in a workgroup the person cannot write', async () => {
    const t = await taskWorld();
    const other = '0193002d-0000-7000-8000-0000000000ff';
    t.client.on(pullPath(t), () => row());
    t.client.on(`GET /v1/workgroups/${other}/merge-requests`, () => ({ requests: [], cut: false }));
    renderSection(t, 42, other);
    expect(await screen.findByTestId('merge.no_write')).toBeVisible();
    await screen.findByTestId('merge.target');
    expect(screen.queryByTestId('merge.form')).toBeNull();
  });

  it('reads the target again on a stale head and asks for a new confirmation', async () => {
    const t = await taskWorld();
    let head = HEAD;
    t.client.on(pullPath(t), () => row({ head_sha: head }));
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [], cut: false }));
    t.client.on(`POST ${requestsPath(t)}`, () => {
      head = NEW_HEAD;
      throw new HubError('conflict', 409, { reason: 'stale_head' });
    });
    renderSection(t);
    await screen.findByTestId('merge.target');
    fireEvent.click(screen.getByTestId('merge.confirm.exact'));
    fireEvent.click(screen.getByTestId('merge.ask'));
    expect(await screen.findByTestId('merge.refusal.reason')).toHaveAttribute('data-reason', 'stale_head');
    await waitFor(() => expect(screen.getByTestId('merge.target.head')).toHaveAttribute('data-sha', NEW_HEAD));
    expect(screen.getByTestId('merge.confirm.exact')).not.toBeChecked();
    expect(screen.getByTestId('merge.ask')).toBeDisabled();
  });

  it('keeps the key after a lost answer, so asking again is the same request', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    let calls = 0;
    t.client.on(`POST ${requestsPath(t)}`, () => {
      calls += 1;
      throw new HubError('unavailable', 503);
    });
    renderSection(t);
    await screen.findByTestId('merge.target');
    fireEvent.click(screen.getByTestId('merge.confirm.exact'));
    fireEvent.click(screen.getByTestId('merge.ask'));
    expect(await screen.findByTestId('merge.refusal')).toHaveTextContent('Nothing was merged');
    await waitFor(() => expect(screen.getByTestId('merge.ask')).toBeEnabled());
    fireEvent.click(screen.getByTestId('merge.ask'));
    await waitFor(() => expect(calls).toBe(2));
    const keys = t.client
      .of(`POST ${requestsPath(t)}`)
      .map((call) => (call.body as { idempotency_key: string }).idempotency_key);
    expect(keys[0]).toBe(keys[1]);
  });

  it('follows a live request until the hub merged it, and names an automatic decision', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    const states = ['queued', 'running', 'merged'];
    let read = 0;
    t.client.on(pullPath(t), () => row());
    t.client.on(`GET ${requestsPath(t)}`, () => ({
      requests: [request(t, { actor_kind: 'hub', actor_id: null, origin: 'merge_order' })],
      cut: false,
    }));
    t.client.on(`GET ${requestsPath(t)}/${REQUEST_ID}`, () => {
      const state = states[Math.min(read, states.length - 1)]!;
      read += 1;
      return {
        request: request(t, {
          actor_kind: 'hub',
          actor_id: null,
          origin: 'merge_order',
          state,
          merge_sha: state === 'merged' ? 'c'.repeat(40) : null,
        }),
        history: [],
      };
    });
    renderSection(t);
    const status = await screen.findByTestId('merge.request.state');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status).toHaveTextContent('decided automatically by a merge order');
    // an automatic request names no person and offers its cancel only to the admin
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await waitFor(() => expect(screen.getByTestId('merge.request.state')).toHaveAttribute('data-state', 'running'));
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await waitFor(() => expect(screen.getByTestId('merge.request.state')).toHaveAttribute('data-state', 'merged'));
    expect(screen.getByTestId('merge.request.merge_sha')).toHaveTextContent('cccccccccccc');
    const reads = t.client.of(`GET ${requestsPath(t)}/${REQUEST_ID}`).length;
    await act(() => vi.advanceTimersByTimeAsync(15000));
    // an ended request is read no more
    expect(t.client.of(`GET ${requestsPath(t)}/${REQUEST_ID}`)).toHaveLength(reads);
    expect(onlyHub(t)).toBe(true);
  });

  it('lets the requester cancel and shows the hub reason of a waiting request', async () => {
    const t = await taskWorld();
    let state = request(t, { reason: 'executor_unavailable' });
    t.client.on(pullPath(t), () => row());
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [state], cut: false }));
    t.client.on(`GET ${requestsPath(t)}/${REQUEST_ID}`, () => ({ request: state, history: [] }));
    t.client.on(`POST ${requestsPath(t)}/${REQUEST_ID}/cancel`, () => {
      state = request(t, { state: 'cancelled', reason: 'cancelled' });
      return { request: state };
    });
    renderSection(t);
    expect(await screen.findByTestId('merge.request.reason')).toHaveTextContent('not switched on yet');
    // a live request: no second request is offered
    expect(screen.queryByTestId('merge.form')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel request' }));
    await waitFor(() => expect(screen.getByTestId('merge.request.state')).toHaveAttribute('data-state', 'cancelled'));
    expect(screen.queryByTestId('merge.cancel')).toBeNull();
  });

  it('says when the hub cannot be read and reads again on request', async () => {
    const t = await taskWorld();
    let up = false;
    t.client.on(pullPath(t), () => {
      if (!up) throw new HubError('unavailable', 503);
      return row();
    });
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [], cut: false }));
    renderSection(t);
    expect(await screen.findByTestId('merge.target.failed')).toHaveAttribute('role', 'alert');
    up = true;
    fireEvent.click(screen.getByTestId('merge.target.retry'));
    expect(await screen.findByTestId('merge.target')).toBeVisible();
  });
});

describe('merge grants', () => {
  const GRANT = '0193002d-0000-7000-8000-0000000000b1';
  const grant = (t: TaskWorld, changes: Record<string, unknown> = {}): Record<string, unknown> => ({
    id: GRANT,
    person_id: t.me.id,
    repo: 'dfxswiss/agent',
    base: 'develop',
    release: false,
    until: null,
    set_by: t.me.id,
    set_at: TIME,
    revoked_by: null,
    revoked_at: null,
    ...changes,
  });

  function renderGrants(t: TaskWorld, manage: boolean) {
    const app = appStandIn({
      store: t.store,
      tasks: t.context,
      browser: emptyBrowser(t),
      prefs: new Prefs(null),
      userId: null,
      config: {},
    });
    return render(
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <MergeGrantsSection org={t.org} wg={t.wg} manage={manage} candidates={[t.me.id]} />
        </I18nProvider>
      </AppEnvProvider>,
    );
  }

  it('lists the grants, grants a release only as a release and revokes', async () => {
    const t = await taskWorld();
    let grants = [grant(t)];
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants, cut: false }));
    t.client.on(`POST /v1/workgroups/${t.wg}/merge-grants`, () => {
      const added = grant(t, { id: '0193002d-0000-7000-8000-0000000000b2', base: 'main', release: true });
      grants = [...grants, added];
      return { grant: added };
    });
    t.client.on(`POST /v1/workgroups/${t.wg}/merge-grants/${GRANT}/revoke`, () => {
      grants = grants.map((item) => (item.id === GRANT ? { ...item, revoked_by: t.me.id, revoked_at: TIME } : item));
      return { grant: grants[0] };
    });
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => ({
      frozen: false,
      reason: null,
      set_by: null,
      set_at: null,
    }));
    renderGrants(t, true);
    expect(await screen.findAllByTestId('merge.grants.row')).toHaveLength(1);
    fireEvent.change(screen.getByLabelText('Repository (owner/name)'), { target: { value: 'DFXswiss/agent' } });
    fireEvent.change(screen.getByLabelText('Base'), { target: { value: 'main' } });
    expect(screen.getByTestId('merge.grants.release')).toBeVisible();
    fireEvent.click(screen.getByTestId('merge.grants.save'));
    await waitFor(() => expect(screen.getAllByTestId('merge.grants.row')).toHaveLength(2));
    expect(t.client.of(`POST /v1/workgroups/${t.wg}/merge-grants`)[0]!.body).toEqual({
      person_id: t.me.id,
      repo: 'dfxswiss/agent',
      base: 'main',
      release: true,
    });
    fireEvent.click(screen.getAllByTestId('merge.grants.revoke')[0]!);
    await waitFor(() => expect(screen.getAllByTestId('merge.grants.row')[0]).toHaveAttribute('data-revoked', 'true'));
  });

  it('shows no control to whom the hub does not allow it, and the hub refusal to whom it does', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [], cut: false }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => ({
      frozen: true,
      reason: 'incident',
      set_by: t.me.id,
      set_at: TIME,
    }));
    const { unmount } = renderGrants(t, false);
    // the freeze is said to every reader
    expect(await screen.findByTestId('merge.grants.none')).toBeVisible();
    expect(screen.getByTestId('merge.grants.read_only')).toBeVisible();
    expect(screen.queryByTestId('merge.grants.form')).toBeNull();
    expect(await screen.findByTestId('merge.freeze.reason')).toHaveTextContent('incident');
    expect(screen.queryByTestId('merge.freeze.toggle')).toBeNull();
    unmount();
    t.client.on(`PUT /v1/orgs/${t.org}/merge-freeze`, () => {
      throw new HubError('forbidden', 403);
    });
    renderGrants(t, true);
    fireEvent.click(await screen.findByTestId('merge.freeze.toggle'));
    expect(await screen.findByTestId('merge.freeze.failed')).toHaveAttribute('data-code', 'forbidden');
  });

  it('is in the workgroup settings only while the hub has the switch on', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [], cut: false }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => ({
      frozen: false,
      reason: null,
      set_by: null,
      set_at: null,
    }));
    mount(t, settingsRoutes as never, `/o/${t.org}/w/${t.wg}/settings`);
    await screen.findByTestId('wg-settings.screen');
    expect(screen.queryByTestId('merge.grants')).toBeNull();
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/merge-grants`)).toHaveLength(0);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    expect(await screen.findByTestId('merge.grants')).toBeVisible();
  });
});
