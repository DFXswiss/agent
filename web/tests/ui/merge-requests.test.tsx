// "Merge through the hub" and the merge grants in jsdom (ADR-1660, contracts/changes/HUB-MERGE-REQUESTS.md): an
// employee (with GitHub's Triage role only, which the view never asks about) confirms the exact head and base, a
// release is confirmed once more, the hub's refusals are said in words (no grant, a stale head that is read again, a
// duplicate that shows the open request, a failed cancel), an outage keeps the idempotency key so asking again is the
// same request, the progress is read again while the request lives and the page is visible, automatic decisions are
// named as such, the decision history comes from the audit, the requester cancels, a person without write access gets
// no control, the grants and the freeze are managed only by whom the hub allows, the switch hides everything, one
// section per workgroup on the pull request's page, and every call is one of the hub's routes - never GitHub.
// Accessibility: sections named with their workgroup, labelled checkboxes and fields, the state as a polite status,
// refusals as alerts, and times with their words.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Prefs } from '../../src/core/account/prefs';
import type { PlatformConfig } from '../../src/core/config/check';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { I18nProvider } from '../../src/ui/i18n';
import { MergeGrantsSection } from '../../src/ui/merges/MergeGrantsSection';
import { MergeManagersSection } from '../../src/ui/merges/MergeManagersSection';
import { MergeRequestSection } from '../../src/ui/merges/MergeRequestSection';
import { MergeSections } from '../../src/ui/screens/github-pull/PullDeepLinkScreen';
import { routes as settingsRoutes } from '../../src/ui/screens/wg-settings/routes';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { emptyBrowser, mount } from './chat-world';

let profileSeq = 1;

/** A verified `member.profile` of `user` in the org scope: the directory then knows the name. */
function profile(t: TaskWorld, user: string, name: string): EventEntry {
  const header = {
    id: `p${profileSeq}`,
    kind: 'member.profile',
    ref: user,
    author: user,
    ts: '2026-12-18T09:00:00.000Z',
  };
  return {
    org: t.org,
    scopeId: t.org,
    scopeSeq: profileSeq++,
    receivedAt: null,
    event: { header },
    status: 'verified',
    code: null,
    header,
    body: { display_name: name },
  } as EventEntry;
}

const HEAD = 'a'.repeat(40);
const NEW_HEAD = 'b'.repeat(40);
const TIME = '2026-12-18T17:00:00.000Z';
const REQUEST_ID = '0193002d-0000-7000-8000-0000000000a1';
const OTHER_ID = '0193002d-0000-7000-8000-0000000000a2';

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
  actor_kind: 'user',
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

const auditRow = (target: string, detail: Record<string, unknown> = {}, changes: Record<string, unknown> = {}) => ({
  seq: 1,
  at: TIME,
  actor_id: null,
  actor_kind: 'hub',
  action: 'pr.merge_request',
  result: 'ok',
  target_kind: 'merge_request',
  target_id: target,
  detail: { event: 'queued', origin: 'api', state: 'queued', reason: null, attempts: 0, ...detail },
  ...changes,
});

const pullPath = (t: TaskWorld, number = 42) => `GET /v1/orgs/${t.org}/pulls/DFXswiss/agent/${number}`;
const requestsPath = (t: TaskWorld) => `/v1/workgroups/${t.wg}/merge-requests`;
const auditPath = (t: TaskWorld) => `GET /v1/orgs/${t.org}/audit`;

function inProviders(t: TaskWorld, children: React.ReactNode) {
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
      <I18nProvider value={createI18n('en')}>{children}</I18nProvider>
    </AppEnvProvider>,
  );
}

const renderSection = (t: TaskWorld, number = 42, wg = t.wg) =>
  inProviders(t, <MergeRequestSection org={t.org} wg={wg} repo="DFXswiss/agent" number={number} />);

function serveEmpty(t: TaskWorld) {
  t.client.on(pullPath(t), () => row());
  t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [], cut: false }));
  t.client.on(auditPath(t), () => ({ rows: [] }));
}

/** Selects a destructive action in its menu and confirms it (the first one on the page). */
const MANAGERS = (t: TaskWorld) => `/v1/orgs/${t.org}/merge-managers`;

function serveManagers(t: TaskWorld, managers: readonly unknown[] = [], canManage = false) {
  t.client.on(`GET ${MANAGERS(t)}`, () => ({ managers, cut: false, can_manage: canManage }));
}

function confirmDanger(prefix: string) {
  fireEvent.click(screen.getAllByTestId(`${prefix}.actions.more`)[0]!);
  fireEvent.click(screen.getByTestId(prefix));
  fireEvent.click(screen.getByTestId(`${prefix}.confirm.confirm`));
}

const onlyHub = (t: TaskWorld) => t.client.calls.every((call) => call.target.startsWith('/v1/'));

afterEach(() => {
  vi.useRealTimers();
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
});

describe('merge through the hub', () => {
  it('shows the exact target and asks only after the confirmation', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    let stored: Record<string, unknown> | null = null;
    t.client.on(`POST ${requestsPath(t)}`, () => {
      stored = request(t);
      // ADR-1660 answers the request itself
      return stored;
    });
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: stored === null ? [] : [stored], cut: false }));
    t.client.on(auditPath(t), () => ({
      rows: stored === null ? [] : [auditRow(REQUEST_ID, {}, { actor_kind: 'user', actor_id: t.me.id })],
    }));
    renderSection(t);
    const section = await screen.findByRole('region', { name: /Merge through the hub/ });
    await within(section).findByTestId('merge.target');
    expect(screen.getByTestId('merge.target.pull')).toHaveTextContent('dfxswiss/agent#42');
    expect(screen.getByTestId('merge.target.base')).toHaveTextContent('develop');
    expect(screen.getByTestId('merge.target.head')).toHaveTextContent(HEAD.slice(0, 12));
    expect(screen.getByTestId('merge.target.head.full')).toHaveTextContent(HEAD);
    // the hub's read time has its words
    expect(within(screen.getByTestId('merge.target')).getByText('Read by the hub')).toBeVisible();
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
    expect(screen.getByTestId('merge.request')).toHaveTextContent('Merge request of this pull request');
    const [sent] = t.client.of(`POST ${requestsPath(t)}`);
    expect(sent!.body).toMatchObject({ repo: 'dfxswiss/agent', number: 42, base: 'develop', head_sha: HEAD });
    expect((sent!.body as { idempotency_key: string }).idempotency_key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    // the decision history from the audit of the workgroup
    await waitFor(() => expect(screen.getAllByTestId('merge.history.row')).toHaveLength(1));
    const [audit] = t.client.of(auditPath(t));
    expect(audit!.target).toContain('action=pr.merge_request');
    // the hub filters the audit to the request itself
    expect(audit!.target).toContain(`target=${REQUEST_ID}`);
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

  it('says a missing grant in words, the code on request', async () => {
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

  it('shows the open request of a duplicate', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    let listed: Record<string, unknown>[] = [];
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: listed, cut: false }));
    t.client.on(`POST ${requestsPath(t)}`, () => {
      listed = [request(t, { id: OTHER_ID, actor_kind: 'hub', actor_id: null, origin: 'auto_merge' })];
      throw new HubError('conflict', 409, { reason: 'duplicate' });
    });
    renderSection(t);
    await screen.findByTestId('merge.target');
    fireEvent.click(screen.getByTestId('merge.confirm.exact'));
    fireEvent.click(screen.getByTestId('merge.ask'));
    expect(await screen.findByTestId('merge.refusal.reason')).toHaveAttribute('data-reason', 'duplicate');
    expect(await screen.findByTestId('merge.request.state')).toHaveAttribute('data-origin', 'auto_merge');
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

  it('follows a live request until the hub merged it, names an automatic decision, and stops', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    const states = ['queued', 'running', 'merged'];
    let read = 0;
    t.client.on(pullPath(t), () => row());
    t.client.on(`GET ${requestsPath(t)}`, () => {
      const state = states[Math.min(read, states.length - 1)]!;
      read += 1;
      return {
        requests: [
          request(t, {
            actor_kind: 'hub',
            actor_id: null,
            origin: 'merge_order',
            state,
            merge_sha: state === 'merged' ? 'c'.repeat(40) : null,
          }),
        ],
        cut: false,
      };
    });
    t.client.on(auditPath(t), () => ({ rows: [auditRow(REQUEST_ID, { origin: 'merge_order' })] }));
    renderSection(t);
    const status = await screen.findByTestId('merge.request.state');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status).toHaveTextContent('decided automatically by a merge order');
    // the admin may cancel an automatic request
    expect(screen.getByTestId('merge.cancel.actions.more')).toBeVisible();
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await waitFor(() => expect(screen.getByTestId('merge.request.state')).toHaveAttribute('data-state', 'running'));
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await waitFor(() => expect(screen.getByTestId('merge.request.state')).toHaveAttribute('data-state', 'merged'));
    expect(screen.getByTestId('merge.request.merge_sha')).toHaveTextContent('cccccccccccc');
    // the history is read again for every new state
    await waitFor(() => expect(t.client.of(auditPath(t))).toHaveLength(3));
    const reads = t.client.of(`GET ${requestsPath(t)}`).length;
    await act(() => vi.advanceTimersByTimeAsync(15000));
    // an ended request is read no more
    expect(t.client.of(`GET ${requestsPath(t)}`)).toHaveLength(reads);
    expect(onlyHub(t)).toBe(true);
  });

  it('reads nothing while the page is hidden', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    serveEmpty(t);
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [request(t)], cut: false }));
    renderSection(t);
    await screen.findByTestId('merge.request.state');
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    const reads = t.client.of(`GET ${requestsPath(t)}`).length;
    await act(() => vi.advanceTimersByTimeAsync(20000));
    expect(t.client.of(`GET ${requestsPath(t)}`)).toHaveLength(reads);
  });

  it('lets the requester cancel, says a refused cancel, and shows the reason of a waiting request', async () => {
    const t = await taskWorld();
    let state = request(t, { reason: 'lease_expired' });
    let refuse = true;
    t.client.on(pullPath(t), () => row());
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [state], cut: false }));
    t.client.on(auditPath(t), () => ({ rows: [] }));
    t.client.on(`POST ${requestsPath(t)}/${REQUEST_ID}/cancel`, () => {
      if (refuse) throw new HubError('forbidden', 403);
      state = request(t, { state: 'cancelled', reason: 'cancelled' });
      return state;
    });
    renderSection(t);
    expect(await screen.findByTestId('merge.request.reason')).toHaveTextContent('waits for its next attempt');
    // a live request: no second request is offered
    expect(screen.queryByTestId('merge.form')).toBeNull();
    confirmDanger('merge.cancel');
    expect(await screen.findByTestId('merge.refusal')).toHaveAttribute('data-code', 'forbidden');
    refuse = false;
    confirmDanger('merge.cancel');
    await waitFor(() => expect(screen.getByTestId('merge.request.state')).toHaveAttribute('data-state', 'cancelled'));
    expect(screen.queryByTestId('merge.cancel.actions.more')).toBeNull();
  });

  it('keeps the request when the audit is not readable for the person', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [request(t, { state: 'refused' })], cut: false }));
    t.client.on(auditPath(t), () => {
      throw new HubError('forbidden', 403);
    });
    renderSection(t);
    expect(await screen.findByTestId('merge.history.refused')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.getByTestId('merge.history.refused')).toHaveTextContent('You may not read the decision history');
    expect(screen.getByTestId('merge.request.state')).toHaveAttribute('data-state', 'refused');
  });

  it('says a failed read of the history, reads it again, and says when older transitions are left out', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    let up = false;
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [request(t, { state: 'refused' })], cut: false }));
    t.client.on(auditPath(t), (_body, target) => {
      if (!up) throw new HubError('unavailable', 503);
      // the first page holds the row, every later page none, and there are always more pages than a history reads
      const first = !target.includes('before=');
      return {
        rows: first ? [auditRow(REQUEST_ID, { event: 'refused', state: 'refused' })] : [],
        next_before: 'more',
      };
    });
    renderSection(t);
    const failed = await screen.findByTestId('merge.history.failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed).toHaveTextContent('The decision history could not be read.');
    up = true;
    fireEvent.click(screen.getByTestId('merge.history.retry'));
    expect(await screen.findByTestId('merge.history.cut')).toHaveTextContent('Older transitions');
    expect(screen.getAllByTestId('merge.history.row')).toHaveLength(1);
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

describe('merge through the hub: states and lists', () => {
  it('keeps reading after a failed read, and reads the target again once the hub merged', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    let reads = 0;
    let merged = false;
    t.client.on(pullPath(t), () => row(merged ? { state: 'merged' } : {}));
    t.client.on(auditPath(t), () => ({ rows: [] }));
    t.client.on(`GET ${requestsPath(t)}`, () => {
      reads += 1;
      if (reads === 2) throw new HubError('unavailable', 503);
      if (reads >= 3) merged = true;
      return { requests: [request(t, merged ? { state: 'merged', merge_sha: 'c'.repeat(40) } : {})], cut: false };
    });
    renderSection(t);
    expect(await screen.findByTestId('merge.request.state')).toHaveAttribute('data-state', 'queued');
    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(await screen.findByTestId('merge.request.read_failed')).toHaveAttribute('data-code', 'unavailable');
    // the next tick reads again after the failure
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await waitFor(() => expect(screen.getByTestId('merge.request.state')).toHaveAttribute('data-state', 'merged'));
    expect(screen.queryByTestId('merge.request.read_failed')).toBeNull();
    // the target is read again: no confirmation is offered for a merged pull request
    expect(await screen.findByTestId('merge.target.not_open')).toBeVisible();
    expect(screen.queryByTestId('merge.form')).toBeNull();
  });

  it('says a draft, a requested cancel, attempts and reasons of the history', async () => {
    const t = await taskWorld();
    t.client.on(pullPath(t), () => row({ draft: true }));
    t.client.on(`GET ${requestsPath(t)}`, () => ({
      requests: [request(t, { state: 'running', cancel_requested: true })],
      cut: false,
    }));
    t.client.on(auditPath(t), () => ({
      rows: [auditRow(REQUEST_ID, { event: 'requeued', state: 'queued', reason: 'attempts_exhausted', attempts: 2 })],
    }));
    renderSection(t);
    expect(await screen.findByTestId('merge.target.draft')).toBeVisible();
    expect(screen.getByTestId('merge.request.cancel_requested')).toHaveTextContent('Cancel requested');
    // a cancel was asked already: no second one
    expect(screen.queryByTestId('merge.cancel.actions.more')).toBeNull();
    expect(await screen.findByTestId('merge.history.attempt')).toHaveTextContent('attempt 2');
    expect(screen.getByTestId('merge.history.reason')).toHaveAttribute('data-reason', 'attempts_exhausted');
  });

  it('names a person by name or in words, never by the bare ID, and shows the newest ten transitions', async () => {
    const t = await taskWorld();
    const stranger = '0193002d-0000-7000-8000-0000000000c1';
    serveEmpty(t);
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [request(t, { state: 'refused' })], cut: false }));
    const rows = Array.from({ length: 12 }, (_, index) =>
      auditRow(
        REQUEST_ID,
        {},
        { at: `2026-12-18T17:00:${String(index).padStart(2, '0')}.000Z`, actor_kind: 'user', actor_id: stranger },
      ),
    );
    t.client.on(auditPath(t), () => ({ rows }));
    renderSection(t);
    await waitFor(() =>
      expect(within(screen.getByTestId('merge.history')).getAllByTestId('merge.history.row')).toHaveLength(10),
    );
    expect(screen.getByTestId('merge.history.all')).toHaveTextContent('Show all 12 transitions');
    const names = screen.getAllByTestId('merge.history.person');
    expect(names[0]).toHaveTextContent('Name not known yet');
    expect(screen.getByTestId('merge.section').textContent).not.toContain(stranger);
  });
});

describe('review findings of the merged head 1349635', () => {
  it('asks for a new confirmation when the target read after a followed request ended brings another head', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    let reads = 0;
    let lists = 0;
    let release: (value: unknown) => void = () => undefined;
    t.client.on(pullPath(t), () => {
      reads += 1;
      // the first read answers at once, the read after the request ended only when the test lets it
      if (reads === 1) return row();
      return new Promise((resolve) => {
        release = resolve;
      });
    });
    t.client.on(`GET ${requestsPath(t)}`, () => {
      lists += 1;
      const state = lists === 1 ? 'queued' : 'refused';
      return { requests: [request(t, { id: OTHER_ID, actor_kind: 'hub', actor_id: null, state })], cut: false };
    });
    t.client.on(auditPath(t), () => ({ rows: [] }));
    renderSection(t);
    expect(await screen.findByTestId('merge.request.state')).toHaveAttribute('data-state', 'queued');
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await waitFor(() => expect(screen.getByTestId('merge.request.state')).toHaveAttribute('data-state', 'refused'));
    fireEvent.click(screen.getByTestId('merge.confirm.exact'));
    expect(screen.getByTestId('merge.ask')).toBeEnabled();
    await waitFor(() => expect(reads).toBe(2));
    act(() => release(row({ head_sha: NEW_HEAD })));
    await waitFor(() => expect(screen.getByTestId('merge.target.head')).toHaveAttribute('data-sha', NEW_HEAD));
    // the confirmation was given for the head shown before: it never counts for the new one
    expect(screen.getByTestId('merge.confirm.exact')).not.toBeChecked();
    expect(screen.getByTestId('merge.ask')).toBeDisabled();
  });

  it('reads the target once for a request that had ended before the page opened', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    t.client.on(`GET ${requestsPath(t)}`, () => ({
      requests: [request(t, { state: 'merged', merge_sha: 'c'.repeat(40) })],
      cut: false,
    }));
    renderSection(t);
    expect(await screen.findByTestId('merge.request.state')).toHaveAttribute('data-state', 'merged');
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(t.client.of(pullPath(t))).toHaveLength(1);
  });

  it('keeps a target read fine when its read after the ended request fails', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    let reads = 0;
    let lists = 0;
    t.client.on(pullPath(t), () => {
      reads += 1;
      if (reads > 1) throw new HubError('unavailable', 503);
      return row();
    });
    t.client.on(`GET ${requestsPath(t)}`, () => {
      lists += 1;
      return { requests: [request(t, { state: lists === 1 ? 'running' : 'failed' })], cut: false };
    });
    t.client.on(auditPath(t), () => ({ rows: [] }));
    renderSection(t);
    await screen.findByTestId('merge.target');
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await waitFor(() => expect(reads).toBe(2));
    expect(screen.getByTestId('merge.target')).toBeVisible();
    expect(screen.queryByTestId('merge.target.failed')).toBeNull();
  });

  it('reads the target again after a followed request ended also when none is shown, and says a failure', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    let reads = 0;
    let lists = 0;
    let second: 'ok' | 'fail' = 'ok';
    t.client.on(pullPath(t), () => {
      reads += 1;
      if (reads === 1 || second === 'fail') throw new HubError('unavailable', 503);
      return row({ head_sha: NEW_HEAD });
    });
    t.client.on(`GET ${requestsPath(t)}`, () => {
      lists += 1;
      return { requests: [request(t, { state: lists === 1 ? 'running' : 'refused' })], cut: false };
    });
    t.client.on(auditPath(t), () => ({ rows: [] }));
    const { unmount } = renderSection(t);
    expect(await screen.findByTestId('merge.target.failed')).toBeVisible();
    await act(() => vi.advanceTimersByTimeAsync(5000));
    // no target was shown: the read after the ended request shows it, with no confirmation given
    await waitFor(() => expect(screen.getByTestId('merge.target.head')).toHaveAttribute('data-sha', NEW_HEAD));
    expect(screen.getByTestId('merge.confirm.exact')).not.toBeChecked();
    unmount();
    reads = 0;
    lists = 0;
    second = 'fail';
    renderSection(t);
    expect(await screen.findByTestId('merge.target.failed')).toBeVisible();
    await act(() => vi.advanceTimersByTimeAsync(5000));
    await waitFor(() => expect(reads).toBe(2));
    // that read failed too: the failure stays said
    expect(screen.getByTestId('merge.target.failed')).toBeVisible();
  });

  it('says truthfully what cancelling a running request does', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [request(t, { state: 'running' })], cut: false }));
    renderSection(t);
    const menu = await screen.findByTestId('merge.cancel.actions.more');
    expect(menu).toHaveAccessibleName(/dfxswiss\/agent#42/);
    fireEvent.click(menu);
    fireEvent.click(screen.getByTestId('merge.cancel'));
    expect(screen.getByTestId('merge.cancel.question')).toHaveTextContent('unless the merge is already being written');
  });

  it('reads a request, grant and freeze without their optional fields as null', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    const { merge_sha: _sha, reason: _reason, cancel_requested: _cancel, ...bare } = request(t, { state: 'queued' });
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [bare], cut: false }));
    renderSection(t);
    expect(await screen.findByTestId('merge.request.state')).toHaveAttribute('data-state', 'queued');
    expect(screen.queryByTestId('merge.request.merge_sha')).toBeNull();
    expect(screen.queryByTestId('merge.request.reason')).toBeNull();
    expect(screen.queryByTestId('merge.request.cancel_requested')).toBeNull();
  });

  it('says a failed read of the request in its own words', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await taskWorld();
    let lists = 0;
    t.client.on(pullPath(t), () => row());
    t.client.on(auditPath(t), () => ({ rows: [] }));
    t.client.on(`GET ${requestsPath(t)}`, () => {
      lists += 1;
      if (lists > 1) throw new HubError('unavailable', 503);
      return { requests: [request(t)], cut: false };
    });
    renderSection(t);
    await screen.findByTestId('merge.request.state');
    await act(() => vi.advanceTimersByTimeAsync(5000));
    const failed = await screen.findByTestId('merge.request.read_failed');
    expect(failed).toHaveTextContent('could not be read');
    expect(failed).not.toHaveTextContent('Nothing was merged');
  });

  it('keeps a grant when its revoke is not confirmed, and names what is revoked', async () => {
    const t = await taskWorld();
    const id = '0193002d-0000-7000-8000-0000000000e1';
    const grant = {
      id,
      person_id: t.me.id,
      repo: 'dfxswiss/agent',
      base: 'develop',
      release: false,
      set_by: t.me.id,
      set_at: TIME,
    };
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [grant], cut: false, can_manage: true }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => ({ frozen: false }));
    serveManagers(t);
    inProviders(t, <MergeGrantsSection org={t.org} wg={t.wg} admin={false} candidates={[t.me.id]} members={[]} />);
    // a grant without until and revoked_* is a live grant without an end
    const row = await screen.findByTestId('merge.grants.row');
    expect(row).toHaveAttribute('data-revoked', 'false');
    expect(screen.queryByTestId('merge.grants.until.line')).toBeNull();
    expect(screen.getByTestId('merge.freeze')).toHaveAttribute('data-frozen', 'false');
    // the menu of each grant is named with person, repository and base
    expect(screen.getByTestId('merge.grants.revoke.actions.more')).toHaveAccessibleName(/dfxswiss\/agent, develop/);
    fireEvent.click(screen.getByTestId('merge.grants.revoke.actions.more'));
    fireEvent.click(screen.getByTestId('merge.grants.revoke'));
    expect(screen.getByTestId('merge.grants.revoke.question')).toHaveTextContent('dfxswiss/agent into develop');
    fireEvent.click(screen.getByTestId('merge.grants.revoke.confirm.cancel'));
    expect(screen.queryByTestId('merge.grants.revoke.confirm')).toBeNull();
    expect(t.client.of(`POST /v1/workgroups/${t.wg}/merge-grants/${id}/revoke`)).toHaveLength(0);
  });

  it('names the grants of two persons without a known name apart when revoking', async () => {
    const t = await taskWorld();
    const first = '0193002d-0000-7000-8000-0000000000d1';
    const second = '0193002d-0000-7000-8000-0000000000d2';
    const grantOf = (id: string, person: string) => ({
      id,
      person_id: person,
      repo: 'dfxswiss/agent',
      base: 'develop',
      release: false,
      set_by: t.me.id,
      set_at: TIME,
    });
    const grants = [
      grantOf('0193002d-0000-7000-8000-0000000000e1', first),
      grantOf('0193002d-0000-7000-8000-0000000000e2', second),
    ];
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants, cut: false, can_manage: true }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => ({ frozen: false }));
    serveManagers(t);
    inProviders(
      t,
      <MergeGrantsSection org={t.org} wg={t.wg} admin={false} candidates={[first, second]} members={[]} />,
    );
    const menus = await screen.findAllByTestId('merge.grants.revoke.actions.more');
    expect(menus).toHaveLength(2);
    expect(menus[0]).toHaveAccessibleName(new RegExp(first));
    expect(menus[1]).toHaveAccessibleName(new RegExp(second));
    fireEvent.click(menus[1]!);
    fireEvent.click(screen.getByTestId('merge.grants.revoke'));
    expect(screen.getByTestId('merge.grants.revoke.question')).toHaveTextContent(second);
    expect(screen.getByTestId('merge.grants.revoke.question')).not.toHaveTextContent(first);
    // a submit of the form while it is not valid sends nothing
    fireEvent.submit(screen.getByTestId('merge.grants.form'));
    expect(t.client.of(`POST /v1/workgroups/${t.wg}/merge-grants`)).toHaveLength(0);
  });

  it('lets only the requester or an admin cancel, never on a request of the hub', async () => {
    const t = await taskWorld();
    const stranger = '0193002d-0000-7000-8000-0000000000f9';
    // a reader who is no admin and cannot write the workgroup
    act(() => t.store.update('me', (me) => ({ ...me, userId: stranger })));
    let shown = request(t, { actor_id: stranger });
    t.client.on(pullPath(t), () => row());
    t.client.on(`GET ${requestsPath(t)}`, () => ({ requests: [shown], cut: false }));
    t.client.on(auditPath(t), () => ({ rows: [] }));
    const first = renderSection(t);
    await screen.findByTestId('merge.request.state');
    expect(screen.getByTestId('merge.cancel.actions.more')).toBeVisible();
    first.unmount();
    for (const other of [request(t, { actor_kind: 'hub', actor_id: null }), request(t)]) {
      shown = other;
      const view = renderSection(t);
      await screen.findByTestId('merge.request.state');
      expect(screen.queryByTestId('merge.cancel.actions.more')).toBeNull();
      view.unmount();
    }
  });

  it('sends nothing on a submit without the confirmation', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    renderSection(t);
    fireEvent.submit(await screen.findByTestId('merge.form'));
    expect(t.client.of(`POST ${requestsPath(t)}`)).toHaveLength(0);
  });

  it('drops the read after an ended request when the page closed meanwhile', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    for (const outcome of ['answer', 'failure'] as const) {
      const t = await taskWorld();
      let reads = 0;
      let lists = 0;
      let settle: () => void = () => undefined;
      t.client.on(pullPath(t), () => {
        reads += 1;
        if (reads === 1) return row();
        return new Promise((resolve, reject) => {
          settle = () =>
            outcome === 'answer' ? resolve(row({ head_sha: NEW_HEAD })) : reject(new HubError('unavailable', 503));
        });
      });
      t.client.on(`GET ${requestsPath(t)}`, () => {
        lists += 1;
        const state = lists === 1 ? 'queued' : 'refused';
        return { requests: [request(t, { id: OTHER_ID, actor_kind: 'hub', actor_id: null, state })], cut: false };
      });
      t.client.on(auditPath(t), () => ({ rows: [] }));
      const view = renderSection(t);
      expect(await screen.findByTestId('merge.request.state')).toHaveAttribute('data-state', 'queued');
      await act(() => vi.advanceTimersByTimeAsync(5000));
      await waitFor(() => expect(reads).toBe(2));
      view.unmount();
      await act(async () => settle());
      // nothing is set on a closed page: no error, and the read is not repeated
      expect(reads).toBe(2);
    }
  });

  it('tells two persons without a known name apart in the grant form', async () => {
    const t = await taskWorld();
    const first = '0193002d-0000-7000-8000-0000000000d1';
    const second = '0193002d-0000-7000-8000-0000000000d2';
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [], cut: false, can_manage: true }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => ({ frozen: false, set_by: null, set_at: null }));
    serveManagers(t);
    inProviders(
      t,
      <MergeGrantsSection org={t.org} wg={t.wg} admin={false} candidates={[first, second]} members={[]} />,
    );
    await screen.findAllByTestId('merge.grants.person.choice');
    const names = within(screen.getByTestId('merge.grants.person'))
      .getAllByRole('radio')
      .map((radio) => radio.closest('label')!.textContent);
    expect(names).toHaveLength(2);
    expect(new Set(names).size).toBe(2);
    expect(names[0]).toContain('Name not known yet');
    expect(names[0]).toContain(first);
    expect(names[1]).toContain(second);
  });
});

describe('the sections of a pull request page', () => {
  it('shows one section per workgroup, named with it, only while the switch is on', async () => {
    const t = await taskWorld();
    serveEmpty(t);
    const hit = { org: t.org, link: { wg: t.wg } };
    const hits = [hit, { ...hit }] as never;
    const { unmount } = inProviders(t, <MergeSections pull={{ repo: 'DFXswiss/agent', number: 42 }} hits={hits} />);
    await waitFor(() => expect(screen.queryByTestId('merge.section')).toBeNull());
    expect(t.client.of(`GET ${requestsPath(t)}`)).toHaveLength(0);
    unmount();
    setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig);
    inProviders(t, <MergeSections pull={{ repo: 'DFXswiss/agent', number: 42 }} hits={hits} />);
    await waitFor(() => expect(screen.getAllByTestId('merge.section')).toHaveLength(1));
    expect(screen.getByTestId('merge.workgroup')).toHaveTextContent('Workgroup');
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

  // whether the reader manages grants and the freeze is the hub's answer (`can_manage`), never a prop of the page
  const renderGrants = (t: TaskWorld, candidates: readonly string[] = [t.me.id]) => {
    serveManagers(t);
    return inProviders(
      t,
      <MergeGrantsSection org={t.org} wg={t.wg} admin={false} candidates={candidates} members={[t.me.id]} />,
    );
  };

  const others = (count: number): string[] =>
    Array.from({ length: count }, (_, index) => `0193002d-0000-7000-8000-0000000002${String(index).padStart(2, '0')}`);

  const thawed = { frozen: false, set_by: null, set_at: null, can_manage: true };

  it('lists the grants, grants a release with its end only as a release, and revokes', async () => {
    const t = await taskWorld();
    let grants = [grant(t)];
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants, cut: true, can_manage: true }));
    t.client.on(`POST /v1/workgroups/${t.wg}/merge-grants`, () => {
      const added = grant(t, {
        id: '0193002d-0000-7000-8000-0000000000b2',
        base: 'main',
        release: true,
        until: '2027-01-31T23:00:00.000Z',
      });
      grants = [...grants, added];
      return added;
    });
    t.client.on(`POST /v1/workgroups/${t.wg}/merge-grants/${GRANT}/revoke`, () => {
      grants = grants.map((item) => (item.id === GRANT ? { ...item, revoked_by: t.me.id, revoked_at: TIME } : item));
      return grants[0];
    });
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => thawed);
    renderGrants(t);
    expect(await screen.findAllByTestId('merge.grants.row')).toHaveLength(1);
    expect(screen.getByText('Older revoked grants are not shown.')).toBeVisible();
    fireEvent.change(screen.getByLabelText('Repository (owner/name)'), { target: { value: 'DFXswiss/agent' } });
    fireEvent.change(screen.getByLabelText('Base'), { target: { value: 'main' } });
    fireEvent.change(screen.getByLabelText('Until (optional)'), { target: { value: '2027-02-01T00:00' } });
    expect(screen.getByTestId('merge.grants.release')).toBeVisible();
    fireEvent.click(screen.getByTestId('merge.grants.save'));
    await waitFor(() => expect(screen.getAllByTestId('merge.grants.row')).toHaveLength(2));
    const body = t.client.of(`POST /v1/workgroups/${t.wg}/merge-grants`)[0]!.body as Record<string, unknown>;
    expect(body).toMatchObject({ person_id: t.me.id, repo: 'dfxswiss/agent', base: 'main', release: true });
    expect(body.until).toBe(new Date('2027-02-01T00:00').toISOString());
    // the end and the revocation are said in words
    expect(screen.getByTestId('merge.grants.until.line')).toHaveTextContent('until');
    expect(screen.getAllByTestId('merge.grants.state')[1]).toHaveAttribute('data-state', 'release');
    // Revoke is in the row's menu, named with the person, the repository and the base, and asks first
    expect(screen.getAllByTestId('merge.grants.revoke.actions.more')[0]!).toHaveAccessibleName(
      /dfxswiss\/agent, develop/,
    );
    expect(screen.getAllByTestId('merge.grants.revoke.actions.more')[0]!).toHaveAttribute('data-look', 'row');
    confirmDanger('merge.grants.revoke');
    await waitFor(() => expect(screen.getAllByTestId('merge.grants.row')[0]).toHaveAttribute('data-revoked', 'true'));
    expect(screen.getByTestId('merge.grants.revoked.line')).toHaveTextContent('Revoked');
  });

  it('shows no control to whom the hub does not allow it, and the hub refusal to whom it does', async () => {
    const t = await taskWorld();
    let manage = false;
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [], cut: false, can_manage: manage }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => ({
      frozen: true,
      set_by: t.me.id,
      set_at: TIME,
      can_manage: manage,
    }));
    const { unmount } = renderGrants(t);
    expect(await screen.findByTestId('merge.grants.none')).toBeVisible();
    expect(screen.getByTestId('merge.grants.read_only')).toHaveTextContent('Only a merge manager');
    expect(screen.queryByTestId('merge.grants.form')).toBeNull();
    // the freeze is said to every reader
    expect(await screen.findByTestId('merge.freeze')).toHaveAttribute('data-frozen', 'true');
    expect(screen.queryByTestId('merge.freeze.toggle')).toBeNull();
    expect(screen.getByTestId('merge.freeze.read_only')).toHaveTextContent('Only a merge manager');
    unmount();
    // the hub ended the right meanwhile: its refusal is said in words, the code on request
    manage = true;
    t.client.on(`PUT /v1/orgs/${t.org}/merge-freeze`, () => {
      throw new HubError('forbidden', 403, { reason: 'not_merge_manager' });
    });
    renderGrants(t);
    fireEvent.click(await screen.findByTestId('merge.freeze.toggle'));
    const failed = await screen.findByTestId('merge.freeze.failed');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed).toHaveTextContent('Only a merge manager of the organization sets merge grants and the freeze');
  });

  it('takes the right from the hub, not from a role: an admin who is no merge manager gets no control', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [], cut: false }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => ({ frozen: false }));
    serveManagers(t);
    inProviders(t, <MergeGrantsSection org={t.org} wg={t.wg} admin candidates={[t.me.id]} members={[t.me.id]} />);
    // a hub that names no `can_manage` gives no control
    expect(await screen.findByTestId('merge.grants.read_only')).toBeVisible();
    expect(await screen.findByTestId('merge.freeze')).toBeVisible();
    expect(screen.queryByTestId('merge.freeze.toggle')).toBeNull();
    expect(screen.queryByTestId('merge.grants.form')).toBeNull();
  });

  it('says a refused grant and revoke, shows the first ten grants and names unknown persons in words', async () => {
    const t = await taskWorld();
    const stranger = '0193002d-0000-7000-8000-0000000000c2';
    const many = Array.from({ length: 12 }, (_, index) =>
      grant(t, { id: `0193002d-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`, person_id: stranger }),
    );
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: many, cut: false, can_manage: true }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => thawed);
    t.client.on(`POST /v1/workgroups/${t.wg}/merge-grants`, () => {
      throw new HubError('forbidden', 403);
    });
    t.client.on(`POST /v1/workgroups/${t.wg}/merge-grants/${String(many[0]!.id)}/revoke`, () => {
      throw new HubError('forbidden', 403);
    });
    renderGrants(t);
    await waitFor(() =>
      expect(within(screen.getByTestId('merge.grants.list')).getAllByTestId('merge.grants.row')).toHaveLength(10),
    );
    expect(screen.getByTestId('merge.grants.all')).toHaveTextContent('Show all 12 grants');
    expect(screen.getAllByTestId('merge.grants.person.name')[0]).toHaveTextContent('Name not known yet');
    expect(screen.getByTestId('merge.grants').textContent).not.toContain(stranger);
    confirmDanger('merge.grants.revoke');
    expect(await screen.findByTestId('merge.grants.action_failed')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.change(screen.getByLabelText('Repository (owner/name)'), { target: { value: 'DFXswiss/agent' } });
    fireEvent.click(screen.getByTestId('merge.grants.save'));
    await waitFor(() => expect(t.client.of(`POST /v1/workgroups/${t.wg}/merge-grants`)).toHaveLength(1));
    expect(screen.getByTestId('merge.grants.action_failed')).toHaveAttribute('data-code', 'forbidden');
  });

  it('chooses the person of a grant in the searchable picker', async () => {
    const t = await taskWorld();
    const [other] = others(1) as [string];
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [], cut: false, can_manage: true }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => thawed);
    t.client.on(`POST /v1/workgroups/${t.wg}/merge-grants`, (body) => grant(t, { ...(body as object) }));
    renderGrants(t, [t.me.id, other]);
    const choices = await screen.findAllByTestId('merge.grants.person.choice');
    expect(choices).toHaveLength(2);
    expect(choices[0]).toBeChecked();
    // a few persons: no search field
    expect(screen.queryByTestId('merge.grants.person.search')).toBeNull();
    fireEvent.click(choices[1]!);
    expect(screen.getAllByTestId('merge.grants.person.choice')[1]).toBeChecked();
    fireEvent.change(screen.getByLabelText('Repository (owner/name)'), { target: { value: 'DFXswiss/agent' } });
    fireEvent.click(screen.getByTestId('merge.grants.save'));
    await waitFor(() => expect(t.client.of(`POST /v1/workgroups/${t.wg}/merge-grants`)).toHaveLength(1));
    expect(t.client.of(`POST /v1/workgroups/${t.wg}/merge-grants`)[0]!.body).toMatchObject({ person_id: other });
  });

  it('searches many persons, keeps a choice the search hides, and sends nothing without a person', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [], cut: false, can_manage: true }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => thawed);
    const { unmount } = renderGrants(t, others(25));
    expect(await screen.findAllByTestId('merge.grants.person.choice')).toHaveLength(20);
    expect(screen.getByTestId('merge.grants.person.more')).toHaveTextContent('Showing 20 of 25');
    fireEvent.click(screen.getAllByTestId('merge.grants.person.choice')[3]!);
    const search = screen.getByTestId('merge.grants.person.search');
    expect(search).toHaveAccessibleName('Search persons');
    fireEvent.change(search, { target: { value: 'no such person' } });
    expect(screen.queryAllByTestId('merge.grants.person.choice')).toHaveLength(0);
    expect(screen.getByTestId('merge.grants.person.none')).toBeVisible();
    // the search finds a person without a known name by the ID beside the words
    fireEvent.change(search, { target: { value: '0193002d-0000-7000-8000-0000000002' } });
    expect(screen.getAllByTestId('merge.grants.person.choice')[3]).toBeChecked();
    // Enter in the search field never submits the grant form, also with a valid repository
    fireEvent.change(screen.getByLabelText('Repository (owner/name)'), { target: { value: 'DFXswiss/agent' } });
    expect(screen.getByTestId('merge.grants.save')).toBeEnabled();
    expect(fireEvent.keyDown(search, { key: 'Enter' })).toBe(false);
    // another key, and Enter outside the search field, keep their default
    expect(fireEvent.keyDown(search, { key: 'a' })).toBe(true);
    expect(fireEvent.keyDown(screen.getAllByTestId('merge.grants.person.choice')[3]!, { key: 'Enter' })).toBe(true);
    expect(t.client.of(`POST /v1/workgroups/${t.wg}/merge-grants`)).toHaveLength(0);
    unmount();
    renderGrants(t, []);
    expect(await screen.findByTestId('merge.grants.person.none')).toBeVisible();
    fireEvent.change(screen.getByLabelText('Repository (owner/name)'), { target: { value: 'DFXswiss/agent' } });
    expect(screen.getByTestId('merge.grants.save')).toBeDisabled();
    fireEvent.click(screen.getByTestId('merge.grants.save'));
    expect(t.client.of(`POST /v1/workgroups/${t.wg}/merge-grants`)).toHaveLength(0);
  });

  it('freezes and thaws, and sends no text with the freeze', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [], cut: false, can_manage: true }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => thawed);
    // the answer of the change names no `can_manage`: the right read before stays
    t.client.on(`PUT /v1/orgs/${t.org}/merge-freeze`, (body) => ({
      frozen: (body as { frozen: boolean }).frozen,
      set_by: t.me.id,
      set_at: TIME,
    }));
    renderGrants(t);
    fireEvent.click(await screen.findByTestId('merge.freeze.toggle'));
    await waitFor(() => expect(screen.getByTestId('merge.freeze')).toHaveAttribute('data-frozen', 'true'));
    expect(t.client.of(`PUT /v1/orgs/${t.org}/merge-freeze`)[0]!.body).toEqual({ frozen: true });
    expect(screen.queryByLabelText('Reason (shown to the members)')).toBeNull();
    fireEvent.click(screen.getByTestId('merge.freeze.toggle'));
    await waitFor(() => expect(screen.getByTestId('merge.freeze')).toHaveAttribute('data-frozen', 'false'));
    // an answer that says the right ended meanwhile takes the switch away
    t.client.on(`PUT /v1/orgs/${t.org}/merge-freeze`, () => ({
      frozen: true,
      set_by: t.me.id,
      set_at: TIME,
      can_manage: false,
    }));
    fireEvent.click(screen.getByTestId('merge.freeze.toggle'));
    await waitFor(() => expect(screen.getByTestId('merge.freeze')).toHaveAttribute('data-frozen', 'true'));
    expect(screen.queryByTestId('merge.freeze.toggle')).toBeNull();
    expect(screen.getByTestId('merge.freeze.read_only')).toBeVisible();
  });

  it('says a failed read of the grants and of the freeze, and reads the freeze again', async () => {
    const t = await taskWorld();
    let up = false;
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => {
      if (!up) throw new HubError('unavailable', 503);
      return thawed;
    });
    renderGrants(t);
    expect(await screen.findByTestId('merge.grants.failed')).toHaveAttribute('role', 'alert');
    expect(await screen.findByTestId('merge.freeze.read_failed')).toHaveAttribute('role', 'alert');
    up = true;
    fireEvent.click(screen.getByTestId('merge.freeze.retry'));
    expect(await screen.findByTestId('merge.freeze')).toHaveAttribute('data-frozen', 'false');
  });

  it('is in the workgroup settings only while the hub has the switch on', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [], cut: false }));
    t.client.on(`GET /v1/orgs/${t.org}/merge-freeze`, () => thawed);
    serveManagers(t);
    mount(t, settingsRoutes as never, `/o/${t.org}/w/${t.wg}/settings`);
    await screen.findByTestId('wg-settings.screen');
    expect(screen.queryByTestId('merge.grants')).toBeNull();
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/merge-grants`)).toHaveLength(0);
    act(() => setConfig(t.store, { features: { merge_requests: true } } as unknown as PlatformConfig));
    expect(await screen.findByTestId('merge.grants')).toBeVisible();
  });
});

describe('merge managers', () => {
  const MANAGER = '0193002d-0000-7000-8000-0000000000f1';
  const OTHER = '0193002d-0000-7000-8000-0000000000f2';
  const manager = (t: TaskWorld, changes: Record<string, unknown> = {}): Record<string, unknown> => ({
    id: MANAGER,
    person_id: t.me.id,
    set_by: t.me.id,
    set_at: TIME,
    ended_by: null,
    ended_at: null,
    ...changes,
  });
  const renderManagers = (t: TaskWorld, admin: boolean, candidates: readonly string[] = [t.me.id, OTHER]) =>
    inProviders(t, <MergeManagersSection org={t.org} admin={admin} candidates={candidates} />);

  it('shows every reader who manages merges and whether the reader does, without a control', async () => {
    const t = await taskWorld();
    serveManagers(
      t,
      [manager(t), manager(t, { id: OTHER, person_id: OTHER, ended_by: t.me.id, ended_at: TIME })],
      true,
    );
    renderManagers(t, false);
    const rows = await screen.findAllByTestId('merge.managers.row');
    expect(rows.map((row) => row.getAttribute('data-ended'))).toEqual(['false', 'true']);
    expect(screen.getByTestId('merge.managers.ended.line')).toHaveTextContent('Ended');
    expect(screen.getByTestId('merge.managers.you')).toBeVisible();
    expect(screen.getByTestId('merge.managers.read_only')).toHaveTextContent('Only an admin');
    expect(screen.queryByTestId('merge.managers.form')).toBeNull();
    expect(screen.queryByTestId('merge.managers.end.actions.more')).toBeNull();
    // the person is named in words, never by the bare ID
    expect(screen.getByTestId('merge.managers').textContent).not.toContain(OTHER);
  });

  it('names a known person by name in the list, the end menu and the form', async () => {
    const t = await taskWorld();
    act(() => putEvents(t.store, t.org, [profile(t, t.me.id, 'Olga'), profile(t, OTHER, 'Bob')]));
    serveManagers(t, [manager(t)]);
    renderManagers(t, true, [OTHER]);
    expect(await screen.findByTestId('merge.managers.person.name')).toHaveTextContent('Olga');
    expect(screen.getByTestId('merge.managers.end.actions.more')).toHaveAccessibleName('Actions for Olga');
    expect(screen.getByTestId('merge.managers.person.choice').closest('label')).toHaveTextContent('Bob');
  });

  it('lets an admin appoint a person who is none yet, and end a right only after the confirmation', async () => {
    const t = await taskWorld();
    let managers = [manager(t)];
    t.client.on(`GET /v1/orgs/${t.org}/merge-managers`, () => ({ managers, cut: false, can_manage: false }));
    t.client.on(`POST /v1/orgs/${t.org}/merge-managers`, (body) => {
      const added = manager(t, { id: OTHER, person_id: (body as { person_id: string }).person_id });
      managers = [...managers, added];
      return { manager: added };
    });
    t.client.on(`POST /v1/orgs/${t.org}/merge-managers/${MANAGER}/end`, () => {
      managers = managers.map((item) => (item.id === MANAGER ? { ...item, ended_by: t.me.id, ended_at: TIME } : item));
      return managers[0];
    });
    renderManagers(t, true);
    expect(await screen.findAllByTestId('merge.managers.row')).toHaveLength(1);
    // the form offers only persons who are no merge manager yet
    const choices = screen.getAllByTestId('merge.managers.person.choice');
    expect(choices).toHaveLength(1);
    expect(choices[0]).toBeChecked();
    expect(choices[0]!.closest('label')).toHaveTextContent(OTHER);
    fireEvent.click(choices[0]!);
    fireEvent.click(screen.getByTestId('merge.managers.save'));
    await waitFor(() => expect(screen.getAllByTestId('merge.managers.row')).toHaveLength(2));
    expect(t.client.of(`POST /v1/orgs/${t.org}/merge-managers`)[0]!.body).toEqual({ person_id: OTHER });
    // ending is a destructive action in the row's menu named with the person, confirmed in the shared dialog
    const menus = screen.getAllByTestId('merge.managers.end.actions.more');
    expect(menus[0]).toHaveAccessibleName(/^Actions for /);
    expect(menus[0]).toHaveAttribute('data-look', 'row');
    fireEvent.click(menus[0]!);
    fireEvent.click(screen.getByTestId('merge.managers.end'));
    expect(screen.getByTestId('merge.managers.end.question')).toHaveTextContent('Grants already set stay.');
    fireEvent.click(screen.getByTestId('merge.managers.end.confirm.cancel'));
    expect(t.client.of(`POST /v1/orgs/${t.org}/merge-managers/${MANAGER}/end`)).toHaveLength(0);
    fireEvent.click(screen.getAllByTestId('merge.managers.end.actions.more')[0]!);
    fireEvent.click(screen.getByTestId('merge.managers.end'));
    fireEvent.click(screen.getByTestId('merge.managers.end.confirm.confirm'));
    await waitFor(() => expect(screen.getAllByTestId('merge.managers.row')[0]).toHaveAttribute('data-ended', 'true'));
    expect(t.client.of(`POST /v1/orgs/${t.org}/merge-managers/${MANAGER}/end`)[0]!.body).toEqual({});
  });

  it('says a refused appointment, a failed read, an empty list and when older ones are left out', async () => {
    const t = await taskWorld();
    let up = true;
    t.client.on(`GET /v1/orgs/${t.org}/merge-managers`, () => {
      if (!up) throw new HubError('unavailable', 503);
      return { managers: [], cut: true };
    });
    t.client.on(`POST /v1/orgs/${t.org}/merge-managers`, () => {
      throw new HubError('forbidden', 403);
    });
    const { unmount } = renderManagers(t, true);
    expect(await screen.findByTestId('merge.managers.none')).toBeVisible();
    expect(screen.getByText('Older ended merge managers are not shown.')).toBeVisible();
    // a hub without `can_manage` says nothing of the reader
    expect(screen.queryByTestId('merge.managers.you')).toBeNull();
    fireEvent.click(screen.getByTestId('merge.managers.save'));
    expect(await screen.findByTestId('merge.managers.action_failed')).toHaveAttribute('data-code', 'forbidden');
    unmount();
    up = false;
    renderManagers(t, true);
    expect(await screen.findByTestId('merge.managers.failed')).toHaveAttribute('role', 'alert');
    // without the list, nobody is offered: a live manager could be among the members
    expect(screen.queryByTestId('merge.managers.form')).toBeNull();
  });

  it('offers no person to appoint while the list of managers loads', async () => {
    const t = await taskWorld();
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(
      `GET /v1/orgs/${t.org}/merge-managers`,
      () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );
    renderManagers(t, true);
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/merge-managers`)).toHaveLength(1));
    expect(screen.queryByTestId('merge.managers.form')).toBeNull();
    // the live manager the list names is never offered once it is read
    act(() => answer({ managers: [manager(t)], cut: false, can_manage: false }));
    const choices = await screen.findAllByTestId('merge.managers.person.choice');
    expect(choices).toHaveLength(1);
    expect(choices[0]!.closest('label')).toHaveTextContent(OTHER);
  });

  it('names two managers without a known name apart when ending', async () => {
    const t = await taskWorld();
    const first = '0193002d-0000-7000-8000-0000000000d1';
    const second = '0193002d-0000-7000-8000-0000000000d2';
    serveManagers(t, [
      manager(t, { id: '0193002d-0000-7000-8000-0000000000c1', person_id: first }),
      manager(t, { id: '0193002d-0000-7000-8000-0000000000c2', person_id: second }),
    ]);
    renderManagers(t, true, []);
    const menus = await screen.findAllByTestId('merge.managers.end.actions.more');
    expect(menus).toHaveLength(2);
    expect(menus[0]).toHaveAccessibleName(new RegExp(first));
    expect(menus[1]).toHaveAccessibleName(new RegExp(second));
    fireEvent.click(menus[1]!);
    fireEvent.click(screen.getByTestId('merge.managers.end'));
    expect(screen.getByTestId('merge.managers.end.question')).toHaveTextContent(second);
    expect(screen.getByTestId('merge.managers.end.question')).not.toHaveTextContent(first);
  });

  it('shows the first ten managers and the rest on request, and refuses an answer out of form', async () => {
    const t = await taskWorld();
    const many = Array.from({ length: 11 }, (_, index) =>
      manager(t, { id: `0193002d-0000-7000-8000-0000000002${String(index).padStart(2, '0')}` }),
    );
    serveManagers(t, many);
    const { unmount } = renderManagers(t, false);
    await waitFor(() =>
      expect(within(screen.getByTestId('merge.managers.list')).getAllByTestId('merge.managers.row')).toHaveLength(10),
    );
    expect(screen.getByTestId('merge.managers.all')).toHaveTextContent('Show all 11 merge managers');
    unmount();
    for (const bad of [
      { managers: [manager(t, { ended_by: t.me.id })], cut: false },
      { managers: [manager(t, { set_at: 'now' })], cut: false },
      { managers: [], cut: false, can_manage: 'yes' },
      { managers: [] },
    ]) {
      t.client.on(`GET /v1/orgs/${t.org}/merge-managers`, () => bad);
      const view = renderManagers(t, false);
      expect(await screen.findByTestId('merge.managers.failed')).toBeVisible();
      view.unmount();
    }
  });
});
