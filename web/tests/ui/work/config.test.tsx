// U-WEB-work-config (ADR-906 sections 1, 2 and 10; WM-19a): the pages of the organization's issue types and
// resolutions with their full lists - for an admin (new, edit, rename, move, archive, restore, with the hub's
// refusals), for a member (read only), for a reader who cannot open the organization's configuration (invariant 16), and
// with work management off (no entry; the routes carry the feature, which the router leaves out).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import type { AppSession } from '../../../src/core/account/session';
import { createI18n, type Locale } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { setActiveOrg } from '../../../src/core/store/slices/session';
import { WORK_MANAGEMENT } from '../../../src/core/work/features';
import { RESOLUTION_KIND, TYPE_KIND } from '../../../src/core/work/names';
import { I18nProvider } from '../../../src/ui/i18n';
import { preloadScreens } from '../../../src/ui/lazy/screen';
import { topicsHidden } from '../../../src/ui/screens/topics/nav';
import { nav } from '../../../src/ui/screens/work-config/nav';
import { routes } from '../../../src/ui/screens/work-config/routes';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { putSealed, sealed, setSwitch } from '../../core/work/fixtures';
import { taskWorld, type TaskWorld } from '../../core/tasks/world';
import { appStandIn } from '../app-stand-in';
import { explained } from '../explained';

afterEach(cleanup);

type World = TaskWorld & { readonly app: AppSession };
type Handler = (body: Record<string, unknown>, target: string) => unknown;

const USER = '0190f000-0000-7000-8000-0000000000aa';
const AT = '2026-12-23T08:00:00.000Z';
const id = (index: number) => `0190f000-0000-7000-8000-0000000b${String(index).padStart(4, '0')}`;
const BUILT_IN = [
  { issue_type: 'epic', level: 'epic', icon: 'epic' },
  { issue_type: 'story', level: 'standard', icon: 'story' },
  { issue_type: 'task', level: 'standard', icon: 'task' },
  { issue_type: 'bug', level: 'standard', icon: 'bug' },
  { issue_type: 'subtask', level: 'subtask', icon: 'subtask' },
];
const ownType = (ref: string, extra: Record<string, unknown> = {}) => ({
  type_id: ref,
  level: 'standard',
  icon: 'feature',
  color: 'blue',
  created_by: USER,
  created_at: AT,
  archived_at: null,
  ...extra,
});
const resolution = (ref: string, position: number, archived: string | null = null) => ({
  resolution_id: ref,
  position,
  created_by: USER,
  created_at: AT,
  archived_at: archived,
});

async function world(options: { member?: boolean } = {}): Promise<World> {
  const t = await taskWorld({ member: options.member === true });
  setSwitch(t.store, true);
  setActiveOrg(t.store, t.org);
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 9000 }] }));
  return { ...t, app: appStandIn({ store: t.store, tasks: t.context }) };
}

/** Answers every `method` request whose target starts with `prefix` (an ID the page chose itself). */
function prefixed(t: World, method: string, prefix: string, handler: Handler): void {
  const original = t.client.request.bind(t.client);
  t.client.request = async (verb: string, target: string, options: { body?: unknown } = {}) => {
    if (verb !== method || !target.startsWith(prefix)) return original(verb, target, options);
    t.client.calls.push({ method: verb, target, body: options.body });
    return handler((options.body ?? {}) as Record<string, unknown>, target);
  };
}

const last = (target: string): string => target.split('/').at(-1)!;

/** Names of `kind` sealed for the organization, from scope sequence `from` on. */
function name(t: World, kind: string, entries: readonly (readonly [string, string])[], from = 100): void {
  putSealed(
    t.store,
    t.org,
    entries.map(([ref, text], index) => sealed(t.org, from + index, kind, ref, { name: text })),
  );
}

/** A name of `kind` that this browser cannot open (a locked event names its ref in its raw header only). */
function lockedName(t: World, kind: string, ref: string, seq = 90): void {
  const entry = sealed(t.org, seq, kind, ref, null, 'locked');
  (entry.event as { header: Record<string, unknown> }).header.ref = ref;
  putSealed(t.store, t.org, [entry]);
}

async function mount(t: World, path: string, locale: Locale = 'en') {
  await preloadScreens();
  const router = createMemoryRouter([...routes, { path: '*', element: <p data-testid="elsewhere" /> }], {
    initialEntries: [path],
  });
  render(
    <I18nProvider value={createI18n(locale)}>
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <RouterProvider router={router} />
      </AppEnvProvider>
    </I18nProvider>,
  );
  return router;
}

/** Opens the row menu `menu` of `row` and chooses `item`. */
async function choose(row: HTMLElement, menu: string, item: string) {
  fireEvent.click(within(row).getByTestId(`${menu}.more`));
  fireEvent.click(await within(row).findByTestId(item));
}

describe('the entries and routes of the configuration', () => {
  it('names the two pages of the organization, hidden while work management is off or not readable', async () => {
    expect(nav.map((entry) => [entry.id, entry.to, entry.category])).toEqual([
      ['issue-types', '/o/:org/settings/issue-types', 'org'],
      ['resolutions', '/o/:org/settings/resolutions', 'org'],
    ]);
    expect(routes.map((route) => [route.path, route.handle])).toEqual([
      ['/o/:org/settings/issue-types', { feature: WORK_MANAGEMENT }],
      ['/o/:org/settings/issue-types/all', { feature: WORK_MANAGEMENT }],
      ['/o/:org/settings/resolutions', { feature: WORK_MANAGEMENT }],
      ['/o/:org/settings/resolutions/all', { feature: WORK_MANAGEMENT }],
    ]);
    // the rule of every page of work management of the organization, the one of the topics
    for (const entry of nav) expect(entry.hidden).toBe(topicsHidden);
    const t = await world();
    const hidden = () => nav.map((entry) => entry.hidden!(t.store.getState()));
    expect(hidden()).toEqual([false, false]);
    setSwitch(t.store, false);
    expect(hidden()).toEqual([true, true]);
    setSwitch(t.store, true);
    t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-00000000beef' }));
    expect(hidden()).toEqual([true, true]);
    t.store.update('session', (session) => ({ ...session, activeOrg: null }));
    expect(hidden()).toEqual([false, false]);
  });
});

describe('the issue types', () => {
  function types(t: World, rows: () => unknown[]) {
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({
      built_in: BUILT_IN,
      types: rows(),
      icons: [],
      colors: [],
    }));
  }

  it('lists the built-in types and the first ten live own types by name, the archived ones behind a link', async () => {
    const t = await world();
    const rows = [
      ...Array.from({ length: 11 }, (_, index) => ownType(id(index))),
      ownType(id(20), { archived_at: AT, color: null }),
    ];
    types(t, () => rows);
    name(t, TYPE_KIND, [
      ...Array.from({ length: 10 }, (_, index) => [id(index), `Type ${String(10 - index).padStart(2, '0')}`] as const),
      [id(20), 'Gone'],
    ]);
    await mount(t, `/o/${t.org}/settings/issue-types`);
    await waitFor(() => expect(screen.getByTestId('workconfig.types')).toHaveAttribute('data-read', 'true'));
    expect(screen.getAllByTestId('workconfig.built-in.item')).toHaveLength(5);
    const list = screen.getByTestId('workconfig.types.list');
    // the named ones by name, the one without a name after them; ten at most
    expect(
      within(list)
        .getAllByTestId('workconfig.type.name')
        .map((node) => node.textContent),
    ).toEqual(Array.from({ length: 10 }, (_, index) => `Type ${String(index + 1).padStart(2, '0')}`));
    expect(screen.getByTestId('workconfig.types.overview.show-all')).toHaveTextContent('Show all 11');
    expect(screen.getByTestId('workconfig.types.overview.remainder')).toHaveTextContent('Show the archived types (1)');
    expect(within(list).getAllByTestId('workconfig.type.facts')[0]).toHaveTextContent('Standard level · Colour: Blue');
    expect(screen.getByTestId('workconfig.types.new')).toBeInTheDocument();
    expect(screen.queryByTestId('workconfig.types.readonly')).toBeNull();
    // the rows' menus opt in to opening above where below they would be covered (`flipUp`)
    for (const menu of within(list).getAllByTestId('workconfig.type.menu')) {
      expect(menu).toHaveAttribute('data-flips-up', 'true');
    }
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toContain('kinds=type.profile');
    // the full list holds every own type, the archived one too, and searches their names
    cleanup();
    await mount(t, `/o/${t.org}/settings/issue-types/all`);
    const all = await screen.findAllByTestId('workconfig.types.item');
    expect(all).toHaveLength(12);
    const gone = all.find((row) => row.getAttribute('data-type') === id(20))!;
    expect(within(gone).getByTestId('workconfig.type.facts')).toHaveTextContent('No colour · Archived');
    expect(screen.getByTestId('workconfig.types.page.read')).toHaveAttribute('data-read', 'true');
  });

  it('says a type without a name and one whose name is locked, and offers no new type at the live bound', async () => {
    const t = await world();
    // the types without a name come in descending IDs: they are ordered by ID
    types(t, () => [
      ownType(id(2)),
      ownType(id(1)),
      ...Array.from({ length: 48 }, (_, index) => ownType(id(200 - index))),
    ]);
    lockedName(t, TYPE_KIND, id(2));
    await mount(t, `/o/${t.org}/settings/issue-types/all`);
    const texts = (await screen.findAllByTestId('workconfig.types.item')).map(
      (row) => within(row).getByTestId('workconfig.type.name').textContent,
    );
    expect(texts).toContain('Type without a name');
    expect(texts).toContain('Name not readable here');
    cleanup();
    await mount(t, `/o/${t.org}/settings/issue-types`);
    expect(await screen.findByTestId('workconfig.types.full')).toHaveTextContent('50 live own types');
    expect(screen.queryByTestId('workconfig.types.new')).toBeNull();
  });

  it('adds a type, its row first, then its name; an invalid name is said and nothing is sent', async () => {
    const t = await world();
    const rows: unknown[] = [];
    types(t, () => rows);
    prefixed(t, 'PUT', `/v1/orgs/${t.org}/issue-types/`, (body, target) => {
      rows.push(ownType(last(target), body));
      return { type: ownType(last(target), body) };
    });
    await mount(t, `/o/${t.org}/settings/issue-types`);
    expect(await screen.findByTestId('workconfig.types.empty')).toHaveTextContent('add one with "New type"');
    fireEvent.click(screen.getByTestId('workconfig.types.new'));
    const dialog = await screen.findByTestId('workconfig.type.dialog');
    expect(dialog).toHaveAccessibleName('New issue type');
    expect(document.activeElement).toBe(within(dialog).getByTestId('workconfig.type.name-field'));
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    expect(await within(dialog).findByTestId('workconfig.type.invalid')).toBeInTheDocument();
    expect(within(dialog).getByTestId('workconfig.type.name-field')).toHaveAttribute('aria-invalid', 'true');
    expect(t.client.calls.filter((call) => call.method === 'PUT')).toHaveLength(0);
    fireEvent.change(within(dialog).getByTestId('workconfig.type.name-field'), { target: { value: '  Spike ' } });
    fireEvent.change(within(dialog).getByTestId('workconfig.type.level'), { target: { value: 'subtask' } });
    const icons = within(dialog).getAllByTestId('workconfig.type.icon') as HTMLInputElement[];
    expect(icons).toHaveLength(16);
    fireEvent.click(icons.find((input) => input.value === 'spike')!);
    fireEvent.change(within(dialog).getByTestId('workconfig.type.color'), { target: { value: 'green' } });
    fireEvent.change(within(dialog).getByTestId('workconfig.type.color'), { target: { value: '' } });
    fireEvent.change(within(dialog).getByTestId('workconfig.type.color'), { target: { value: 'green' } });
    fireEvent.submit(within(dialog).getByTestId('workconfig.type.form'));
    await waitFor(() => expect(screen.queryByTestId('workconfig.type.dialog')).toBeNull());
    const puts = t.client.calls.filter((call) => call.method === 'PUT');
    expect(puts.map((call) => call.body)).toEqual([{ level: 'subtask', icon: 'spike', color: 'green' }]);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    expect(screen.getByTestId('workconfig.types.notice')).toHaveTextContent('Spike is saved.');
    expect(screen.getByTestId('workconfig.types.notice')).toHaveAttribute('role', 'status');
    // the page reads the rows again after the save, and the store's own types follow
    await waitFor(() => expect(screen.getAllByTestId('workconfig.types.list.item')).toHaveLength(1));
    expect(Object.keys(t.store.getState().work.types[t.org]!.types)).toEqual([last(puts[0]!.target)]);
  });

  it('keeps the stored row after its name failed, and stores only the name when saved again', async () => {
    const t = await world();
    types(t, () => []);
    prefixed(t, 'PUT', `/v1/orgs/${t.org}/issue-types/`, (body, target) => ({ type: ownType(last(target), body) }));
    let fail = true;
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on('POST /v1/events', async () => {
      await held;
      if (fail) throw new HubError('unavailable', 503);
      return { results: [{ scope_id: t.org, scope_seq: 9001 }] };
    });
    await mount(t, `/o/${t.org}/settings/issue-types`);
    fireEvent.click(await screen.findByTestId('workconfig.types.new'));
    const dialog = await screen.findByTestId('workconfig.type.dialog');
    fireEvent.change(within(dialog).getByTestId('workconfig.type.name-field'), { target: { value: 'Chore' } });
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    // while the save is on its way a second submit sends nothing, and Escape keeps the dialog
    expect(await within(dialog).findByTestId('workconfig.type.saving')).toBeInTheDocument();
    fireEvent.submit(within(dialog).getByTestId('workconfig.type.form'));
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.getByTestId('workconfig.type.dialog')).toBeInTheDocument();
    release();
    expect(await within(dialog).findByTestId('workconfig.type.failed')).toHaveTextContent(
      'The type is saved, but its name could not be stored',
    );
    fail = false;
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    await waitFor(() => expect(screen.queryByTestId('workconfig.type.dialog')).toBeNull());
    // one row, two sends of its name
    expect(t.client.calls.filter((call) => call.method === 'PUT')).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
  });

  it('shows the level of a new type as fixed once its row is stored, also when its name failed', async () => {
    const t = await world();
    types(t, () => []);
    prefixed(t, 'PUT', `/v1/orgs/${t.org}/issue-types/`, (body, target) => ({ type: ownType(last(target), body) }));
    let fail = true;
    t.client.on('POST /v1/events', () => {
      if (fail) throw new HubError('unavailable', 503);
      return { results: [{ scope_id: t.org, scope_seq: 9001 }] };
    });
    await mount(t, `/o/${t.org}/settings/issue-types`);
    fireEvent.click(await screen.findByTestId('workconfig.types.new'));
    const dialog = await screen.findByTestId('workconfig.type.dialog');
    fireEvent.change(within(dialog).getByTestId('workconfig.type.name-field'), { target: { value: 'Chore' } });
    fireEvent.change(within(dialog).getByTestId('workconfig.type.level'), { target: { value: 'subtask' } });
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    expect(await within(dialog).findByTestId('workconfig.type.failed')).toHaveTextContent(
      'The type is saved, but its name could not be stored',
    );
    // the row is stored with its level: the level is no longer a choice, it is said as fixed
    expect(within(dialog).queryByTestId('workconfig.type.level')).toBeNull();
    expect(within(dialog).getByTestId('workconfig.type.level-fixed')).toHaveTextContent('Sub-task level');
    expect(dialog).toHaveTextContent('The level of a saved type never changes.');
    // a changed icon is stored with the stored level, never another one
    const icons = within(dialog).getAllByTestId('workconfig.type.icon') as HTMLInputElement[];
    fireEvent.click(icons.find((input) => input.value === 'spike')!);
    fail = false;
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    await waitFor(() => expect(screen.queryByTestId('workconfig.type.dialog')).toBeNull());
    const puts = t.client.calls.filter((call) => call.method === 'PUT');
    expect(puts.map((call) => call.body)).toEqual([
      { level: 'subtask', icon: 'task', color: null },
      { level: 'subtask', icon: 'spike', color: null },
    ]);
  });

  it('reads the page again when a dialog that stored a row is cancelled', async () => {
    const t = await world();
    const rows: unknown[] = [];
    types(t, () => rows);
    prefixed(t, 'PUT', `/v1/orgs/${t.org}/issue-types/`, (body, target) => {
      rows.push(ownType(last(target), body));
      return { type: ownType(last(target), body) };
    });
    t.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    await mount(t, `/o/${t.org}/settings/issue-types`);
    fireEvent.click(await screen.findByTestId('workconfig.types.new'));
    let dialog = await screen.findByTestId('workconfig.type.dialog');
    // a dialog that wrote nothing closes without a read
    fireEvent.click(within(dialog).getByTestId('workconfig.type.cancel'));
    const reads = () => t.client.of(`GET /v1/orgs/${t.org}/issue-types`).length;
    const before = reads();
    fireEvent.click(screen.getByTestId('workconfig.types.new'));
    dialog = await screen.findByTestId('workconfig.type.dialog');
    fireEvent.change(within(dialog).getByTestId('workconfig.type.name-field'), { target: { value: 'Chore' } });
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    expect(await within(dialog).findByTestId('workconfig.type.failed')).toBeInTheDocument();
    expect(reads()).toBe(before);
    // the row is stored, its name is not: Cancel reads the page again, and the row is there to be named
    fireEvent.click(within(dialog).getByTestId('workconfig.type.cancel'));
    expect(screen.queryByTestId('workconfig.type.dialog')).toBeNull();
    await waitFor(() => expect(reads()).toBe(before + 1));
    const item = await screen.findByTestId('workconfig.types.list.item');
    expect(within(item).getByTestId('workconfig.type.name')).toHaveTextContent('Type without a name');
  });

  it('says that a name this browser cannot open cannot be replaced here, without offering to save again', async () => {
    const t = await world();
    types(t, () => [ownType(id(2))]);
    lockedName(t, TYPE_KIND, id(2));
    t.client.on(`PUT /v1/orgs/${t.org}/issue-types/${id(2)}`, (body) => ({ type: ownType(id(2), body as never) }));
    await mount(t, `/o/${t.org}/settings/issue-types`);
    await choose(
      await screen.findByTestId('workconfig.types.list.item'),
      'workconfig.type.menu',
      'workconfig.type.edit',
    );
    const dialog = await screen.findByTestId('workconfig.type.dialog');
    fireEvent.change(within(dialog).getByTestId('workconfig.type.name-field'), { target: { value: 'Chore' } });
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    const failed = await within(dialog).findByTestId('workconfig.type.failed');
    expect(failed).toHaveAttribute('data-code', 'locked');
    expect(failed).toHaveTextContent(
      'The name cannot be read in this browser, so it cannot be replaced here. Leave the field empty to keep the name and save the rest.',
    );
    expect(failed).not.toHaveTextContent('Save again');
    expect(failed).not.toHaveTextContent('Unexpected error');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('says a refused row, and Escape and Cancel close the dialog', async () => {
    const t = await world();
    types(t, () => []);
    prefixed(t, 'PUT', `/v1/orgs/${t.org}/issue-types/`, () => {
      throw new HubError('quota_exceeded', 413);
    });
    await mount(t, `/o/${t.org}/settings/issue-types`);
    fireEvent.click(await screen.findByTestId('workconfig.types.new'));
    let dialog = await screen.findByTestId('workconfig.type.dialog');
    fireEvent.change(within(dialog).getByTestId('workconfig.type.name-field'), { target: { value: 'Chore' } });
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    const failed = await within(dialog).findByTestId('workconfig.type.failed');
    expect(failed).toHaveAttribute('data-code', 'quota_exceeded');
    expect(failed).toHaveTextContent('The type could not be saved');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    fireEvent.click(within(dialog).getByTestId('workconfig.type.cancel'));
    expect(screen.queryByTestId('workconfig.type.dialog')).toBeNull();
    fireEvent.click(screen.getByTestId('workconfig.types.new'));
    dialog = await screen.findByTestId('workconfig.type.dialog');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByTestId('workconfig.type.dialog')).toBeNull();
  });

  it('edits a type: its level stays, a changed icon or colour is stored, an unchanged name is not sent again', async () => {
    const t = await world();
    types(t, () => [ownType(id(1)), ownType(id(2), { level: 'epic', color: null })]);
    name(t, TYPE_KIND, [[id(1), 'Feature']]);
    lockedName(t, TYPE_KIND, id(2));
    t.client.on(`PUT /v1/orgs/${t.org}/issue-types/${id(1)}`, (body) => ({ type: ownType(id(1), body as never) }));
    t.client.on(`PUT /v1/orgs/${t.org}/issue-types/${id(2)}`, (body) => ({ type: ownType(id(2), body as never) }));
    await mount(t, `/o/${t.org}/settings/issue-types`, 'de');
    const rows = await screen.findAllByTestId('workconfig.types.list.item');
    await choose(rows[0]!, 'workconfig.type.menu', 'workconfig.type.edit');
    let dialog = await screen.findByTestId('workconfig.type.dialog');
    expect(dialog).toHaveAccessibleName('Feature bearbeiten');
    expect(within(dialog).getByTestId('workconfig.type.level-fixed')).toHaveTextContent('Standard-Ebene');
    // nothing changed: nothing is sent
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    await waitFor(() => expect(screen.queryByTestId('workconfig.type.dialog')).toBeNull());
    expect(t.client.calls.filter((call) => call.method === 'PUT' || call.method === 'POST')).toHaveLength(0);
    // the type whose name is locked: a new colour is stored and the name kept while the field stays empty
    await choose(
      screen.getAllByTestId('workconfig.types.list.item')[1]!,
      'workconfig.type.menu',
      'workconfig.type.edit',
    );
    dialog = await screen.findByTestId('workconfig.type.dialog');
    expect(within(dialog).getByTestId('workconfig.type.name-field')).toHaveAttribute(
      'placeholder',
      'Name hier nicht lesbar',
    );
    fireEvent.change(within(dialog).getByTestId('workconfig.type.color'), { target: { value: 'red' } });
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    await waitFor(() => expect(screen.queryByTestId('workconfig.type.dialog')).toBeNull());
    expect(t.client.of(`PUT /v1/orgs/${t.org}/issue-types/${id(2)}`)[0]!.body).toEqual({
      level: 'epic',
      icon: 'feature',
      color: 'red',
    });
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    expect(screen.getByTestId('workconfig.types.notice')).toHaveTextContent('Name hier nicht lesbar ist gespeichert.');
    // a new name of the first type is sent alone
    await choose(
      screen.getAllByTestId('workconfig.types.list.item')[0]!,
      'workconfig.type.menu',
      'workconfig.type.edit',
    );
    dialog = await screen.findByTestId('workconfig.type.dialog');
    fireEvent.change(within(dialog).getByTestId('workconfig.type.name-field'), { target: { value: 'Big feature' } });
    fireEvent.click(within(dialog).getByTestId('workconfig.type.save'));
    await waitFor(() => expect(screen.queryByTestId('workconfig.type.dialog')).toBeNull());
    expect(t.client.of(`PUT /v1/orgs/${t.org}/issue-types/${id(1)}`)).toHaveLength(0);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('archives a type from the landing page with the focus on what happened, and restores it from the full list', async () => {
    const t = await world();
    let archived = false;
    types(t, () => [ownType(id(1), { archived_at: archived ? AT : null })]);
    name(t, TYPE_KIND, [[id(1), 'Feature']]);
    t.client.on(`POST /v1/orgs/${t.org}/issue-types/${id(1)}/archive`, () => {
      archived = true;
      return { type: ownType(id(1), { archived_at: AT }) };
    });
    t.client.on(`POST /v1/orgs/${t.org}/issue-types/${id(1)}/unarchive`, () => {
      archived = false;
      return { type: ownType(id(1)) };
    });
    await mount(t, `/o/${t.org}/settings/issue-types`);
    await choose(
      await screen.findByTestId('workconfig.types.list.item'),
      'workconfig.type.menu',
      'workconfig.type.archive',
    );
    const notice = await screen.findByTestId('workconfig.types.notice');
    expect(notice).toHaveTextContent('Feature is archived. Tasks that hold it keep it.');
    await waitFor(() => expect(screen.queryByTestId('workconfig.types.list.item')).toBeNull());
    // the row went with its menu: the focus is on what happened, never on the page's body
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('workconfig.types.notice')));
    expect(screen.getByTestId('workconfig.types.overview.remainder')).toHaveTextContent('(1)');
    cleanup();
    await mount(t, `/o/${t.org}/settings/issue-types/all`);
    await choose(await screen.findByTestId('workconfig.types.item'), 'workconfig.type.menu', 'workconfig.type.restore');
    expect(await screen.findByTestId('workconfig.types.notice')).toHaveTextContent('Feature is live again.');
    await waitFor(() => expect(screen.queryByTestId('workconfig.type.archived')).toBeNull());
  });

  it('says a refused archive as an alert', async () => {
    const t = await world();
    types(t, () => [ownType(id(1))]);
    t.client.on(`POST /v1/orgs/${t.org}/issue-types/${id(1)}/archive`, () => {
      throw new HubError('forbidden', 403);
    });
    await mount(t, `/o/${t.org}/settings/issue-types`);
    await choose(
      await screen.findByTestId('workconfig.types.list.item'),
      'workconfig.type.menu',
      'workconfig.type.archive',
    );
    const notice = await screen.findByTestId('workconfig.types.notice');
    expect(notice).toHaveAttribute('role', 'alert');
    expect(notice).toHaveTextContent('Type without a name could not be changed');
  });

  it('shows a member the types without a way to change them', async () => {
    const t = await world({ member: true });
    types(t, () => [ownType(id(1))]);
    await mount(t, `/o/${t.org}/settings/issue-types`);
    expect(await screen.findByTestId('workconfig.types.readonly')).toBeInTheDocument();
    expect(explained('workconfig.types.info')).toContain('A task has one of these types.');
    expect(screen.getByTestId('workconfig.types.built-in')).toHaveTextContent('cannot be changed');
    expect(screen.queryByTestId('workconfig.types.new')).toBeNull();
    expect(screen.queryByTestId('workconfig.type.menu')).toBeNull();
    cleanup();
    types(t, () => []);
    await mount(t, `/o/${t.org}/settings/issue-types`);
    expect(await screen.findByTestId('workconfig.types.empty')).toHaveTextContent('has no own type yet.');
    cleanup();
    await mount(t, `/o/${t.org}/settings/issue-types/all`);
    expect(await screen.findByTestId('workconfig.types.empty')).toBeInTheDocument();
  });

  it('says a failed read with Reload, keeps the rows above a failed re-read, and reads nothing for a stranger', async () => {
    const t = await world();
    let fail = true;
    types(t, () => {
      if (fail) throw new HubError('unavailable', 503);
      return [ownType(id(1))];
    });
    await mount(t, `/o/${t.org}/settings/issue-types`);
    expect(await screen.findByTestId('workconfig.types.read.failed')).toHaveTextContent('could not be read');
    fail = false;
    fireEvent.click(screen.getByTestId('workconfig.types.read.reload'));
    expect(await screen.findByTestId('workconfig.types.list.item')).toBeInTheDocument();
    // a failed re-read after an archive keeps the rows and says so above them
    fail = true;
    t.client.on(`POST /v1/orgs/${t.org}/issue-types/${id(1)}/archive`, () => ({
      type: ownType(id(1), { archived_at: AT }),
    }));
    await choose(screen.getByTestId('workconfig.types.list.item'), 'workconfig.type.menu', 'workconfig.type.archive');
    expect(await screen.findByTestId('workconfig.types.stale.failed')).toBeInTheDocument();
    expect(screen.getByTestId('workconfig.types.list.item')).toBeInTheDocument();
    cleanup();
    // the full list says a failed first read in its place
    await mount(t, `/o/${t.org}/settings/issue-types/all`);
    expect(await screen.findByTestId('workconfig.types.read.failed')).toBeInTheDocument();
    cleanup();
    // a reader whose verified log gives no right on the organization's scope
    t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-00000000beef' }));
    const before = t.client.calls.length;
    await mount(t, `/o/${t.org}/settings/issue-types`);
    expect(await screen.findByTestId('workconfig.types.not-open')).toBeInTheDocument();
    cleanup();
    await mount(t, `/o/${t.org}/settings/issue-types/all`);
    expect(await screen.findByTestId('workconfig.types.not-open')).toBeInTheDocument();
    expect(t.client.calls.length).toBe(before);
  });
});

describe('the resolutions', () => {
  function resolutions(t: World, rows: () => unknown[]) {
    t.client.on(`GET /v1/orgs/${t.org}/resolutions`, () => ({ resolutions: rows() }));
  }

  it('lists the live resolutions in the hub order with their places, the archived ones behind a link', async () => {
    const t = await world();
    const rows = [...Array.from({ length: 11 }, (_, index) => resolution(id(index), index)), resolution(id(30), 2, AT)];
    resolutions(t, () => rows);
    name(t, RESOLUTION_KIND, [
      [id(0), 'Fixed'],
      [id(1), 'Won’t do'],
      [id(30), 'Duplicate'],
    ]);
    await mount(t, `/o/${t.org}/settings/resolutions`);
    const items = await screen.findAllByTestId('workconfig.resolutions.list.item');
    expect(items).toHaveLength(10);
    expect(items[0]).toHaveTextContent('1Fixed');
    expect(items[1]).toHaveTextContent('2Won’t do');
    expect(items[2]).toHaveTextContent('3Resolution without a name');
    // the rows' menus opt in to opening above where below they would be covered (`flipUp`)
    for (const item of items) {
      expect(within(item).getByTestId('workconfig.resolution.menu')).toHaveAttribute('data-flips-up', 'true');
    }
    expect(screen.getByTestId('workconfig.resolutions.built-in')).toHaveTextContent('The built-in resolution "Done"');
    expect(explained('workconfig.resolutions.info')).toContain('A task takes a resolution when it is done');
    expect(screen.getByTestId('workconfig.resolutions.overview.show-all')).toHaveTextContent('Show all 11');
    expect(screen.getByTestId('workconfig.resolutions.overview.remainder')).toHaveTextContent('(1)');
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)[0]!.target).toContain('kinds=resolution.profile');
    cleanup();
    await mount(t, `/o/${t.org}/settings/resolutions/all`);
    const all = await screen.findAllByTestId('workconfig.resolutions.item');
    expect(all).toHaveLength(12);
    // the archived one after the live ones, without a place
    expect(within(all.at(-1)!).getByTestId('workconfig.resolution.archived')).toBeInTheDocument();
    expect(all.at(-1)).toHaveTextContent('Duplicate');
  });

  it('adds a resolution after every stored one; a name that failed is stored alone when saved again', async () => {
    const t = await world();
    const rows: unknown[] = [resolution(id(1), 4, AT)];
    resolutions(t, () => rows);
    prefixed(t, 'PUT', `/v1/orgs/${t.org}/resolutions/`, (body, target) => {
      rows.push(resolution(last(target), body.position as number));
      return { resolution: resolution(last(target), body.position as number) };
    });
    let fail = true;
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on('POST /v1/events', async () => {
      await held;
      if (fail) throw new HubError('unavailable', 503);
      return { results: [{ scope_id: t.org, scope_seq: 9001 }] };
    });
    await mount(t, `/o/${t.org}/settings/resolutions`);
    expect(await screen.findByTestId('workconfig.resolutions.empty')).toHaveTextContent('"New resolution"');
    fireEvent.click(screen.getByTestId('workconfig.resolutions.new'));
    const dialog = await screen.findByTestId('workconfig.resolution.dialog');
    expect(dialog).toHaveAccessibleName('New resolution');
    fireEvent.click(within(dialog).getByTestId('workconfig.resolution.save'));
    expect(await within(dialog).findByTestId('workconfig.resolution.invalid')).toBeInTheDocument();
    fireEvent.change(within(dialog).getByTestId('workconfig.resolution.name-field'), { target: { value: 'Fixed' } });
    fireEvent.submit(within(dialog).getByTestId('workconfig.resolution.form'));
    expect(await within(dialog).findByTestId('workconfig.resolution.saving')).toBeInTheDocument();
    fireEvent.submit(within(dialog).getByTestId('workconfig.resolution.form'));
    release();
    expect(await within(dialog).findByTestId('workconfig.resolution.failed')).toHaveTextContent(
      'The resolution is saved, but its name could not be stored',
    );
    fail = false;
    fireEvent.click(within(dialog).getByTestId('workconfig.resolution.save'));
    await waitFor(() => expect(screen.queryByTestId('workconfig.resolution.dialog')).toBeNull());
    const puts = t.client.calls.filter((call) => call.method === 'PUT');
    expect(puts.map((call) => call.body)).toEqual([{ position: 5 }]);
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
    expect(screen.getByTestId('workconfig.resolutions.notice')).toHaveTextContent('Fixed is saved.');
  });

  it('reads the page again when a dialog that stored a row is cancelled', async () => {
    const t = await world();
    const rows: unknown[] = [];
    resolutions(t, () => rows);
    prefixed(t, 'PUT', `/v1/orgs/${t.org}/resolutions/`, (body, target) => {
      rows.push(resolution(last(target), body.position as number));
      return { resolution: resolution(last(target), body.position as number) };
    });
    t.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    await mount(t, `/o/${t.org}/settings/resolutions`);
    fireEvent.click(await screen.findByTestId('workconfig.resolutions.new'));
    let dialog = await screen.findByTestId('workconfig.resolution.dialog');
    // a dialog that wrote nothing closes without a read
    fireEvent.click(within(dialog).getByTestId('workconfig.resolution.cancel'));
    const reads = () => t.client.of(`GET /v1/orgs/${t.org}/resolutions`).length;
    const before = reads();
    fireEvent.click(screen.getByTestId('workconfig.resolutions.new'));
    fireEvent.keyDown(await screen.findByTestId('workconfig.resolution.dialog'), { key: 'Escape' });
    expect(screen.queryByTestId('workconfig.resolution.dialog')).toBeNull();
    expect(reads()).toBe(before);
    fireEvent.click(screen.getByTestId('workconfig.resolutions.new'));
    dialog = await screen.findByTestId('workconfig.resolution.dialog');
    fireEvent.change(within(dialog).getByTestId('workconfig.resolution.name-field'), { target: { value: 'Fixed' } });
    fireEvent.click(within(dialog).getByTestId('workconfig.resolution.save'));
    expect(await within(dialog).findByTestId('workconfig.resolution.failed')).toBeInTheDocument();
    expect(reads()).toBe(before);
    // the row is stored, its name is not: Cancel reads the page again, and the row is there to be named
    fireEvent.click(within(dialog).getByTestId('workconfig.resolution.cancel'));
    expect(screen.queryByTestId('workconfig.resolution.dialog')).toBeNull();
    await waitFor(() => expect(reads()).toBe(before + 1));
    const item = await screen.findByTestId('workconfig.resolutions.list.item');
    expect(within(item).getByTestId('workconfig.resolution.name')).toHaveTextContent('Resolution without a name');
  });

  it('says that a name this browser cannot open cannot be replaced by a rename', async () => {
    const t = await world();
    resolutions(t, () => [resolution(id(1), 0)]);
    lockedName(t, RESOLUTION_KIND, id(1));
    await mount(t, `/o/${t.org}/settings/resolutions`);
    await choose(
      await screen.findByTestId('workconfig.resolutions.list.item'),
      'workconfig.resolution.menu',
      'workconfig.resolution.rename',
    );
    const dialog = await screen.findByTestId('workconfig.resolution.dialog');
    fireEvent.change(within(dialog).getByTestId('workconfig.resolution.name-field'), { target: { value: 'Fixed' } });
    fireEvent.click(within(dialog).getByTestId('workconfig.resolution.save'));
    const failed = await within(dialog).findByTestId('workconfig.resolution.failed');
    expect(failed).toHaveAttribute('data-code', 'locked');
    expect(failed).toHaveTextContent('The name cannot be read in this browser, so it cannot be replaced here.');
    expect(failed).not.toHaveTextContent('Unexpected error');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('says a refused new resolution, and a refused rename in its own words', async () => {
    const t = await world();
    resolutions(t, () => [resolution(id(1), 0)]);
    name(t, RESOLUTION_KIND, [[id(1), 'Fixed']]);
    prefixed(t, 'PUT', `/v1/orgs/${t.org}/resolutions/`, () => {
      throw new HubError('quota_exceeded', 413);
    });
    await mount(t, `/o/${t.org}/settings/resolutions`);
    fireEvent.click(await screen.findByTestId('workconfig.resolutions.new'));
    let dialog = await screen.findByTestId('workconfig.resolution.dialog');
    fireEvent.change(within(dialog).getByTestId('workconfig.resolution.name-field'), { target: { value: 'Moved' } });
    fireEvent.click(within(dialog).getByTestId('workconfig.resolution.save'));
    expect(await within(dialog).findByTestId('workconfig.resolution.failed')).toHaveTextContent(
      'The resolution could not be saved',
    );
    fireEvent.click(within(dialog).getByTestId('workconfig.resolution.cancel'));
    // a rename writes only the name: its refusal is the plain one
    t.client.on('POST /v1/events', () => {
      throw new HubError('forbidden', 403);
    });
    await choose(
      screen.getByTestId('workconfig.resolutions.list.item'),
      'workconfig.resolution.menu',
      'workconfig.resolution.rename',
    );
    dialog = await screen.findByTestId('workconfig.resolution.dialog');
    expect(dialog).toHaveAccessibleName('Rename Fixed');
    expect(within(dialog).getByTestId('workconfig.resolution.name-field')).toHaveValue('Fixed');
    fireEvent.change(within(dialog).getByTestId('workconfig.resolution.name-field'), {
      target: { value: 'Done well' },
    });
    fireEvent.click(within(dialog).getByTestId('workconfig.resolution.save'));
    expect(await within(dialog).findByTestId('workconfig.resolution.failed')).toHaveTextContent(
      'The resolution could not be saved',
    );
  });

  /** Three resolutions whose positions follow the writes, and a re-read that waits while `held` is set. */
  function heldOrder(t: World) {
    let rows = [resolution(id(1), 0), resolution(id(2), 1), resolution(id(3), 2)];
    let gate: Promise<void> | null = null;
    let open = () => {};
    t.client.on(`GET /v1/orgs/${t.org}/resolutions`, async () => {
      if (gate !== null) await gate;
      return { resolutions: rows };
    });
    name(t, RESOLUTION_KIND, [
      [id(1), 'Fixed'],
      [id(2), 'Duplicate'],
      [id(3), 'Obsolete'],
    ]);
    for (const index of [1, 2, 3]) {
      t.client.on(`PUT /v1/orgs/${t.org}/resolutions/${id(index)}`, (body) => {
        rows = rows.map((row) =>
          row.resolution_id === id(index) ? { ...row, position: (body as { position: number }).position } : row,
        );
        rows.sort((a, b) => a.position - b.position);
        return { resolution: rows.find((row) => row.resolution_id === id(index)) };
      });
    }
    return {
      hold: () => {
        gate = new Promise<void>((resolve) => {
          open = resolve;
        });
      },
      release: () => {
        gate = null;
        open();
      },
    };
  }

  it('offers no move or archive until the re-read after a move answered', async () => {
    const t = await world();
    const order = heldOrder(t);
    await mount(t, `/o/${t.org}/settings/resolutions`);
    let items = await screen.findAllByTestId('workconfig.resolutions.list.item');
    order.hold();
    await choose(items[0]!, 'workconfig.resolution.menu', 'workconfig.resolution.down');
    expect(await screen.findByTestId('workconfig.resolutions.notice')).toHaveTextContent('Fixed is now at place 2.');
    // the re-read has not answered: the rows are the old read, so nothing that is computed from them is offered
    items = screen.getAllByTestId('workconfig.resolutions.list.item');
    fireEvent.click(within(items[1]!).getByTestId('workconfig.resolution.menu.more'));
    for (const action of ['up', 'down', 'archive']) {
      expect(within(items[1]!).getByTestId(`workconfig.resolution.${action}`)).toBeDisabled();
    }
    fireEvent.keyDown(within(items[1]!).getByTestId('workconfig.resolution.menu.menu'), { key: 'Escape' });
    const puts = () => t.client.calls.filter((call) => call.method === 'PUT').length;
    const written = puts();
    order.release();
    await waitFor(() =>
      expect(screen.getAllByTestId('workconfig.resolution.name').map((node) => node.textContent)).toEqual([
        'Duplicate',
        'Fixed',
        'Obsolete',
      ]),
    );
    // read again: the moves are offered from the order the hub holds
    items = screen.getAllByTestId('workconfig.resolutions.list.item');
    fireEvent.click(within(items[1]!).getByTestId('workconfig.resolution.menu.more'));
    expect(within(items[1]!).getByTestId('workconfig.resolution.down')).toBeEnabled();
    fireEvent.click(within(items[1]!).getByTestId('workconfig.resolution.down'));
    await waitFor(() =>
      expect(screen.getByTestId('workconfig.resolutions.notice')).toHaveTextContent('Fixed is now at place 3.'),
    );
    expect(puts()).toBeGreaterThan(written);
  });

  it('never takes the focus after its re-read answered while the person had moved it elsewhere', async () => {
    const t = await world();
    const order = heldOrder(t);
    await mount(t, `/o/${t.org}/settings/resolutions`);
    const items = await screen.findAllByTestId('workconfig.resolutions.list.item');
    order.hold();
    await choose(items[0]!, 'workconfig.resolution.menu', 'workconfig.resolution.down');
    const notice = await screen.findByTestId('workconfig.resolutions.notice');
    // the person moves the focus elsewhere before the page has read the new order
    const elsewhere = screen.getByTestId('workconfig.resolutions.new');
    elsewhere.focus();
    order.release();
    await waitFor(() => expect(screen.getAllByTestId('workconfig.resolution.name')[0]).toHaveTextContent('Duplicate'));
    expect(elsewhere).toHaveFocus();
    // later the focus leaves that control, and a render of the page follows (a name arrives): the line stays unfocused
    elsewhere.blur();
    await act(async () => {
      name(t, RESOLUTION_KIND, [[id(9), 'Later']], 500);
    });
    expect(document.activeElement).toBe(document.body);
    expect(screen.getByTestId('workconfig.resolutions.notice')).not.toHaveFocus();
    expect(notice).not.toHaveFocus();
  });

  it('moves a resolution up and down with the writes of the new order, and says a move that failed', async () => {
    const t = await world();
    let rows = [resolution(id(1), 0), resolution(id(2), 0), resolution(id(3), 0)];
    resolutions(t, () => rows);
    name(t, RESOLUTION_KIND, [
      [id(1), 'Fixed'],
      [id(2), 'Duplicate'],
      [id(3), 'Obsolete'],
    ]);
    const put = (ref: string) => (body: unknown) => {
      rows = rows.map((row) =>
        row.resolution_id === ref ? { ...row, position: (body as { position: number }).position } : row,
      );
      rows.sort((a, b) => a.position - b.position || (a.resolution_id < b.resolution_id ? -1 : 1));
      return { resolution: rows.find((row) => row.resolution_id === ref) };
    };
    for (const index of [1, 2, 3]) t.client.on(`PUT /v1/orgs/${t.org}/resolutions/${id(index)}`, put(id(index)));
    await mount(t, `/o/${t.org}/settings/resolutions`);
    const items = await screen.findAllByTestId('workconfig.resolutions.list.item');
    // the first one cannot move up, the last one not down
    fireEvent.click(within(items[0]!).getByTestId('workconfig.resolution.menu.more'));
    expect(within(items[0]!).getByTestId('workconfig.resolution.up')).toBeDisabled();
    fireEvent.click(within(items[0]!).getByTestId('workconfig.resolution.down'));
    expect(await screen.findByTestId('workconfig.resolutions.notice')).toHaveTextContent('Fixed is now at place 2.');
    await waitFor(() =>
      expect(screen.getAllByTestId('workconfig.resolution.name').map((node) => node.textContent)).toEqual([
        'Duplicate',
        'Fixed',
        'Obsolete',
      ]),
    );
    expect(
      t.client.calls.filter((call) => call.method === 'PUT').map((call) => [last(call.target), call.body]),
    ).toEqual([
      [id(1), { position: 1 }],
      [id(3), { position: 2 }],
    ]);
    const third = screen.getAllByTestId('workconfig.resolutions.list.item')[2]!;
    fireEvent.click(within(third).getByTestId('workconfig.resolution.menu.more'));
    expect(within(third).getByTestId('workconfig.resolution.down')).toBeDisabled();
    fireEvent.click(within(third).getByTestId('workconfig.resolution.up'));
    await waitFor(() =>
      expect(screen.getByTestId('workconfig.resolutions.notice')).toHaveTextContent('Obsolete is now at place 2.'),
    );
    // a write the hub refuses: the order it then holds is read and shown, and the page says so
    t.client.on(`PUT /v1/orgs/${t.org}/resolutions/${id(2)}`, () => {
      throw new HubError('unavailable', 503);
    });
    await waitFor(() => expect(screen.getAllByTestId('workconfig.resolution.name')[0]).toHaveTextContent('Duplicate'));
    await choose(
      screen.getAllByTestId('workconfig.resolutions.list.item')[0]!,
      'workconfig.resolution.menu',
      'workconfig.resolution.down',
    );
    // a new notice is a new line (its key), so a screen reader hears it
    await waitFor(() =>
      expect(screen.getByTestId('workconfig.resolutions.notice')).toHaveTextContent(
        'The order could not be saved completely',
      ),
    );
    expect(screen.getByTestId('workconfig.resolutions.notice')).toHaveAttribute('role', 'alert');
  });

  it('archives a resolution, restores it from the full list, and offers no new one at the live bound', async () => {
    const t = await world();
    let archived = false;
    resolutions(t, () => [
      resolution(id(1), 0, archived ? AT : null),
      ...Array.from({ length: 19 }, (_, index) => resolution(id(10 + index), index + 1)),
    ]);
    name(t, RESOLUTION_KIND, [[id(1), 'Fixed']]);
    t.client.on(`POST /v1/orgs/${t.org}/resolutions/${id(1)}/archive`, () => {
      archived = true;
      return { resolution: resolution(id(1), 0, AT) };
    });
    t.client.on(`POST /v1/orgs/${t.org}/resolutions/${id(1)}/unarchive`, () => {
      throw new HubError('quota_exceeded', 413);
    });
    await mount(t, `/o/${t.org}/settings/resolutions`);
    expect(await screen.findByTestId('workconfig.resolutions.full')).toHaveTextContent('20 live resolutions');
    expect(screen.queryByTestId('workconfig.resolutions.new')).toBeNull();
    await choose(
      screen.getAllByTestId('workconfig.resolutions.list.item')[0]!,
      'workconfig.resolution.menu',
      'workconfig.resolution.archive',
    );
    expect(await screen.findByTestId('workconfig.resolutions.notice')).toHaveTextContent('Fixed is archived.');
    await waitFor(() => expect(screen.queryByTestId('workconfig.resolutions.full')).toBeNull());
    cleanup();
    await mount(t, `/o/${t.org}/settings/resolutions/all`);
    const archivedRow = (await screen.findAllByTestId('workconfig.resolutions.item')).at(-1)!;
    await choose(archivedRow, 'workconfig.resolution.menu', 'workconfig.resolution.restore');
    expect(await screen.findByTestId('workconfig.resolutions.notice')).toHaveTextContent('Fixed could not be changed');
    // a restore that works
    t.client.on(`POST /v1/orgs/${t.org}/resolutions/${id(1)}/unarchive`, () => {
      archived = false;
      return { resolution: resolution(id(1), 0) };
    });
    await choose(
      (await screen.findAllByTestId('workconfig.resolutions.item')).at(-1)!,
      'workconfig.resolution.menu',
      'workconfig.resolution.restore',
    );
    await waitFor(() =>
      expect(screen.getByTestId('workconfig.resolutions.notice')).toHaveTextContent('Fixed is live again.'),
    );
  });

  it('shows a member the resolutions read only; a failed read, the empty full list and a stranger', async () => {
    const t = await world({ member: true });
    let fail = false;
    let rows: unknown[] = [resolution(id(1), 0)];
    resolutions(t, () => {
      if (fail) throw new HubError('unavailable', 503);
      return rows;
    });
    await mount(t, `/o/${t.org}/settings/resolutions`);
    expect(await screen.findByTestId('workconfig.resolutions.list.item')).toBeInTheDocument();
    expect(screen.queryByTestId('workconfig.resolution.menu')).toBeNull();
    cleanup();
    rows = [];
    await mount(t, `/o/${t.org}/settings/resolutions`);
    expect(await screen.findByTestId('workconfig.resolutions.empty')).toHaveTextContent('has no own resolution yet.');
    expect(screen.getByTestId('workconfig.resolutions.readonly')).toBeInTheDocument();
    expect(screen.queryByTestId('workconfig.resolutions.new')).toBeNull();
    cleanup();
    await mount(t, `/o/${t.org}/settings/resolutions/all`);
    expect(await screen.findByTestId('workconfig.resolutions.empty')).toBeInTheDocument();
    cleanup();
    fail = true;
    await mount(t, `/o/${t.org}/settings/resolutions`);
    expect(await screen.findByTestId('workconfig.resolutions.read.failed')).toBeInTheDocument();
    cleanup();
    await mount(t, `/o/${t.org}/settings/resolutions/all`);
    expect(await screen.findByTestId('workconfig.resolutions.read.failed')).toBeInTheDocument();
    cleanup();
    t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-00000000beef' }));
    await mount(t, `/o/${t.org}/settings/resolutions`);
    expect(await screen.findByTestId('workconfig.resolutions.not-open')).toBeInTheDocument();
    cleanup();
    await mount(t, `/o/${t.org}/settings/resolutions/all`);
    expect(await screen.findByTestId('workconfig.resolutions.not-open')).toBeInTheDocument();
  });
});
