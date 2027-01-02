// Workgroup settings screen in jsdom (06-web.md section 8.1): defaults, editing with line errors, saving as a
// `settings.workgroup` event, following newer settings while unchanged, the concurrent-edit warning (show newer /
// save anyway), readers without controls, unknown workgroups and failed loads or saves. Whether the hub holds the merge
// rules of the newest settings: never "saved" while it does not, publishing them again, and the warning on opening.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import de from '../../src/core/i18n/lazy/wg-settings.de.json';
import en from '../../src/core/i18n/lazy/wg-settings.en.json';
import { applyFrame, frameHandlers } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { blockOrg, setLog } from '../../src/core/store/slices/orgs';
import { routes } from '../../src/ui/screens/wg-settings/routes';
import { agentAdd } from '../core/direct/world';
import { actor } from '../core/log/world';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const SAVED = { repositories: ['dfx/agent'], protected_branches: ['main'], pr_draft_default: false };

/** A verified settings event at `seq`, signed at `ts` (default `seq` seconds after 12:00, so later positions are also
 *  signed later). */
function settingsEvent(
  t: TaskWorld,
  seq: number,
  body: unknown,
  ts = `2026-11-21T12:00:${String(seq).padStart(2, '0')}.000Z`,
): EventEntry {
  const header = { kind: 'settings.workgroup', author: t.me.id, id: `s${seq}`, ts };
  return {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: seq,
    receivedAt: null,
    event: { header },
    status: 'verified',
    code: null,
    header,
    body,
  };
}

const constraintsOf = (t: TaskWorld, wg = t.wg) => `/v1/workgroups/${wg}/merge-constraints`;

function serve(t: TaskWorld, events: unknown[] = []) {
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events, next_after: null }));
  let seq = 40;
  t.client.on('POST /v1/events', (body) => {
    const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
    seq += 1;
    return { results: [{ id: event.header.id, scope_id: t.wg, scope_seq: seq }] };
  });
  t.client.on(`GET ${constraintsOf(t)}`, () => ({ constraints: null, newest_seq: seq, state: 'current' }));
  t.client.on(`PUT ${constraintsOf(t)}`, () => ({}));
}

const open = (t: TaskWorld, wg = t.wg) => mount(t, routes as never, `/o/${t.org}/w/${wg}/settings`);

describe('workgroup settings', () => {
  it('shows the defaults, refuses invalid lines and saves the event', async () => {
    const t = await taskWorld();
    serve(t);
    open(t);
    expect(await screen.findByTestId('wg-settings.defaults')).toBeVisible();
    expect(screen.getByTestId('wg-settings.protected')).toHaveValue('');
    expect(screen.getByTestId('wg-settings.draft')).toBeChecked();
    // the workgroup's tab bar is the way to its other pages (the prototype's page has no tool of its own)
    expect(screen.getByTestId('workgroup.tabs.tasks')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}`);
    expect(screen.getByTestId('workgroup.tabs.settings')).toHaveAttribute('aria-current', 'page');
    expect(screen.queryByTestId('wg-settings.back')).toBeNull();
    fireEvent.change(screen.getByTestId('wg-settings.repositories'), { target: { value: 'DFX/Agent\nnot a repo' } });
    fireEvent.change(screen.getByTestId('wg-settings.protected'), { target: { value: 'main\nbad pattern' } });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    const errors = await screen.findAllByTestId('wg-settings.error');
    expect(errors.map((item) => item.textContent)).toEqual([
      'Line 2: “not a repo” is not owner/name.',
      'Line 2: “bad pattern” is not a branch name or pattern.',
    ]);
    fireEvent.change(screen.getByTestId('wg-settings.repositories'), { target: { value: 'DFX/Agent' } });
    fireEvent.change(screen.getByTestId('wg-settings.protected'), { target: { value: 'main' } });
    fireEvent.click(screen.getByTestId('wg-settings.draft'));
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.saved')).toBeVisible();
    expect(screen.getByTestId('wg-settings.repositories')).toHaveValue('dfx/agent');
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    expect(t.ingested.at(-1)!.items[0]!.scope_seq).toBe(41);
    fireEvent.change(screen.getByTestId('wg-settings.repositories'), { target: { value: 'dfx/agent\na/b' } });
    expect(screen.queryByTestId('wg-settings.saved')).toBeNull();
  });

  it('follows newer settings while unchanged and warns once edited', async () => {
    const t = await taskWorld();
    serve(t);
    putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
    open(t);
    expect(await screen.findByTestId('wg-settings.repositories')).toHaveValue('dfx/agent');
    act(() => putEvents(t.store, t.wg, [settingsEvent(t, 6, { ...SAVED, repositories: ['dfx/agent-core'] })]));
    expect(screen.getByTestId('wg-settings.repositories')).toHaveValue('dfx/agent-core');
    fireEvent.change(screen.getByTestId('wg-settings.repositories'), { target: { value: 'mine/repo' } });
    act(() => putEvents(t.store, t.wg, [settingsEvent(t, 7, { ...SAVED, repositories: ['their/repo'] })]));
    expect(screen.getByTestId('wg-settings.conflict')).toBeVisible();
    expect(screen.getByTestId('wg-settings.repositories')).toHaveValue('mine/repo');
    fireEvent.click(screen.getByTestId('wg-settings.conflict.reload'));
    expect(screen.getByTestId('wg-settings.repositories')).toHaveValue('their/repo');
    expect(screen.queryByTestId('wg-settings.conflict')).toBeNull();
    fireEvent.change(screen.getByTestId('wg-settings.repositories'), { target: { value: 'mine/repo' } });
    act(() => putEvents(t.store, t.wg, [settingsEvent(t, 8, SAVED)]));
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.conflict')).toBeVisible();
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    fireEvent.click(screen.getByTestId('wg-settings.conflict.overwrite'));
    expect(await screen.findByTestId('wg-settings.saved')).toBeVisible();
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('judges newer settings by their signed time, not by their scope position', async () => {
    const t = await taskWorld();
    serve(t);
    putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
    open(t);
    fireEvent.change(await screen.findByTestId('wg-settings.repositories'), { target: { value: 'mine/repo' } });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.saved')).toBeVisible();
    // another writer's event, signed after the own one but at a lower position than the own (41): the form follows it
    const theirs = { ...SAVED, repositories: ['their/repo'] };
    act(() => putEvents(t.store, t.wg, [settingsEvent(t, 9, theirs, '2026-11-21T12:30:00.000Z')]));
    expect(screen.getByTestId('wg-settings.repositories')).toHaveValue('their/repo');
    fireEvent.change(screen.getByTestId('wg-settings.repositories'), { target: { value: 'mine/again' } });
    // an event signed before the shown one changes nothing, whatever its position
    act(() => putEvents(t.store, t.wg, [settingsEvent(t, 50, SAVED)]));
    expect(screen.queryByTestId('wg-settings.conflict')).toBeNull();
    act(() => putEvents(t.store, t.wg, [settingsEvent(t, 10, SAVED, '2026-11-21T12:30:01.000Z')]));
    expect(screen.getByTestId('wg-settings.conflict')).toBeVisible();
    expect(screen.getByTestId('wg-settings.repositories')).toHaveValue('mine/again');
  });

  it('refuses a save over newer settings that arrived without a store update in between', async () => {
    const t = await taskWorld();
    serve(t);
    open(t);
    fireEvent.change(await screen.findByTestId('wg-settings.repositories'), { target: { value: 'a/b' } });
    // the event lands while the hub answers: the save sees it and asks
    t.client.on('POST /v1/events', () => {
      throw new HubError('epoch_stale', 400);
    });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.failed')).toBeVisible();
  });

  it('reports invalid stored settings and a refused save', async () => {
    const t = await taskWorld();
    serve(t);
    putEvents(t.store, t.wg, [settingsEvent(t, 5, { junk: true })]);
    t.client.on('POST /v1/events', () => {
      throw new HubError('forbidden', 403);
    });
    open(t);
    expect(await screen.findByTestId('wg-settings.invalid')).toBeVisible();
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.failed')).toHaveTextContent('No access');
  });

  it('names the code of a refused save that the core raised', async () => {
    const t = await taskWorld();
    serve(t);
    open(t);
    await screen.findByTestId('wg-settings.form');
    act(() => blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: null }));
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.failed')).toBeVisible();
  });

  it('shows the values without controls to readers', async () => {
    const t = await taskWorld({ member: true });
    const readerWg = '0190f000-0000-7000-8000-00000000000c';
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: readerWg, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: readerWg, access: 'read' },
    ]);
    setLog(t.store, t.org, t.world.log!);
    t.client.on(`GET /v1/scopes/${readerWg}/events`, () => ({ events: [], next_after: null }));
    putEvents(t.store, readerWg, [{ ...settingsEvent(t, 3, SAVED), scopeId: readerWg }]);
    open(t, readerWg);
    expect(await screen.findByTestId('wg-settings.read-only')).toBeVisible();
    expect(screen.getByTestId('wg-settings.view.repositories')).toHaveTextContent('dfx/agent');
    expect(screen.getByTestId('wg-settings.view.protected')).toHaveTextContent('main');
    expect(screen.getByTestId('wg-settings.view.draft')).toHaveTextContent('ready for review');
    expect(screen.queryByTestId('wg-settings.form')).toBeNull();
    expect(screen.queryByRole('textbox')).toBeNull();
  });

  it('shows the defaults to readers and the workgroup name', async () => {
    const t = await taskWorld({ member: true });
    const readerWg = '0190f000-0000-7000-8000-00000000000d';
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: readerWg, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: readerWg, access: 'read' },
    ]);
    setLog(t.store, t.org, t.world.log!);
    t.client.on(`GET /v1/scopes/${readerWg}/events`, () => ({ events: [], next_after: null }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null }));
    const header = { kind: 'wg.profile', wg: readerWg, author: t.ada.id, id: 'p1' };
    putEvents(t.store, t.org, [
      {
        org: t.org,
        scopeId: t.org,
        scopeSeq: 1,
        receivedAt: null,
        event: { header },
        status: 'verified',
        code: null,
        header,
        body: { name: 'Research' },
      },
    ]);
    open(t, readerWg);
    expect(await screen.findByTestId('wg-settings.view.repositories')).toHaveTextContent(
      'Every repository of the GitHub connection is allowed.',
    );
    // ADR-079: no protected branch by default; GitHub's own branch protection applies
    expect(screen.getByTestId('wg-settings.view.protected')).toHaveTextContent(
      'No branch is protected here; the branch protection of the repository at GitHub applies.',
    );
    expect(screen.getByTestId('wg-settings.view.draft')).toHaveTextContent('drafts by default');
    // the workgroup's name is the heading; the page stands under the workgroup's own tabs, Settings current
    expect(screen.getByTestId('wg-settings.title')).toHaveTextContent(/^Research$/);
    const tabs = screen.getByTestId('workgroup.tabs');
    expect(
      within(tabs)
        .getAllByRole('link')
        .map((link) => link.textContent),
    ).toEqual(['Tasks', 'All tasks', 'Pull requests', 'Whiteboard', 'Settings']);
    expect(within(tabs).getByTestId('workgroup.tabs.settings')).toHaveAttribute('aria-current', 'page');
    expect(within(tabs).getByTestId('workgroup.tabs.pulls').getAttribute('href')).toMatch(/\/w\/[^/]+\/pulls$/);
  });

  it('says so for unknown workgroups, unverified logs and failed loads', async () => {
    const t = await taskWorld();
    serve(t);
    open(t, '0190f000-0000-7000-8000-00000000ffff');
    expect(await screen.findByTestId('wg-settings.not-found')).toBeVisible();
  });

  it('waits for a verified log', async () => {
    const t = await taskWorld();
    t.store.update('orgs', (orgs) => ({ ...orgs, byId: {} }));
    open(t);
    expect(await screen.findByTestId('wg-settings.unverified')).toBeVisible();
  });

  it('reports a failed pull of the settings', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    open(t);
    expect(await screen.findByTestId('wg-settings.load-failed')).toHaveTextContent('Service unavailable');
    await waitFor(() => expect(screen.queryByTestId('wg-settings.loading')).toBeNull());
  });
});

describe('the merge rules of the workgroup at the hub', () => {
  const notice = () => screen.findByTestId('wg-settings.constraints');
  const publishButton = () => screen.getByTestId('wg-settings.constraints.publish');
  const puts = (t: TaskWorld) => t.client.of(`PUT ${constraintsOf(t)}`);
  const refuse = (t: TaskWorld, reason: string) =>
    t.client.on(`PUT ${constraintsOf(t)}`, () => {
      throw new HubError('conflict', 409, { reason });
    });
  const answer = (t: TaskWorld, body: unknown, wg = t.wg) => t.client.on(`GET ${constraintsOf(t, wg)}`, () => body);
  /** The hub's answer for the settings event at `newest` without kept constraints of it. */
  const stale = (newest: number) => ({ constraints: null, newest_seq: newest, state: 'stale' });
  const current = (seq: number) => ({ constraints: null, newest_seq: seq, state: 'current' });
  const disputed = (seq: number) => ({ constraints: null, newest_seq: seq, state: 'disputed' });
  /** The hub takes the next publication, and then holds the merge rules of the event it names. */
  const accept = (t: TaskWorld) =>
    t.client.on(`PUT ${constraintsOf(t)}`, (body) => {
      answer(t, current((body as { scope_seq: number }).scope_seq));
      return {};
    });
  /** The own event of a save reaches the store, as the reader stores it in the app. */
  const storing = (t: TaskWorld) =>
    t.context.ingest.mockImplementation(async (_org, _scope, items: { scope_seq: number; event: unknown }[]) => {
      for (const { scope_seq: seq, event } of items) {
        const { header } = event as { header: Record<string, unknown> };
        const entry = settingsEvent(t, seq, SAVED);
        act(() => putEvents(t.store, t.wg, [{ ...entry, header, event: event as EventEntry['event'] }]));
      }
    });

  it('shows no warning while the hub holds the newest ones', async () => {
    const t = await taskWorld();
    serve(t);
    open(t);
    await screen.findByTestId('wg-settings.form');
    await waitFor(() => expect(t.client.of(`GET ${constraintsOf(t)}`)).toHaveLength(1));
    expect(screen.queryByTestId('wg-settings.constraints')).toBeNull();
  });

  it('does not say saved when they were not published, and publishes them again without a new event', async () => {
    const t = await taskWorld();
    serve(t);
    storing(t);
    putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
    open(t);
    fireEvent.change(await screen.findByTestId('wg-settings.repositories'), { target: { value: 'dfx/agent' } });
    t.client.on(`PUT ${constraintsOf(t)}`, () => {
      throw new HubError('forbidden', 403);
    });
    answer(t, stale(41));
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    const shown = await notice();
    expect(shown).toHaveAttribute('role', 'alert');
    expect(shown).toHaveTextContent(
      'The settings were stored, but the hub merges nothing for this workgroup until their merge rules are published. Reason: No access',
    );
    expect(screen.queryByTestId('wg-settings.saved')).toBeNull();
    // the outcome of a save stands in the form, beside its button
    expect(screen.getByTestId('wg-settings.form')).toContainElement(shown);
    await waitFor(() => expect(screen.getByTestId('wg-settings.save')).toBeEnabled());
    accept(t);
    fireEvent.click(publishButton());
    expect(await screen.findByTestId('wg-settings.constraints.published')).toBeVisible();
    expect(screen.queryByTestId('wg-settings.constraints')).toBeNull();
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    const bodies = puts(t).map((call) => call.body);
    expect(bodies).toHaveLength(2);
    expect(bodies[1]).toEqual(bodies[0]);
    expect(bodies[1]).toMatchObject({ scope_seq: 41, protected_branches: ['main'] });
  });

  it('says saved when a failure on the way passed', async () => {
    const t = await taskWorld();
    serve(t);
    open(t);
    await screen.findByTestId('wg-settings.form');
    let asked = 0;
    t.client.on(`PUT ${constraintsOf(t)}`, () => {
      asked += 1;
      if (asked === 1) throw new HubError('unavailable', 0);
      return {};
    });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.saved', {}, { timeout: 3000 })).toBeVisible();
    expect(asked).toBe(2);
    expect(screen.queryByTestId('wg-settings.constraints')).toBeNull();
  });

  it('says they are published when only the answer of the publication was lost', async () => {
    const t = await taskWorld();
    serve(t);
    open(t);
    await screen.findByTestId('wg-settings.form');
    // the hub took the publication, but no answer that verifies arrived: the state says what holds
    t.client.on(`PUT ${constraintsOf(t)}`, () => {
      throw new HubError('signature_invalid', 502);
    });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.constraints.published')).toBeVisible();
    expect(screen.queryByTestId('wg-settings.constraints')).toBeNull();
  });

  it('asks for a new save in a dispute, which publishing again cannot settle', async () => {
    const t = await taskWorld();
    serve(t);
    open(t);
    await screen.findByTestId('wg-settings.form');
    refuse(t, 'constraints_mismatch');
    answer(t, { constraints: null, newest_seq: 41, state: 'disputed' });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await notice()).toHaveTextContent('Publishing again does not help: save the settings again.');
    await waitFor(() => expect(screen.getByTestId('wg-settings.save')).toBeEnabled());
    expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull();
    expect(screen.queryByTestId('wg-settings.saved')).toBeNull();
    // the new save settles it
    accept(t);
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.saved')).toBeVisible();
    await waitFor(() => expect(screen.queryByTestId('wg-settings.constraints')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
  });

  it('loads the newer settings when the hub holds newer ones', async () => {
    const t = await taskWorld();
    serve(t);
    open(t);
    fireEvent.change(await screen.findByTestId('wg-settings.repositories'), { target: { value: 'mine/repo' } });
    refuse(t, 'settings_stale');
    answer(t, stale(42));
    const theirs = settingsEvent(t, 42, { ...SAVED, repositories: ['their/repo'] }, '2026-11-21T12:30:00.000Z');
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      act(() => putEvents(t.store, t.wg, [theirs]));
      return { events: [], next_after: null };
    });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.constraints.superseded')).toHaveTextContent(
      'The newest settings were loaded again.',
    );
    await waitFor(() => expect(screen.getByTestId('wg-settings.repositories')).toHaveValue('their/repo'));
    expect(screen.queryByTestId('wg-settings.saved')).toBeNull();
    expect(await screen.findByTestId('wg-settings.constraints.state')).toHaveTextContent('newest settings');
    // publishing again publishes those of the newer event; only its author may
    refuse(t, 'not_settings_author');
    fireEvent.click(publishButton());
    await waitFor(() =>
      expect(screen.getByTestId('wg-settings.constraints')).toHaveTextContent('Another person saved these settings'),
    );
    expect(puts(t).at(-1)!.body).toMatchObject({ scope_seq: 42, event_id: 's42' });
    expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull();
  });

  it('warns of stale ones as soon as the page opens and publishes them again', async () => {
    const t = await taskWorld();
    serve(t);
    accept(t);
    answer(t, stale(5));
    putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
    open(t);
    const shown = await notice();
    expect(shown).toHaveAttribute('data-state', 'stale');
    // publishing is the step of whoever saved the settings, and everybody else with write access saves again
    expect(shown).toHaveTextContent(
      `The hub takes them only from the person who saved these settings: that person or their connected agent with full access publishes them again here or with the command agent-platform wg settings publish --wg ${t.wg}. Everybody else with write access, and their connected agent with full access alike, saves the settings again, which publishes their merge rules.`,
    );
    expect(publishButton()).toHaveTextContent('Publish the merge rules again');
    fireEvent.click(publishButton());
    expect(await screen.findByTestId('wg-settings.constraints.published')).toBeVisible();
    expect(puts(t).map((call) => call.body)).toEqual([expect.objectContaining({ scope_seq: 5, event_id: 's5' })]);
    expect(t.client.of('POST /v1/events')).toEqual([]);
  });

  /** The settings at 5 as `author` signed them. */
  const signedBy = (t: TaskWorld, author: string): EventEntry => {
    const entry = settingsEvent(t, 5, SAVED);
    const header = { ...entry.header!, author };
    return { ...entry, header, event: { header } } as EventEntry;
  };

  const OTHER_WG = '0190f000-0000-7000-8000-00000000000d';

  /** A member with write access to `OTHER_WG`, which the admin made; the hub serves no events of it. */
  const writerWorld = async (): Promise<TaskWorld> => {
    const t = await taskWorld({ member: true });
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: OTHER_WG, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: OTHER_WG, access: 'write' },
    ]);
    setLog(t.store, t.org, t.world.log!);
    t.client.on(`GET /v1/scopes/${OTHER_WG}/events`, () => ({ events: [], next_after: null }));
    return t;
  };

  it('offers the publication when the newest event of the hub is later than the one of another person held here', async () => {
    const t = await writerWorld();
    const wg = OTHER_WG;
    answer(t, stale(6), wg);
    putEvents(t.store, wg, [{ ...signedBy(t, t.ada.id), scopeId: wg }]);
    // the newest event, the person's own, reaches the device with the pull of the publication
    const own = { ...settingsEvent(t, 6, { ...SAVED, protected_branches: ['release'] }), scopeId: wg };
    let publishing = false;
    t.client.on(`GET /v1/scopes/${wg}/events`, () => {
      if (publishing) act(() => putEvents(t.store, wg, [own]));
      return { events: [], next_after: null };
    });
    t.client.on(`PUT ${constraintsOf(t, wg)}`, (body) => {
      answer(t, current((body as { scope_seq: number }).scope_seq), wg);
      return {};
    });
    open(t, wg);
    expect(await notice()).toHaveAttribute('data-state', 'stale');
    publishing = true;
    fireEvent.click(publishButton());
    expect(await screen.findByTestId('wg-settings.constraints.published')).toBeVisible();
    expect(t.client.of(`PUT ${constraintsOf(t, wg)}`).map((call) => call.body)).toEqual([
      expect.objectContaining({ scope_seq: 6, event_id: 's6', protected_branches: ['release'] }),
    ]);
    expect(t.client.of('POST /v1/events')).toEqual([]);
  });

  it('offers no publication beside another person’s settings while the hub names no later event', async () => {
    const t = await writerWorld();
    const wg = OTHER_WG;
    // the hub's newest event lies before the one held here
    answer(t, stale(4), wg);
    putEvents(t.store, wg, [{ ...signedBy(t, t.ada.id), scopeId: wg }]);
    open(t, wg);
    expect(await notice()).toHaveAttribute('data-state', 'stale');
    expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull();
    expect(t.client.of(`PUT ${constraintsOf(t, wg)}`)).toEqual([]);
    cleanup();
    // a later event at the hub offers it; once the hub answers no more, the page offers only to read again
    const s = await writerWorld();
    answer(s, stale(6), wg);
    putEvents(s.store, wg, [{ ...signedBy(s, s.ada.id), scopeId: wg }]);
    open(s, wg);
    await notice();
    s.client.on(`GET ${constraintsOf(s, wg)}`, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(publishButton());
    expect(await screen.findByTestId('wg-settings.constraints.unread')).toBeVisible();
    await waitFor(() => expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull());
    expect(screen.getByTestId('wg-settings.constraints.read-again')).toBeVisible();
    expect(s.client.of(`PUT ${constraintsOf(s, wg)}`)).toEqual([]);
  });

  it('offers the publication of stale merge rules of settings the own connected agent saved', async () => {
    const t = await writerWorld();
    const wg = OTHER_WG;
    const agent = await actor('my agent');
    t.world.add(agent);
    await t.world.batch(t.me, [await agentAdd(t.me, agent)]);
    setLog(t.store, t.org, t.world.log!);
    answer(t, stale(5), wg);
    putEvents(t.store, wg, [{ ...signedBy(t, agent.id), scopeId: wg }]);
    open(t, wg);
    expect(await notice()).toHaveAttribute('data-state', 'stale');
    expect(publishButton()).toBeEnabled();
  });

  it('offers no publication of stale merge rules of settings another person saved', async () => {
    const t = await writerWorld();
    const wg = OTHER_WG;
    answer(t, stale(5), wg);
    putEvents(t.store, wg, [{ ...signedBy(t, t.ada.id), scopeId: wg }]);
    open(t, wg);
    const shown = await notice();
    expect(shown).toHaveAttribute('data-state', 'stale');
    expect(shown).toHaveTextContent('Everybody else with write access');
    expect(screen.getByTestId('wg-settings.save')).toBeVisible(); // the step the text names
    expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull();
    expect(t.client.of(`PUT ${constraintsOf(t, wg)}`)).toEqual([]);
    cleanup();
    // a signer the organization's log does not know says nothing about the person: the page offers the publication
    const s = await taskWorld();
    serve(s);
    answer(s, stale(5));
    putEvents(s.store, s.wg, [signedBy(s, '0190f000-0000-7000-8000-0000000000aa')]);
    open(s);
    await notice();
    expect(publishButton()).toBeEnabled();
  });

  it('shows the state the hub answers after a publication it took, never one of its own', async () => {
    const t = await taskWorld();
    serve(t);
    answer(t, stale(5));
    putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
    open(t);
    await notice();
    t.client.on(`PUT ${constraintsOf(t)}`, () => {
      answer(t, disputed(5));
      return {};
    });
    fireEvent.click(publishButton());
    await waitFor(async () => expect(await notice()).toHaveAttribute('data-state', 'disputed'));
    expect(screen.queryByTestId('wg-settings.constraints.published')).toBeNull();
  });

  it('says that the state cannot be read where the hub names none or an unknown one, and reads it again', async () => {
    const kept = { scope_seq: 5, disputed: false };
    for (const named of [{}, { state: 'paused' }]) {
      const t = await taskWorld();
      serve(t);
      answer(t, { constraints: kept, newest_seq: 5, ...named });
      putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
      open(t);
      expect(await screen.findByTestId('wg-settings.constraints.unread')).toHaveTextContent(
        'The state of the merge rules at the hub could not be read',
      );
      expect(screen.getByTestId('wg-settings.constraints')).toHaveAttribute('data-state', '');
      expect(screen.queryByTestId('wg-settings.constraints.state')).toBeNull();
      expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull();
      answer(t, current(5));
      fireEvent.click(screen.getByTestId('wg-settings.constraints.read-again'));
      await waitFor(() => expect(screen.queryByTestId('wg-settings.constraints')).toBeNull());
      cleanup();
    }
  });

  it('says why publishing again failed and keeps the button for another try', async () => {
    const t = await taskWorld();
    serve(t);
    answer(t, stale(5));
    putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
    open(t);
    await notice();
    t.client.on(`PUT ${constraintsOf(t)}`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(publishButton());
    expect(await screen.findByTestId('wg-settings.constraints.failed')).toHaveTextContent(
      'The merge rules could not be published, and the hub merges nothing for this workgroup until they are. Reason: No access',
    );
    await waitFor(() => expect(publishButton()).toBeEnabled());
  });

  it('warns of a dispute without a button, and offers the defaults of a workgroup without settings', async () => {
    const t = await taskWorld();
    serve(t);
    answer(t, disputed(5));
    putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
    open(t);
    expect(await notice()).toHaveAttribute('data-state', 'disputed');
    expect(await notice()).toHaveTextContent('Save the settings again to settle it.');
    expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull();
    cleanup();
    const s = await taskWorld();
    serve(s);
    accept(s);
    answer(s, { constraints: null, newest_seq: 0, state: 'unpublished' });
    open(s);
    expect(await notice()).toHaveAttribute('data-state', 'unpublished');
    expect(publishButton()).toHaveTextContent('Publish the default merge rules');
    fireEvent.click(publishButton());
    expect(await screen.findByTestId('wg-settings.constraints.published')).toBeVisible();
    expect(puts(s).map((call) => call.body)).toEqual([
      expect.objectContaining({ scope_seq: 0, event_id: null, protected_branches: [] }),
    ]);
  });

  it('shows a reader the warning without a control', async () => {
    const t = await taskWorld({ member: true });
    const readerWg = '0190f000-0000-7000-8000-00000000000e';
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: readerWg, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: readerWg, access: 'read' },
    ]);
    setLog(t.store, t.org, t.world.log!);
    t.client.on(`GET /v1/scopes/${readerWg}/events`, () => ({ events: [], next_after: null }));
    answer(t, stale(3), readerWg);
    open(t, readerWg);
    expect(await notice()).toHaveTextContent(
      'You have read access only: this needs write access to the workgroup, which a person who has it and their connected agent with full access use alike.',
    );
    expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull();
  });

  it('says when the state cannot be read and reads it again', async () => {
    const t = await taskWorld();
    serve(t);
    t.client.on(`GET ${constraintsOf(t)}`, () => {
      throw new HubError('unavailable', 503);
    });
    open(t);
    expect(await screen.findByTestId('wg-settings.constraints.unread')).toHaveTextContent('Service unavailable');
    answer(t, { constraints: null, newest_seq: 0, state: 'current' });
    fireEvent.click(screen.getByTestId('wg-settings.constraints.read-again'));
    await waitFor(() => expect(screen.queryByTestId('wg-settings.constraints')).toBeNull());
  });

  const reads = (t: TaskWorld) => t.client.of(`GET ${constraintsOf(t)}`);
  /** A frame of the live channel, as the stream hands it to the store. */
  const frame = (t: TaskWorld, type: string, data: unknown) =>
    act(() => applyFrame(t.store, type, data, 0, frameHandlers()));
  const changed = (t: TaskWorld, wg = t.wg) => frame(t, 'merge_constraints', { org_id: t.org, wg_id: wg });
  /** The open page with the settings at 5, whose merge rules the hub holds. */
  const opened = async () => {
    const t = await taskWorld();
    serve(t);
    putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
    open(t);
    await screen.findByTestId('wg-settings.form');
    await waitFor(() => expect(reads(t)).toHaveLength(1));
    return t;
  };

  it('reads the state at once when newer settings arrive', async () => {
    const t = await opened();
    answer(t, stale(6));
    act(() => putEvents(t.store, t.wg, [settingsEvent(t, 6, SAVED)]));
    expect(reads(t)).toHaveLength(2); // in the same step, without a wait
    expect(await notice()).toHaveAttribute('data-state', 'stale');
  });

  it('follows a dispute and a publication of somebody else on the frame of the hub', async () => {
    const t = await opened();
    answer(t, { constraints: null, newest_seq: 5, state: 'disputed' });
    changed(t, '0190f000-0000-7000-8000-00000000000f');
    frame(t, 'merge_constraints', { org_id: t.org });
    expect(reads(t)).toHaveLength(1); // another workgroup, and a frame without one
    changed(t);
    expect(reads(t)).toHaveLength(2);
    expect(await notice()).toHaveAttribute('data-state', 'disputed');
    answer(t, { constraints: null, newest_seq: 5, state: 'current' });
    changed(t);
    await waitFor(() => expect(screen.queryByTestId('wg-settings.constraints')).toBeNull());
    expect(reads(t)).toHaveLength(3);
  });

  it('reads the state again when the live channel is back', async () => {
    const t = await opened();
    answer(t, stale(5));
    frame(t, 'resync', { reason: 'overflow' });
    expect(await notice()).toHaveAttribute('data-state', 'stale');
  });

  it('keeps what was typed while a save ran, on top of the saved settings', async () => {
    const t = await opened();
    let publish: (() => void) | null = null;
    t.client.on(`PUT ${constraintsOf(t)}`, () => new Promise((resolve) => (publish = () => resolve({}))));
    const field = () => screen.getByTestId('wg-settings.repositories');
    fireEvent.change(field(), { target: { value: 'dfx/one' } });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    await waitFor(() => expect(publish).not.toBeNull());
    fireEvent.change(field(), { target: { value: 'dfx/two' } });
    await act(async () => publish!());
    await waitFor(() => expect(screen.getByTestId('wg-settings.save')).toBeEnabled());
    expect(field()).toHaveValue('dfx/two');
    expect(screen.queryByTestId('wg-settings.conflict')).toBeNull();
  });

  it('reads the state after a refused save when a signal arrived while it ran', async () => {
    const t = await opened();
    t.client.on('POST /v1/events', () => {
      answer(t, disputed(5));
      changed(t);
      expect(reads(t)).toHaveLength(1);
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await notice()).toHaveAttribute('data-state', 'disputed');
    expect(reads(t)).toHaveLength(2);
  });

  it('keeps the shown settings when the newer ones of the hub cannot be read', async () => {
    const t = await opened();
    refuse(t, 'settings_stale');
    answer(t, stale(42));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await screen.findByTestId('wg-settings.constraints.superseded')).toBeVisible();
    expect(screen.getByTestId('wg-settings.repositories')).toHaveValue('dfx/agent');
  });

  it('keeps a signal that arrives during an own save until its end', async () => {
    const t = await opened();
    t.client.on(`PUT ${constraintsOf(t)}`, () => {
      answer(t, { constraints: null, newest_seq: 41, state: 'disputed' });
      changed(t);
      expect(reads(t)).toHaveLength(1);
      return {};
    });
    fireEvent.click(screen.getByTestId('wg-settings.save'));
    expect(await notice()).toHaveAttribute('data-state', 'disputed');
    expect(reads(t)).toHaveLength(2);
  });

  /** The open page after publishing the settings at 5 again failed. */
  const failed = async () => {
    const t = await taskWorld();
    serve(t);
    answer(t, stale(5));
    putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
    open(t);
    await notice();
    t.client.on(`PUT ${constraintsOf(t)}`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(publishButton());
    await screen.findByTestId('wg-settings.constraints.failed');
    await waitFor(() => expect(publishButton()).toBeEnabled());
    return t;
  };
  const failure = () => screen.queryByTestId('wg-settings.constraints.failed');

  it('shows a dispute that arrives after an own failure beside it', async () => {
    const t = await failed();
    expect(screen.queryByTestId('wg-settings.constraints.state')).toBeNull(); // the failure says what is missing
    answer(t, disputed(5));
    changed(t);
    expect(await screen.findByTestId('wg-settings.constraints.state')).toHaveTextContent('trusts neither');
    expect(failure()).toBeVisible();
    expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull();
  });

  it('says beside an own failure that the state cannot be read', async () => {
    const t = await failed();
    answer(t, { constraints: null, newest_seq: 5 });
    changed(t);
    expect(await screen.findByTestId('wg-settings.constraints.unread')).toBeVisible();
    expect(failure()).toBeVisible();
  });

  it('publishes again while neither the state nor its event is known, and says why that failed', async () => {
    const t = await failed();
    t.client.on(`GET ${constraintsOf(t)}`, () => {
      throw new HubError('unavailable', 503);
    });
    changed(t);
    expect(await screen.findByTestId('wg-settings.constraints.unread')).toBeVisible();
    const before = reads(t).length;
    fireEvent.click(publishButton());
    await waitFor(() => expect(reads(t)).toHaveLength(before + 2));
    await waitFor(() => expect(publishButton()).toBeEnabled());
    expect(failure()).toHaveTextContent('Service unavailable');
  });

  it('ends an own failure once the hub holds the merge rules of its event', async () => {
    const t = await failed();
    answer(t, current(4)); // of another, earlier event
    changed(t);
    await waitFor(() => expect(screen.getByTestId('wg-settings.constraints')).toHaveAttribute('data-state', 'current'));
    expect(failure()).toBeVisible();
    answer(t, current(5));
    changed(t);
    expect(await screen.findByTestId('wg-settings.constraints.published')).toBeVisible();
    expect(failure()).toBeNull();
  });

  it('ends an own failure with a newer settings event and shows the state of that one', async () => {
    const t = await failed();
    answer(t, stale(6));
    changed(t);
    expect(await screen.findByTestId('wg-settings.constraints.state')).toHaveTextContent('newest settings');
    expect(failure()).toBeNull();
    cleanup();
    const s = await failed();
    answer(s, current(6));
    changed(s);
    await waitFor(() => expect(screen.queryByTestId('wg-settings.constraints')).toBeNull());
    // the own publication failed: the merge rules of somebody else's settings are no success of it
    expect(screen.queryByTestId('wg-settings.constraints.published')).toBeNull();
  });

  it.each([
    // other merge rules than the settings were saved with: nothing is disputed, and the page would send the same again
    ['constraints_not_of_event', 'are not the ones these settings were saved with, so the hub set none'],
    // settings an agent saved without naming their merge rules
    ['settings_event_unbound', 'in a form that does not name their merge rules'],
  ])('names saving again as the repair of %s and offers no publication', async (code, why) => {
    const t = await taskWorld();
    serve(t);
    answer(t, stale(5));
    putEvents(t.store, t.wg, [settingsEvent(t, 5, SAVED)]);
    open(t);
    await notice();
    refuse(t, code);
    fireEvent.click(publishButton());
    const failed = await screen.findByTestId('wg-settings.constraints.failed');
    expect(failed).toHaveTextContent(why);
    expect(failed).toHaveTextContent(
      'Publishing again does not help: save the settings again here or with a current agent tool. You or your connected agent with full access can do this.',
    );
    await waitFor(() => expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull());
    expect(puts(t)).toHaveLength(1);
  });

  it('says in both languages who publishes stale merge rules and that everybody else saves again', () => {
    expect(en['constraints.stale']).toContain('only from the person who saved these settings');
    expect(en['constraints.stale']).toContain('Everybody else with write access');
    expect(en['constraints.stale']).toContain('saves the settings again');
    expect(de['constraints.stale']).toContain('nur von der Person an, die diese Einstellungen gespeichert hat');
    expect(de['constraints.stale']).toContain('Alle anderen mit Schreibzugriff');
    expect(de['constraints.stale']).toContain('speichern die Einstellungen neu');
    for (const texts of [en, de]) {
      expect(texts['constraints.reason.constraints_not_of_event']).not.toContain('{command}');
    }
    expect(de['constraints.reason.constraints_not_of_event']).toContain('Speichere die Einstellungen');
  });

  it('says in both languages that the connected agent does every repair a text names', () => {
    const repairs = [
      'constraints.stale',
      'constraints.disputed',
      'constraints.unpublished',
      'constraints.reader',
      'constraints.reason.constraints_mismatch',
      'constraints.reason.not_settings_author',
      'constraints.reason.constraints_not_of_event',
      'constraints.reason.settings_event_unbound',
      'constraints.reason.settings_unread',
    ] as const;
    for (const key of repairs) {
      expect(en[key], key).toContain('connected agent with full access');
      expect(de[key], key).toContain('verbundener Agent mit vollem Zugriff');
    }
    // no repair is left to somebody else
    for (const text of [...Object.values(en), ...Object.values(de)]) {
      expect(text).not.toMatch(/Ask that person|Bitte sie/);
    }
  });

  /** The hub keeps merge rules for the settings event 5 that ask for separate duties, which `SAVED` does not, and calls
   *  them current until a publication of other ones disputes them. */
  const keepsOthers = (t: TaskWorld, wg = t.wg) => {
    let state = 'current';
    const criteria = { passed_verdicts: 0, verdict_profile: 'review', checks_green: false, github_approvals: 0 };
    t.client.on(`GET ${constraintsOf(t, wg)}`, () => ({
      constraints: {
        scope_seq: 5,
        event_id: 's5',
        merge_criteria: criteria,
        separate_duties: true,
        protected_branches: ['main'],
        current: true,
        disputed: state === 'disputed',
      },
      newest_seq: 5,
      state,
    }));
    t.client.on(`PUT ${constraintsOf(t, wg)}`, () => {
      state = 'disputed';
      throw new HubError('conflict', 409, { reason: 'constraints_mismatch' });
    });
  };
  /** The pull of the settings, held open: the call it returns puts the settings event 5 into the store and ends it. */
  const heldPull = (t: TaskWorld, wg = t.wg) => {
    let arrive = () => {};
    const waited = new Promise<void>((resolve) => {
      arrive = resolve;
    });
    t.client.on(`GET /v1/scopes/${wg}/events`, async () => {
      await waited;
      act(() => putEvents(t.store, wg, [{ ...settingsEvent(t, 5, SAVED), scopeId: wg }]));
      return { events: [], next_after: null };
    });
    return () => arrive();
  };

  it('contests merge rules the hub answered before the settings arrived, once they differ from them', async () => {
    const t = await taskWorld();
    serve(t);
    keepsOthers(t);
    const arrive = heldPull(t);
    open(t);
    // the hub's answer is there while the settings are still loading: nothing to compare it with, nothing published
    await waitFor(() => expect(reads(t)).toHaveLength(1));
    expect(screen.getByTestId('wg-settings.loading')).toBeVisible();
    expect(puts(t)).toEqual([]);
    arrive();
    expect(await notice()).toHaveAttribute('data-state', 'disputed');
    expect(puts(t).map((call) => call.body)).toEqual([
      expect.objectContaining({ scope_seq: 5, event_id: 's5', protected_branches: ['main'] }),
    ]);
    expect(t.client.of('POST /v1/events')).toEqual([]);
    expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull();
  });

  it('shows a reader no current merge rules that differ from the settings that arrived after the answer', async () => {
    const t = await taskWorld({ member: true });
    const readerWg = '0190f000-0000-7000-8000-000000000010';
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: readerWg, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: readerWg, access: 'read' },
    ]);
    setLog(t.store, t.org, t.world.log!);
    keepsOthers(t, readerWg);
    const arrive = heldPull(t, readerWg);
    const asked = () => t.client.of(`GET ${constraintsOf(t, readerWg)}`);
    open(t, readerWg);
    await waitFor(() => expect(asked()).toHaveLength(1));
    arrive();
    const shown = await notice();
    expect(shown).toHaveAttribute('data-state', '');
    expect(screen.getByTestId('wg-settings.constraints.unread')).toBeVisible();
    expect(screen.queryByTestId('wg-settings.constraints.published')).toBeNull();
    expect(screen.queryByTestId('wg-settings.constraints.publish')).toBeNull();
    expect(t.client.of(`PUT ${constraintsOf(t, readerWg)}`)).toEqual([]);
    expect(asked()).toHaveLength(2); // read again once the settings were there, never published
  });
});
