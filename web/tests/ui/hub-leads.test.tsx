// Whether the hub leads the pull requests of a workgroup, in jsdom (owner order of 2026-12-28, `HubLeadsSection.tsx`):
// the card beside auto-merge on the workgroup's settings page with its state as the hub answers it (loading, on and off
// since a time, never set read as off without a time), the button of an admin of the organization that switches it on
// and off, a reader without a control, a failed read and a failed change, nothing of one workgroup under another after
// a navigation (a pending read, a pending change, a failed read of the destination), and its texts in both languages.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import de from '../../src/core/i18n/lazy/wg-settings.de.json';
import en from '../../src/core/i18n/lazy/wg-settings.en.json';
import { HubError } from '../../src/core/net/signedFetch';
import { ensureOrg, setLog } from '../../src/core/store/slices/orgs';
import { routes } from '../../src/ui/screens/wg-settings/routes';
import { idOf, World } from '../core/log/world';
import { type TaskWorld, taskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const AT = '2026-12-28T10:00:00.000Z';
const NEVER = { enabled: false, set_by: null, set_at: null };

function answers(t: TaskWorld, wg: string) {
  t.client.on(`GET /v1/scopes/${wg}/events`, () => ({ events: [], next_after: null }));
  t.client.on(`GET /v1/workgroups/${wg}/auto-merge`, () => NEVER);
  t.client.on(`GET /v1/workgroups/${wg}/logs`, () => ({
    released: false,
    set_by: null,
    set_at: null,
    configured: true,
    queries: [],
    next_before: null,
  }));
}

function settingsPage(t: TaskWorld) {
  answers(t, t.wg);
  return mount(t, routes as never, `/o/${t.org}/w/${t.wg}/settings`);
}

/** A second organization of the user with its own workgroup, whose settings page the same screen shows. */
async function elsewhere(t: TaskWorld) {
  const other = new World(await idOf('other org'), await idOf('other wg'));
  other.add(t.me);
  await other.batch(t.me, [
    { type: 'genesis', subject: t.me.id, pub: t.me.identity.public(), default_wg: other.defaultWg, private: false },
  ]);
  ensureOrg(t.store, other.org);
  setLog(t.store, other.org, other.log!);
  answers(t, other.defaultWg);
  return { path: `/o/${other.org}/w/${other.defaultWg}/settings`, wg: other.defaultWg };
}

const card = () => screen.getByTestId('wg-settings.hub-leads');
const state = () => screen.getByTestId('wg-settings.hub-leads.state');

describe('the card “Hub leads pull requests”', () => {
  it('says it loads until the hub answers, then shows a never set setting as off without a time', async () => {
    const t = await taskWorld();
    let answer: (body: unknown) => void = () => undefined;
    t.client.on(`GET /v1/workgroups/${t.wg}/hub-leads`, () => new Promise((resolve) => (answer = resolve)));
    settingsPage(t);
    expect(await screen.findByTestId('wg-settings.hub-leads.loading')).toHaveTextContent('Loading the setting');
    expect(screen.queryByTestId('wg-settings.hub-leads.state')).toBeNull();
    expect(screen.queryByTestId('wg-settings.hub-leads.toggle')).toBeNull();
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/hub-leads`).length).toBeGreaterThan(0));
    answer(NEVER);
    expect(await screen.findByTestId('wg-settings.hub-leads.state')).toHaveTextContent(
      'Off: the hub switches the working mode “Coordinator” on for no task.',
    );
    expect(state()).toHaveAttribute('data-enabled', 'false');
    expect(state()).not.toHaveTextContent('since');
    expect(screen.queryByTestId('wg-settings.hub-leads.since')).toBeNull();
    expect(screen.queryByTestId('wg-settings.hub-leads.loading')).toBeNull();
    // the heading with its (i), the explanation only behind it (calm pages)
    expect(within(card()).getByRole('heading', { level: 2 })).toHaveTextContent('Hub leads pull requests');
    expect(card()).not.toHaveTextContent('leads it to the merge');
    fireEvent.click(screen.getByTestId('wg-settings.hub-leads.info'));
    expect(screen.getByTestId('wg-settings.hub-leads.info.text')).toHaveTextContent(
      'off again where it switched it on itself',
    );
  });

  it('stands right after the auto-merge card', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/hub-leads`, () => NEVER);
    settingsPage(t);
    await screen.findByTestId('wg-settings.hub-leads.state');
    expect(screen.getByTestId('wg-settings.auto-merge').nextElementSibling).toBe(card());
  });

  it('lets an admin of the organization switch it on and off, each with its time', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/hub-leads`, () => NEVER);
    t.client.on(`PUT /v1/workgroups/${t.wg}/hub-leads`, (body) => ({
      enabled: (body as { enabled: boolean }).enabled,
      set_by: t.me.id,
      set_at: AT,
    }));
    settingsPage(t);
    await screen.findByTestId('wg-settings.hub-leads.state');
    const toggle = () => screen.getByTestId('wg-settings.hub-leads.toggle');
    expect(toggle()).toHaveTextContent('Let the hub lead the pull requests');
    fireEvent.click(toggle());
    await waitFor(() => expect(state()).toHaveAttribute('data-enabled', 'true'));
    expect(state()).toHaveTextContent('On since');
    expect(state()).toHaveTextContent('the hub leads the open pull requests of this workgroup.');
    expect(state()).not.toHaveTextContent(AT);
    expect(screen.getByTestId('wg-settings.hub-leads.since')).toBeInTheDocument();
    expect(toggle()).toHaveTextContent('Stop the hub leading the pull requests');
    fireEvent.click(toggle());
    await waitFor(() => expect(state()).toHaveAttribute('data-enabled', 'false'));
    expect(state()).toHaveTextContent('Off since');
    expect(state()).toHaveTextContent('for no task.');
    expect(t.client.of(`PUT /v1/workgroups/${t.wg}/hub-leads`).map((call) => call.body)).toEqual([
      { enabled: true },
      { enabled: false },
    ]);
  });

  it('shows a member the state without a control, also on without a time', async () => {
    const t = await taskWorld({ member: true });
    t.client.on(`GET /v1/workgroups/${t.wg}/hub-leads`, () => ({ enabled: true, set_by: t.ada.id, set_at: null }));
    settingsPage(t);
    expect(await screen.findByTestId('wg-settings.hub-leads.state')).toHaveTextContent(
      'On: the hub leads the open pull requests of this workgroup.',
    );
    expect(state()).not.toHaveTextContent('since');
    expect(screen.queryByTestId('wg-settings.hub-leads.toggle')).toBeNull();
    // the (i) is its only button
    expect(within(card()).getAllByRole('button')).toEqual([screen.getByTestId('wg-settings.hub-leads.info')]);
  });

  it('says when the setting cannot be read, never as a state', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/hub-leads`, () => {
      throw new HubError('forbidden', 403);
    });
    settingsPage(t);
    const failed = await screen.findByTestId('wg-settings.hub-leads.failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed.textContent).not.toContain('forbidden');
    expect(screen.queryByTestId('wg-settings.hub-leads.state')).toBeNull();
    expect(screen.queryByTestId('wg-settings.hub-leads.loading')).toBeNull();
    expect(screen.queryByTestId('wg-settings.hub-leads.toggle')).toBeNull();
    const s = await taskWorld();
    s.client.on(`GET /v1/workgroups/${s.wg}/hub-leads`, () => ({ enabled: 'yes' }));
    settingsPage(s);
    await waitFor(() => expect(screen.getAllByTestId('wg-settings.hub-leads.failed')).toHaveLength(2));
  });

  it('says when a change is refused and keeps the state the hub holds', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/hub-leads`, () => ({ enabled: false, set_by: t.me.id, set_at: AT }));
    t.client.on(`PUT /v1/workgroups/${t.wg}/hub-leads`, () => {
      throw new HubError('mode_needs_instruction', 403);
    });
    settingsPage(t);
    expect(await screen.findByTestId('wg-settings.hub-leads.state')).toHaveTextContent('Off since');
    fireEvent.click(screen.getByTestId('wg-settings.hub-leads.toggle'));
    const failed = await screen.findByTestId('wg-settings.hub-leads.failed');
    expect(failed.textContent).not.toContain('mode_needs_instruction');
    expect(state()).toHaveAttribute('data-enabled', 'false');
    await waitFor(() => expect(screen.getByTestId('wg-settings.hub-leads.toggle')).toBeEnabled());
    // a change that succeeds afterwards takes the message away
    t.client.on(`PUT /v1/workgroups/${t.wg}/hub-leads`, () => ({ enabled: true, set_by: t.me.id, set_at: AT }));
    fireEvent.click(screen.getByTestId('wg-settings.hub-leads.toggle'));
    await waitFor(() => expect(state()).toHaveAttribute('data-enabled', 'true'));
    expect(screen.queryByTestId('wg-settings.hub-leads.failed')).toBeNull();
  });

  it('shows nothing of one workgroup under another while the other one loads', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/hub-leads`, () => ({ enabled: true, set_by: t.me.id, set_at: AT }));
    const other = await elsewhere(t);
    t.client.on(`GET /v1/workgroups/${other.wg}/hub-leads`, () => new Promise(() => undefined));
    const { router } = settingsPage(t);
    await waitFor(() => expect(state()).toHaveAttribute('data-enabled', 'true'));
    await act(() => router.navigate(other.path));
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${other.wg}/hub-leads`).length).toBeGreaterThan(0));
    expect(screen.getByTestId('wg-settings.hub-leads.loading')).toBeInTheDocument();
    expect(screen.queryByTestId('wg-settings.hub-leads.state')).toBeNull();
    expect(screen.queryByTestId('wg-settings.hub-leads.toggle')).toBeNull();
  });

  it('never shows the late answer of a change under the workgroup opened since', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/hub-leads`, () => NEVER);
    let answer: (body: unknown) => void = () => undefined;
    t.client.on(`PUT /v1/workgroups/${t.wg}/hub-leads`, () => new Promise((resolve) => (answer = resolve)));
    const other = await elsewhere(t);
    t.client.on(`GET /v1/workgroups/${other.wg}/hub-leads`, () => NEVER);
    const { router } = settingsPage(t);
    fireEvent.click(await screen.findByTestId('wg-settings.hub-leads.toggle'));
    await waitFor(() => expect(t.client.of(`PUT /v1/workgroups/${t.wg}/hub-leads`)).toHaveLength(1));
    await act(() => router.navigate(other.path));
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${other.wg}/hub-leads`).length).toBeGreaterThan(0));
    await waitFor(() => expect(state()).toHaveAttribute('data-enabled', 'false'));
    await act(async () => answer({ enabled: true, set_by: t.me.id, set_at: AT }));
    expect(state()).toHaveAttribute('data-enabled', 'false');
    expect(state()).not.toHaveTextContent('since');
    expect(screen.getByTestId('wg-settings.hub-leads.toggle')).toBeEnabled();
    expect(t.client.of(`PUT /v1/workgroups/${other.wg}/hub-leads`)).toHaveLength(0);
  });

  it('shows only the failed read of the workgroup opened, never the state of the one before', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/hub-leads`, () => ({ enabled: true, set_by: t.me.id, set_at: AT }));
    const other = await elsewhere(t);
    t.client.on(`GET /v1/workgroups/${other.wg}/hub-leads`, () => {
      throw new HubError('forbidden', 403);
    });
    const { router } = settingsPage(t);
    await waitFor(() => expect(state()).toHaveAttribute('data-enabled', 'true'));
    await act(() => router.navigate(other.path));
    expect(await screen.findByTestId('wg-settings.hub-leads.failed')).toHaveAttribute('role', 'alert');
    expect(screen.queryByTestId('wg-settings.hub-leads.state')).toBeNull();
    expect(screen.queryByTestId('wg-settings.hub-leads.toggle')).toBeNull();
  });

  it('has every text in both languages', () => {
    const catalogs = [en, de] as Record<string, string>[];
    for (const catalog of catalogs) {
      for (const key of [
        'title',
        'intro',
        'loading',
        'on',
        'on-untimed',
        'off',
        'off-default',
        'switch-on',
        'switch-off',
      ]) {
        expect(catalog[`hub-leads.${key}`], key).toBeTruthy();
      }
      expect(catalog['hub-leads.on']).toContain('{since}');
      expect(catalog['hub-leads.off']).toContain('{since}');
    }
    expect(Object.keys(de).sort()).toEqual(Object.keys(en).sort());
  });
});
