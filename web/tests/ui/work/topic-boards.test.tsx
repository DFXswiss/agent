// U-WEB-topic-boards-section (ADR-906 sections 3, 4 and 10; WM-19d): the section "Boards" of a topic's settings - the
// computed default board shown to a member without actions, a board added with its name, a board's mode, swimlanes and
// unit changed with the version the section read, a Scrum board kept from becoming Kanban, its columns renamed, limited
// and given their statuses, its quick filters checked and saved, a board that changed meanwhile said calmly with a way to
// read it again, and a failed read said in the section while the rest of the page stays.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, Outlet, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import type { AppSession } from '../../../src/core/account/session';
import { openEvent } from '../../../src/core/crypto/event';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { createI18n, type Locale } from '../../../src/core/i18n';
import de from '../../../src/core/i18n/lazy/topicconfig.de.json';
import en from '../../../src/core/i18n/lazy/topicconfig.en.json';
import { epochKey, ORG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { dropEvents } from '../../../src/core/store/slices/events';
import { setActiveOrg } from '../../../src/core/store/slices/session';
import { BOARD_KIND, WORKFLOW_KIND } from '../../../src/core/work/names';
import { I18nProvider } from '../../../src/ui/i18n';
import { TopicSettingsScreen } from '../../../src/ui/screens/topic-settings/TopicSettingsScreen';
import { topicViews } from '../../../src/ui/screens/topic-settings/topic-views';
import type { TopicViewContext } from '../../../src/ui/screens/topics/context';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { viewFeature } from '../../../src/ui/work/topicViews';
import { WORK_MANAGEMENT } from '../../../src/core/work/features';
import { putSealed, sealed, setSwitch } from '../../core/work/fixtures';
import { taskWorld, type TaskWorld } from '../../core/tasks/world';
import { appStandIn } from '../app-stand-in';
import { explained } from '../explained';

afterEach(cleanup);

type World = TaskWorld & { readonly app: AppSession };

const TOPIC = '0190f000-0000-7000-8000-0000000c0001';
const FLOW = '0190f000-0000-7000-8000-0000000d0001';
const BOARD = '0190f000-0000-7000-8000-0000000e0001';
const COL_A = '0190f000-0000-7000-8000-0000000e0101';
const COL_B = '0190f000-0000-7000-8000-0000000e0102';
const STATUS = '0190f000-0000-7000-8000-0000000f0101';
const FILTER = '0190f000-0000-7000-8000-0000000e0201';
const USER = '0190f000-0000-7000-8000-0000000000aa';
const AT = '2026-12-24T08:00:00.000Z';

async function world(options: { member?: boolean } = {}): Promise<World> {
  const t = await taskWorld({ member: options.member === true });
  setSwitch(t.store, true);
  setActiveOrg(t.store, t.org);
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on('POST /v1/events', () => ({
    results: [{ scope_id: t.org, scope_seq: 9000 + t.client.of('POST /v1/events').length }],
  }));
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/work`, () => ({
    topic: { topic_id: TOPIC, workflow_id: null, keys: null },
  }));
  t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({ built_in: [], types: [], icons: [], colors: [] }));
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => ({
    topic: { topic_id: TOPIC, listed: false, types: [], offered: 0, hidden: 0 },
  }));
  return { ...t, app: appStandIn({ store: t.store, tasks: t.context }) };
}

const column = (id: string, statuses: string[], extra: Record<string, unknown> = {}) => ({
  column_id: id,
  statuses,
  wip_max: null,
  archived_at: null,
  ...extra,
});

function board(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    board_id: BOARD,
    topic_id: TOPIC,
    computed: false,
    mode: 'kanban',
    swimlane: 'none',
    estimate_unit: 'tasks',
    position: 0,
    version: 3,
    created_by: USER,
    created_at: AT,
    updated_by: USER,
    updated_at: AT,
    archived_at: null,
    columns: [column(COL_A, ['todo']), column(COL_B, [STATUS, 'inProgress'], { wip_max: 4 })],
    unmapped: ['completed'],
    ...extra,
  };
}

const computed = () => ({
  ...board({ board_id: `default-${TOPIC}`, computed: true, version: 0, created_by: null, created_at: null }),
  updated_by: null,
  updated_at: null,
  columns: ['todo', STATUS, 'completed'].map((key) => column(key, [key])),
  unmapped: [],
});

/** The hub's boards of the topic: the answer of its list, changed by every `PUT` it accepts. */
function boards(t: World, first: Record<string, unknown>[], live = 1) {
  const state = { boards: first, live };
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => ({
    boards: state.boards,
    live: state.live,
    archived: 0,
  }));
  return state;
}

function puts(t: World, state: { boards: Record<string, unknown>[]; live: number }, id: string) {
  t.client.on(`PUT /v1/orgs/${t.org}/boards/${id}`, (body) => {
    const sent = body as Record<string, unknown>;
    const stored = board({
      board_id: id,
      version: (sent.expected_version as number) + 1,
      mode: sent.mode,
      swimlane: sent.swimlane,
      estimate_unit: sent.estimate_unit,
      columns: (
        sent.columns as { column_id: string; statuses: string[]; wip_max: number | null; archived?: true }[]
      ).map((item) =>
        column(item.column_id, item.statuses, { wip_max: item.wip_max, archived_at: item.archived ? AT : null }),
      ),
      unmapped: [],
    });
    state.boards = [stored];
    state.live = 1;
    return { board: stored };
  });
}

/** The body of the `index`th event the page sent, opened with the organization's key. */
async function opened(t: World, index: number): Promise<unknown> {
  const event = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!.event;
  const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
  return JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
}

const PROFILE = {
  name: 'Team',
  columns: { [COL_A]: 'Open' },
  quick_filters: [{ id: FILTER, name: 'Mine', query: 'assignee = currentUser()', pinned: true }],
};

const CONTEXT = (org: string): TopicViewContext => ({ org, topic: TOPIC, name: 'Payments', prefix: null });

function mount(t: World, locale: Locale = 'en') {
  const router = createMemoryRouter(
    [
      {
        path: '/o/:org/topics/:topic',
        element: <Outlet context={CONTEXT(t.org)} />,
        children: [{ path: 'settings', element: <TopicSettingsScreen /> }],
      },
    ],
    { initialEntries: [`/o/${t.org}/topics/${TOPIC}/settings`] },
  );
  render(
    <I18nProvider value={createI18n(locale)}>
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <RouterProvider router={router} />
      </AppEnvProvider>
    </I18nProvider>,
  );
}

const listed = () => screen.findAllByTestId('topicconfig.board');

async function choose(item: string) {
  const row = (await listed())[0]!;
  fireEvent.click(within(row).getByTestId('topicconfig.board.menu.more'));
  fireEvent.click(await within(row).findByTestId(item));
}

describe('the boards of a topic in its settings', () => {
  it('shows a member the computed default board without actions', async () => {
    const t = await world({ member: true });
    boards(t, [computed()], 0);
    mount(t);
    const [row] = await listed();
    expect(within(row!).getByTestId('topicconfig.board.name')).toHaveTextContent('Default board');
    expect(within(row!).getByTestId('topicconfig.board.words')).toHaveTextContent(
      'Kanban, counts in tasks, swimlanes: none',
    );
    expect(screen.getByTestId('topicconfig.boards.intro')).toHaveTextContent('no board of its own yet');
    // the (i) of the heading says what the default board is; what only an admin does is not said to a member
    expect(explained('topicconfig.boards.info')).toContain('the default board with one column per status');
    expect(screen.queryByTestId('topicconfig.boards.elsewhere')).toBeNull();
    expect(screen.queryByTestId('topicconfig.board.menu')).toBeNull();
    expect(screen.queryByTestId('topicconfig.boards.add')).toBeNull();
  });

  it('adds a board from the statuses of the default board, then seals its name', async () => {
    const t = await world();
    const state = boards(t, [computed()], 0);
    // the hub stores the board under the ID the client chose, which the test learns from the path of the PUT
    let created = '';
    const request = t.client.request.bind(t.client);
    t.client.request = (async (method: string, target: string, options?: { body?: unknown }) => {
      const prefix = `/v1/orgs/${t.org}/boards/`;
      if (method === 'PUT' && target.startsWith(prefix) && created === '') {
        created = target.slice(prefix.length);
        puts(t, state, created);
      }
      return request(method, target, options);
    }) as typeof t.client.request;
    mount(t);
    await listed();
    fireEvent.click(screen.getByTestId('topicconfig.boards.add'));
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    expect(explained('topicconfig.board.start')).toContain('one column per status of the topic');
    expect(within(dialog).queryByTestId('topicconfig.board.scrum')).toBeNull();
    // a new board is named
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(within(dialog).getByTestId('topicconfig.board.name-field')).toHaveAttribute('aria-invalid', 'true');
    expect(within(dialog).getByTestId('topicconfig.board.name-field')).toHaveAccessibleDescription(
      'Enter a name of up to 60 characters on one line.',
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.name-field'), { target: { value: ' Team ' } });
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.mode'), { target: { value: 'scrum' } });
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The board Team is added.');
    const body = t.client.of(`PUT /v1/orgs/${t.org}/boards/${created}`)[0]!.body as Record<string, unknown>;
    expect(body).toMatchObject({
      expected_version: 0,
      topic_id: TOPIC,
      mode: 'scrum',
      swimlane: 'none',
      estimate_unit: 'points',
    });
    expect((body.columns as { statuses: string[] }[]).map((item) => item.statuses)).toEqual([
      ['todo'],
      [STATUS],
      ['completed'],
    ]);
    expect(await opened(t, 0)).toEqual({ name: 'Team', columns: {}, quick_filters: [] });
    // the section reads the hub's boards again: the stored board in place of the default one (the test's ingest of the
    // sealed name is a stand-in that stores nothing)
    await waitFor(() =>
      expect(screen.getByTestId('topicconfig.board.words')).toHaveTextContent('Scrum, counts in points'),
    );
  });

  it('names a new board before its row, so no reader sees it unnamed, and finishes it after a lost answer', async () => {
    const t = await world();
    const state = boards(t, [computed()], 0);
    const prefix = `/v1/orgs/${t.org}/boards/`;
    let created = '';
    const request = t.client.request.bind(t.client);
    t.client.request = (async (method: string, target: string, options?: { body?: unknown }) => {
      if (method === 'PUT' && target.startsWith(prefix)) {
        if (created !== '') {
          // the hub holds the board already: a new board's version 0 no longer fits
          t.client.calls.push({ method, target, body: options?.body });
          throw new HubError('version_conflict', 409, { expected: 1 });
        }
        // the hub stores the board, and its answer is lost on the way
        created = target.slice(prefix.length);
        puts(t, state, created);
        await request(method, target, options);
        throw new HubError('unavailable', 503);
      }
      return request(method, target, options);
    }) as typeof t.client.request;
    mount(t);
    await listed();
    fireEvent.click(screen.getByTestId('topicconfig.boards.add'));
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.name-field'), { target: { value: 'Team' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(await within(dialog).findByTestId('topicconfig.board.failed')).toHaveAttribute('data-code', 'unavailable');
    // the sealed name went first: the row the hub stored is named from its first moment
    const order = t.client.calls.map((call) => call.method).filter((method) => method === 'POST' || method === 'PUT');
    expect(order).toEqual(['POST', 'PUT']);
    // the repeat sends the same board; the hub holds it already, so the dialog finishes without a second name
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The board Team is added.');
    expect(t.client.calls.filter((call) => call.method === 'PUT').map((call) => call.target)).toEqual([
      `${prefix}${created}`,
      `${prefix}${created}`,
    ]);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('says a board archived meanwhile and reads the section again on request', async () => {
    const t = await world();
    boards(t, [board()]);
    t.client.on(`PUT /v1/orgs/${t.org}/boards/${BOARD}`, () => {
      throw new HubError('conflict', 409, { reason: 'archived' });
    });
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    const failed = await within(dialog).findByTestId('topicconfig.board.failed');
    expect(failed).toHaveAttribute('data-code', 'board_archived');
    expect(failed).toHaveTextContent('archived meanwhile, so nothing was saved');
    fireEvent.click(within(failed).getByTestId('topicconfig.board.failed.reload'));
    await waitFor(() => expect(screen.queryByTestId('topicconfig.board.dialog')).toBeNull());
  });

  it('says the settings saved and the name not when only the name fails, and keeps the name to save again', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    let posts = 0;
    t.client.on('POST /v1/events', () => {
      posts += 1;
      if (posts === 1) throw new HubError('unavailable', 503);
      return { results: [{ scope_id: t.org, scope_seq: 9100 }] };
    });
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.name-field'), { target: { value: 'Delivery' } });
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    // the stored settings are said as saved, the name as not saved, never "could not be saved"
    const failed = await within(dialog).findByTestId('topicconfig.board.failed');
    expect(failed).toHaveTextContent("The board's settings are saved, but its name could not be saved");
    expect(failed).not.toHaveTextContent('The board could not be saved');
    // the dialog stays with the typed name, so the name can be saved again
    expect(within(dialog).getByTestId('topicconfig.board.name-field')).toHaveValue('Delivery');
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The board Delivery is saved.');
    // the repeat wrote only the name: the settings were stored once, at the version read
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
  });

  it('reads the section again when the dialog closes after its settings were stored and only the name failed', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    t.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.name-field'), { target: { value: 'Delivery' } });
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    await within(dialog).findByTestId('topicconfig.board.failed');
    const reads = t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`).length;
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.cancel'));
    await waitFor(() => expect(screen.queryByTestId('topicconfig.board.dialog')).toBeNull());
    // the stored settings are read again, so the list and the next dialog hold the hub's board and its version
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`).length).toBe(reads + 1));
    await waitFor(() => expect(screen.getByTestId('topicconfig.board.words')).toHaveTextContent('counts in points'));
  });

  it('reads the section again when the dialog closes after a change whose answer was lost', async () => {
    const t = await world();
    boards(t, [board()]);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    // the hub may store the change, and its answer is lost on the way
    t.client.on(`PUT /v1/orgs/${t.org}/boards/${BOARD}`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(await within(dialog).findByTestId('topicconfig.board.failed')).toHaveAttribute('data-code', 'unavailable');
    const reads = t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`).length;
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.cancel'));
    await waitFor(() => expect(screen.queryByTestId('topicconfig.board.dialog')).toBeNull());
    // the hub may hold the change: the section reads the boards again instead of showing the board as read before
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`).length).toBe(reads + 1));
  });

  it('keeps a name another writer gave the board since the dialog opened and the field kept', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    // another writer renames the board since the dialog opened with the name "Team"
    act(() => putSealed(t.store, t.org, [sealed(t.org, 150, BOARD_KIND, BOARD, { ...PROFILE, name: 'Team 2' })]));
    expect(within(dialog).getByTestId('topicconfig.board.name-field')).toHaveValue('Team');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    await screen.findByTestId('topicconfig.boards.notice');
    // the name field is as the dialog opened it: no name is sealed over the other writer's
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('names the board in the notice as the hub stores it, never with a name this save did not seal', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    act(() => putSealed(t.store, t.org, [sealed(t.org, 150, BOARD_KIND, BOARD, { ...PROFILE, name: 'Team 2' })]));
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    // the field still shows "Team", which this save did not seal: the notice names the stored "Team 2"
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent(/^The board Team 2 is saved\.$/);
  });

  it('says the settings saved when the name is refused as not readable after they were stored', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    // the newest profile turns out to be one this browser cannot open while the settings are stored
    const request = t.client.request.bind(t.client);
    t.client.request = (async (method: string, target: string, options?: { body?: unknown }) => {
      const answer = await request(method, target, options);
      if (method === 'PUT' && target === `/v1/orgs/${t.org}/boards/${BOARD}`) {
        const entry = sealed(t.org, 150, BOARD_KIND, BOARD, null, 'locked');
        (entry.event as { header: Record<string, unknown> }).header.ref = BOARD;
        putSealed(t.store, t.org, [entry]);
      }
      return answer;
    }) as typeof t.client.request;
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.name-field'), { target: { value: 'Delivery' } });
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    const failed = await within(dialog).findByTestId('topicconfig.board.failed');
    expect(failed).toHaveAttribute('data-code', 'locked');
    expect(failed).toHaveTextContent("The board's settings are saved, but its name could not be saved");
    expect(failed).toHaveTextContent('cannot be read in this browser');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('sends a later change of the settings at the version the hub answered after the name failed', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    t.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.name-field'), { target: { value: 'Delivery' } });
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    await within(dialog).findByTestId('topicconfig.board.failed');
    // a later change of the settings is sent, at the version of the hub's answer (3 + 1), never dropped
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.swimlane'), { target: { value: 'epic' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    await waitFor(() => expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)).toHaveLength(2));
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)[1]!.body).toMatchObject({
      expected_version: 4,
      swimlane: 'epic',
      estimate_unit: 'points',
    });
  });

  it('never says a board saved when a lost change was set back to the settings read and nothing was sent', async () => {
    const t = await world();
    boards(t, [board()]);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    // the hub stores the change, and its answer is lost on the way
    t.client.on(`PUT /v1/orgs/${t.org}/boards/${BOARD}`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(await within(dialog).findByTestId('topicconfig.board.failed')).toHaveAttribute('data-code', 'unavailable');
    // the admin sets the unit back to the one read and saves: the hub may hold "points", so nothing is said as saved
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'tasks' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    await waitFor(() =>
      expect(within(dialog).getByTestId('topicconfig.board.failed')).toHaveAttribute(
        'data-code',
        'version_conflict_unsure',
      ),
    );
    expect(screen.queryByTestId('topicconfig.boards.notice')).toBeNull();
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)).toHaveLength(1);
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.failed.reload'));
    await waitFor(() => expect(screen.queryByTestId('topicconfig.board.dialog')).toBeNull());
  });

  it('seals the name of a new board once when its first answer was lost and the hub holds it', async () => {
    const t = await world();
    const state = boards(t, [computed()], 0);
    const prefix = `/v1/orgs/${t.org}/boards/`;
    let created = '';
    const request = t.client.request.bind(t.client);
    t.client.request = (async (method: string, target: string, options?: { body?: unknown }) => {
      if (method === 'PUT' && target.startsWith(prefix) && created === '') {
        created = target.slice(prefix.length);
        puts(t, state, created);
      }
      return request(method, target, options);
    }) as typeof t.client.request;
    // the hub stores the first name, and its answer is lost on the way; the next read finds it
    let posts = 0;
    t.client.on('POST /v1/events', (body) => {
      posts += 1;
      if (posts > 1) return { results: [{ scope_id: t.org, scope_seq: 9100 + posts }] };
      const ref = (body as { events: { event: { header: { ref: string } } }[] }).events[0]!.event.header.ref;
      putSealed(t.store, t.org, [
        sealed(t.org, 200, BOARD_KIND, ref, { name: 'Team', columns: {}, quick_filters: [] }),
      ]);
      throw new HubError('unavailable', 503);
    });
    mount(t);
    await listed();
    fireEvent.click(screen.getByTestId('topicconfig.boards.add'));
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.name-field'), { target: { value: 'Team' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(await within(dialog).findByTestId('topicconfig.board.failed')).toHaveAttribute('data-code', 'unavailable');
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The board Team is added.');
    // the repeat read the name the hub holds and sealed no second one
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    expect(t.client.of(`PUT ${prefix}${created}`)).toHaveLength(1);
  });

  it('closes the settings of a board whose name it cannot read without a write when nothing changed', async () => {
    const t = await world();
    boards(t, [board()]);
    const entry = sealed(t.org, 100, BOARD_KIND, BOARD, null, 'locked');
    (entry.event as { header: Record<string, unknown> }).header.ref = BOARD;
    putSealed(t.store, t.org, [entry]);
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    await waitFor(() => expect(screen.queryByTestId('topicconfig.board.dialog')).toBeNull());
    // nothing was written, so nothing is said as saved
    expect(screen.queryByTestId('topicconfig.boards.notice')).toBeNull();
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)).toHaveLength(0);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('never says a new board added with settings changed after a lost answer that its row does not hold', async () => {
    const t = await world();
    const state = boards(t, [computed()], 0);
    const prefix = `/v1/orgs/${t.org}/boards/`;
    let created = '';
    const request = t.client.request.bind(t.client);
    t.client.request = (async (method: string, target: string, options?: { body?: unknown }) => {
      if (method === 'PUT' && target.startsWith(prefix)) {
        if (created !== '') {
          t.client.calls.push({ method, target, body: options?.body });
          throw new HubError('version_conflict', 409, { expected: 1 });
        }
        created = target.slice(prefix.length);
        puts(t, state, created);
        await request(method, target, options);
        throw new HubError('unavailable', 503);
      }
      return request(method, target, options);
    }) as typeof t.client.request;
    mount(t);
    await listed();
    fireEvent.click(screen.getByTestId('topicconfig.boards.add'));
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.name-field'), { target: { value: 'Team' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(await within(dialog).findByTestId('topicconfig.board.failed')).toHaveAttribute('data-code', 'unavailable');
    // the person changes the unit, then saves again: the hub holds the first settings, which the dialog cannot change
    // at version 0
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    await waitFor(() =>
      expect(within(dialog).getByTestId('topicconfig.board.failed')).toHaveAttribute('data-code', 'board_added_unsure'),
    );
    const failed = within(dialog).getByTestId('topicconfig.board.failed');
    expect(failed).toHaveTextContent('may not hold the settings chosen now');
    expect(screen.queryByTestId('topicconfig.boards.notice')).toBeNull();
    fireEvent.click(within(failed).getByTestId('topicconfig.board.failed.reload'));
    await waitFor(() => expect(screen.queryByTestId('topicconfig.board.dialog')).toBeNull());
  });

  it('keeps the mode, the swimlanes and the unit from changing while a save runs', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    let answer: () => void = () => undefined;
    const request = t.client.request.bind(t.client);
    t.client.request = (async (method: string, target: string, options?: { body?: unknown }) => {
      if (method === 'PUT') await new Promise<void>((resolve) => (answer = resolve));
      return request(method, target, options);
    }) as typeof t.client.request;
    puts(t, state, BOARD);
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    await within(dialog).findByTestId('topicconfig.board.saving');
    for (const choice of ['mode', 'swimlane', 'unit']) {
      expect(within(dialog).getByTestId(`topicconfig.board.${choice}`)).toBeDisabled();
    }
    answer();
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The board Team is saved.');
  });

  it('has every text of the section in English and German, the counted ones without a plural form to choose', () => {
    const keys = [
      ...['scrum', 'kanban'].map((mode) => `boards.mode.${mode}`),
      ...['none', 'assignee', 'epic', 'urgency'].map((lane) => `boards.swimlane.${lane}`),
      ...['points', 'time', 'tasks'].map((unit) => `boards.unit.${unit}`),
      ...['name', 'query', 'order'].map((problem) => `boards.filter-${problem}-problem`),
      'boards.archived-meanwhile',
      'boards.conflict-unsure',
      'boards.added-unsure',
      'boards.name-failed',
    ];
    for (const catalog of [en, de] as Record<string, string>[]) {
      for (const key of keys) expect(catalog[key], key).toBeTruthy();
      // a number stands after a colon or as a place, never before a noun that would need its plural
      expect(catalog['boards.count']).toMatch(/: \{live\}.*: \{archived\}/);
    }
    for (const word of Object.values(de)) expect(word).not.toContain('\u00df');
  });

  it('explains the default board only while it is shown, and says to an admin what the agent tool does', async () => {
    const t = await world();
    boards(t, [board()]);
    mount(t);
    await listed();
    expect(screen.getByTestId('topicconfig.boards.elsewhere')).toHaveTextContent('With the agent tool');
    expect(screen.queryByTestId('topicconfig.boards.info')).toBeNull();
  });

  it('shows the section in German', async () => {
    const t = await world({ member: true });
    boards(t, [computed()], 0);
    mount(t, 'de');
    const [row] = await listed();
    expect(within(row!).getByTestId('topicconfig.board.name')).toHaveTextContent('Standard-Board');
    expect(within(row!).getByTestId('topicconfig.board.words')).toHaveTextContent(
      'Kanban, zählt in Aufgaben, Bahnen: keine',
    );
  });

  it('changes the swimlanes and the unit with the version it read, and keeps a Scrum board from becoming Kanban', async () => {
    const t = await world();
    const state = boards(t, [board({ mode: 'scrum' })]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    const kanban = within(dialog).getByTestId('topicconfig.board.mode').querySelector('option[value="kanban"]');
    expect(kanban).toBeDisabled();
    expect(within(dialog).getByTestId('topicconfig.board.scrum')).toHaveTextContent('with the agent tool');
    // no rule beside a name that fits, and nothing about a new board
    expect(within(dialog).queryByTestId('topicconfig.board.name-rule')).toBeNull();
    expect(within(dialog).queryByTestId('topicconfig.board.start')).toBeNull();
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.swimlane'), { target: { value: 'epic' } });
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'time' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The board Team is saved.');
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)[0]!.body).toMatchObject({
      expected_version: 3,
      mode: 'scrum',
      swimlane: 'epic',
      estimate_unit: 'time',
    });
    // the name stayed: no profile is written
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('says a board that changed meanwhile, saves nothing and reads it again on request', async () => {
    const t = await world();
    boards(t, [board()]);
    t.client.on(`PUT /v1/orgs/${t.org}/boards/${BOARD}`, () => {
      throw new HubError('version_conflict', 409);
    });
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.name-field'), { target: { value: 'Delivery' } });
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    const failed = await within(dialog).findByTestId('topicconfig.board.failed');
    expect(failed).toHaveAttribute('data-code', 'version_conflict');
    expect(failed).toHaveTextContent('changed meanwhile, so nothing was saved');
    // the name waits for the row: nothing is sealed over a board that changed
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    const reads = t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`).length;
    fireEvent.click(within(failed).getByTestId('topicconfig.board.failed.reload'));
    await waitFor(() => expect(screen.queryByTestId('topicconfig.board.dialog')).toBeNull());
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`).length).toBe(reads + 1));
  });

  it('renames and limits the columns, places the statuses and seals the names', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [
      sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE),
      sealed(t.org, 101, WORKFLOW_KIND, FLOW, { name: 'Flow', statuses: { [STATUS]: 'Review' } }),
    ]);
    mount(t);
    await choose('topicconfig.board.columns');
    const dialog = await screen.findByTestId('topicconfig.columns.dialog');
    const columns = within(dialog).getAllByTestId('topicconfig.column');
    expect(within(columns[0]!).getByTestId('topicconfig.column.name')).toHaveValue('Open');
    expect(within(columns[1]!).getByTestId('topicconfig.column.wip')).toHaveValue('4');
    expect(within(dialog).getByRole('group', { name: 'Column of each status' })).toBeInTheDocument();
    expect(within(dialog).getByTestId('topicconfig.columns.removed')).toHaveTextContent('is archived');
    const statuses = within(dialog).getAllByTestId('topicconfig.status');
    expect(statuses.map((item) => item.textContent?.split('No column')[0])).toEqual([
      'To do',
      'Review',
      'Begun',
      'Completed',
    ]);
    // a limit out of its range is no save
    fireEvent.change(within(columns[1]!).getByTestId('topicconfig.column.wip'), { target: { value: '0' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.columns.save'));
    expect(within(dialog).getByTestId('topicconfig.columns.problem')).toHaveTextContent('from 1 to 9999');
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)).toHaveLength(0);
    fireEvent.change(within(columns[1]!).getByTestId('topicconfig.column.wip'), { target: { value: '6' } });
    fireEvent.change(within(columns[1]!).getByTestId('topicconfig.column.name'), { target: { value: 'Doing' } });
    fireEvent.change(within(statuses[3]!).getByTestId('topicconfig.status.column'), { target: { value: COL_B } });
    fireEvent.change(within(statuses[1]!).getByTestId('topicconfig.status.column'), { target: { value: '' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.columns.save'));
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The columns are saved.');
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)[0]!.body).toEqual({
      expected_version: 3,
      mode: 'kanban',
      swimlane: 'none',
      estimate_unit: 'tasks',
      columns: [
        { column_id: COL_A, statuses: ['todo'], wip_max: null },
        { column_id: COL_B, statuses: ['inProgress', 'completed'], wip_max: 6 },
      ],
    });
    expect(await opened(t, 0)).toEqual({ ...PROFILE, columns: { [COL_A]: 'Open', [COL_B]: 'Doing' } });
  });

  /** The dialog `item` of the one board, whose profile is `PROFILE` unless `named` is false. */
  async function dialogOf(t: World, item: 'columns' | 'filters', named = true) {
    if (named) putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose(`topicconfig.board.${item}`);
    const dialog = within(await screen.findByTestId(`topicconfig.${item}.dialog`));
    const click = (id: string, place = 0) => fireEvent.click(dialog.getAllByTestId(id)[place]!);
    const type = (id: string, value: string, place = 0) =>
      fireEvent.change(dialog.getAllByTestId(id)[place]!, { target: { value } });
    return { dialog, click, type };
  }

  it('moves, adds and removes columns, and names one without a name by its statuses or its place', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    const { dialog, click, type } = await dialogOf(t, 'columns');
    const order = () => dialog.getAllByTestId('topicconfig.column').map((item) => item.getAttribute('data-column'));
    const offered = () =>
      within(dialog.getAllByTestId('topicconfig.status.column')[0]!)
        .getAllByRole('option')
        .map((item) => item.textContent);
    expect(dialog.getAllByTestId('topicconfig.column.up')[0]).toBeDisabled();
    expect(dialog.getAllByTestId('topicconfig.column.down')[1]).toBeDisabled();
    click('topicconfig.column.down');
    expect(order()).toEqual([COL_B, COL_A]);
    click('topicconfig.column.up', 1);
    expect(order()).toEqual([COL_A, COL_B]);
    click('topicconfig.columns.add');
    expect(order()).toHaveLength(3);
    expect(offered().slice(0, 2)).toEqual(['No column', 'Open']);
    expect(offered()[2]).toContain('Begun');
    // the new column has neither a name nor a status
    expect(offered()[3]).toBe('Column 3');
    click('topicconfig.column.remove', 2);
    click('topicconfig.column.remove');
    expect(order()).toEqual([COL_B]);
    expect(dialog.getByTestId('topicconfig.column.remove')).toBeDisabled();
    // a name longer than the contract takes is no save
    type('topicconfig.column.name', 'x'.repeat(61));
    click('topicconfig.columns.save');
    expect(dialog.getByTestId('topicconfig.columns.problem')).toHaveTextContent('a name of up to 60 characters');
    expect(dialog.getByTestId('topicconfig.column.name')).toHaveAttribute('aria-invalid', 'true');
    expect(dialog.getByTestId('topicconfig.column.wip')).not.toHaveAttribute('aria-invalid');
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)).toHaveLength(0);
  });

  it('keeps a column at the end it reached when its button is pressed twice before the list is drawn again', async () => {
    const t = await world();
    boards(t, [board()]);
    const { dialog } = await dialogOf(t, 'columns');
    const order = () => dialog.getAllByTestId('topicconfig.column').map((item) => item.getAttribute('data-column'));
    const twice = (button: HTMLElement) =>
      act(() => {
        button.click();
        button.click();
      });
    twice(dialog.getAllByTestId('topicconfig.column.up')[1]!);
    expect(order()).toEqual([COL_B, COL_A]);
    twice(dialog.getAllByTestId('topicconfig.column.down')[0]!);
    expect(order()).toEqual([COL_A, COL_B]);
  });

  it('adds no column to a board that holds as many as the hub stores, the archived ones counted', async () => {
    const t = await world();
    const archived = Array.from({ length: 49 }, (_, index) =>
      column(`0190f000-0000-7000-8000-0000000e04${String(index).padStart(2, '0')}`, [], { archived_at: AT }),
    );
    boards(t, [board({ columns: [column(COL_A, ['todo']), ...archived] })]);
    const { dialog, click } = await dialogOf(t, 'columns');
    click('topicconfig.columns.add');
    expect(dialog.getAllByTestId('topicconfig.column')).toHaveLength(1);
  });

  it.each([
    ['unnamed', 'Name this board first'],
    ['locked', 'cannot be read in this browser'],
  ])('stores the columns of a board that is %s and says why it takes no names', async (kind, words) => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    if (kind === 'locked') {
      const entry = sealed(t.org, 100, BOARD_KIND, BOARD, null, 'locked');
      (entry.event as { header: Record<string, unknown> }).header.ref = BOARD;
      putSealed(t.store, t.org, [entry]);
    }
    const { dialog, click, type } = await dialogOf(t, 'columns', false);
    expect(dialog.getByTestId('topicconfig.columns.unnamed')).toHaveTextContent(words);
    for (const name of dialog.getAllByTestId('topicconfig.column.name')) expect(name).toBeDisabled();
    type('topicconfig.column.wip', '5');
    click('topicconfig.columns.save');
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The columns are saved.');
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)[0]!.body).toMatchObject({
      columns: [{ column_id: COL_A, wip_max: 5 }, { column_id: COL_B }],
    });
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('writes over the profile as it opened it when the browser holds none any more at the save', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    const columns = await dialogOf(t, 'columns');
    act(() => dropEvents(t.store, t.org, (entry) => entry.header?.kind === BOARD_KIND));
    columns.type('topicconfig.column.name', 'Next');
    columns.click('topicconfig.columns.save');
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The columns are saved.');
    expect(await opened(t, 0)).toEqual({ ...PROFILE, columns: { [COL_A]: 'Next' } });
    cleanup();
    const other = await world();
    boards(other, [board()]);
    const filters = await dialogOf(other, 'filters');
    act(() => dropEvents(other.store, other.org, (entry) => entry.header?.kind === BOARD_KIND));
    filters.type('topicconfig.filter.name', 'My tasks');
    filters.click('topicconfig.filters.save');
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The quick filters are saved.');
    expect(await opened(other, 0)).toEqual({
      ...PROFILE,
      quick_filters: [{ ...PROFILE.quick_filters[0]!, name: 'My tasks' }],
    });
  });

  it('closes the settings without a read when nothing was sent, and reads again after a new board without an answer', async () => {
    const t = await world();
    boards(t, [board()]);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose('topicconfig.board.edit');
    const reads = () => t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`).length;
    const before = reads();
    fireEvent.click(screen.getByTestId('topicconfig.board.cancel'));
    expect(screen.queryByTestId('topicconfig.board.dialog')).toBeNull();
    expect(reads()).toBe(before);
    // the hub may have stored the new board: its answer was lost on the way
    const request = t.client.request.bind(t.client);
    t.client.request = (async (method: string, target: string, options?: { body?: unknown }) => {
      if (method === 'PUT') throw new HubError('unavailable', 503);
      return request(method, target, options);
    }) as typeof t.client.request;
    fireEvent.click(screen.getByTestId('topicconfig.boards.add'));
    fireEvent.change(screen.getByTestId('topicconfig.board.name-field'), { target: { value: 'Second' } });
    fireEvent.click(screen.getByTestId('topicconfig.board.save'));
    expect(await screen.findByTestId('topicconfig.board.failed')).toHaveAttribute('data-code', 'unavailable');
    fireEvent.click(screen.getByTestId('topicconfig.board.cancel'));
    await waitFor(() => expect(reads()).toBe(before + 1));
  });

  it('sends a changed name once for a form submitted again while it saves, and says that it could not be saved', async () => {
    const t = await world();
    boards(t, [board()]);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    let refuse = () => {};
    t.client.on(
      'POST /v1/events',
      () => new Promise((_, reject) => (refuse = () => reject(new HubError('unavailable', 503)))),
    );
    mount(t);
    await choose('topicconfig.board.edit');
    fireEvent.change(screen.getByTestId('topicconfig.board.name-field'), { target: { value: 'Delivery' } });
    const form = screen.getByTestId('topicconfig.board.form');
    fireEvent.submit(form);
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    fireEvent.submit(form);
    await act(async () => refuse());
    // nothing of the board was stored: never "settings are saved"
    const failed = await screen.findByTestId('topicconfig.board.failed');
    expect(failed).toHaveTextContent('The board could not be saved');
    expect(screen.getByTestId('topicconfig.board.name-field')).toHaveValue('Delivery');
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)).toHaveLength(0);
  });

  it('sends one request for a form submitted again while it saves, and says stored columns whose names failed', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    const route = `PUT /v1/orgs/${t.org}/boards/${BOARD}`;
    const store = t.client.routes.get(route)!;
    let release = () => {};
    const waiting = new Promise<void>((resolve) => (release = resolve));
    t.client.on(route, async (body, target) => {
      await waiting;
      return store(body, target);
    });
    t.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    const { dialog, type } = await dialogOf(t, 'columns');
    type('topicconfig.column.name', 'Next');
    const form = dialog.getByTestId('topicconfig.columns.form');
    fireEvent.submit(form);
    expect(await dialog.findByTestId('topicconfig.columns.saving')).toBeInTheDocument();
    fireEvent.submit(form);
    await act(async () => release());
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent(/names/);
    expect(t.client.of(route)).toHaveLength(1);
  });

  it('says a refused save of the columns with its code when the board was not archived', async () => {
    for (const [detail, code] of [
      [{ reason: 'archived' }, 'board_archived'],
      [{ reason: 'other' }, 'conflict'],
      [undefined, 'conflict'],
    ] as const) {
      const t = await world();
      boards(t, [board()]);
      t.client.on(`PUT /v1/orgs/${t.org}/boards/${BOARD}`, () => {
        throw new HubError('conflict', 409, detail);
      });
      const { dialog, click, type } = await dialogOf(t, 'columns');
      type('topicconfig.column.wip', '5');
      click('topicconfig.columns.save');
      expect(await dialog.findByTestId('topicconfig.columns.failed')).toHaveAttribute('data-code', code);
      cleanup();
    }
  });

  it('says what keeps a quick filter from being saved, and closes without a write when nothing changed', async () => {
    const t = await world();
    boards(t, [board()]);
    const { dialog, click, type } = await dialogOf(t, 'filters');
    click('topicconfig.filters.add');
    type('topicconfig.filter.query', 'status = todo', 1);
    click('topicconfig.filters.save');
    expect(dialog.getByTestId('topicconfig.filter.problem')).toHaveTextContent('needs a name of up to 60 characters');
    type('topicconfig.filter.name', 'Open', 1);
    type('topicconfig.filter.query', 'status = ', 1);
    click('topicconfig.filters.save');
    expect(dialog.getByTestId('topicconfig.filter.problem')).toHaveTextContent('cannot be read at character');
    click('topicconfig.filter.remove', 1);
    expect(dialog.getAllByTestId('topicconfig.filter')).toHaveLength(1);
    click('topicconfig.filters.save');
    await waitFor(() => expect(screen.queryByTestId('topicconfig.filters.dialog')).toBeNull());
    expect(screen.queryByTestId('topicconfig.boards.notice')).toBeNull();
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('says a board changed meanwhile when its filters and those of another writer are too many together', async () => {
    const t = await world();
    boards(t, [board()]);
    const { dialog, click, type } = await dialogOf(t, 'filters');
    click('topicconfig.filters.add');
    type('topicconfig.filter.name', 'Open', 1);
    type('topicconfig.filter.query', 'status = todo', 1);
    const others = Array.from({ length: 9 }, (_, index) => ({
      id: `0190f000-0000-7000-8000-0000000e03${String(index).padStart(2, '0')}`,
      name: `Other ${index}`,
      query: 'status = todo',
      pinned: false,
    }));
    putSealed(t.store, t.org, [
      sealed(t.org, 101, BOARD_KIND, BOARD, { ...PROFILE, quick_filters: [...PROFILE.quick_filters, ...others] }),
    ]);
    click('topicconfig.filters.save');
    expect(await dialog.findByTestId('topicconfig.filters.failed')).toHaveAttribute('data-code', 'version_conflict');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('seals the quick filters once for a form submitted again while it saves, and none for an unnamed board', async () => {
    const t = await world();
    boards(t, [board()]);
    let release = () => {};
    const waiting = new Promise<void>((resolve) => (release = resolve));
    t.client.on('POST /v1/events', async () => {
      await waiting;
      return { results: [{ scope_id: t.org, scope_seq: 9001 }] };
    });
    const { dialog, click } = await dialogOf(t, 'filters');
    click('topicconfig.filter.pinned');
    const form = dialog.getByTestId('topicconfig.filters.form');
    fireEvent.submit(form);
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    fireEvent.submit(form);
    await act(async () => release());
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The quick filters are saved.');
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    cleanup();
    const unnamed = await world();
    boards(unnamed, [board()]);
    const { dialog: closed } = await dialogOf(unnamed, 'filters', false);
    fireEvent.submit(closed.getByTestId('topicconfig.filters.form'));
    expect(closed.queryByTestId('topicconfig.filters.saving')).toBeNull();
    expect(unnamed.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('checks a quick filter with the query parser and seals the filters over the newest profile', async () => {
    const t = await world();
    boards(t, [board()]);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose('topicconfig.board.filters');
    const dialog = await screen.findByTestId('topicconfig.filters.dialog');
    expect(explained('topicconfig.filters.intro')).toContain('assignee = currentUser()');
    fireEvent.click(within(dialog).getByTestId('topicconfig.filters.add'));
    const rows = within(dialog).getAllByTestId('topicconfig.filter');
    expect(rows).toHaveLength(2);
    fireEvent.change(within(rows[1]!).getByTestId('topicconfig.filter.name'), { target: { value: 'Open' } });
    fireEvent.change(within(rows[1]!).getByTestId('topicconfig.filter.query'), {
      target: { value: 'status = todo order by created' },
    });
    fireEvent.click(within(dialog).getByTestId('topicconfig.filters.save'));
    expect(within(rows[1]!).getByTestId('topicconfig.filter.problem')).toHaveTextContent('takes no order');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    fireEvent.change(within(rows[1]!).getByTestId('topicconfig.filter.query'), { target: { value: 'status = todo' } });
    fireEvent.click(within(rows[0]!).getByTestId('topicconfig.filter.pinned'));
    fireEvent.click(within(dialog).getByTestId('topicconfig.filters.save'));
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The quick filters are saved.');
    const body = (await opened(t, 0)) as { quick_filters: { name: string; query: string; pinned: boolean }[] };
    expect(body.quick_filters.map((item) => [item.name, item.query, item.pinned])).toEqual([
      ['Mine', 'assignee = currentUser()', false],
      ['Open', 'status = todo', false],
    ]);
  });

  it('writes only the column names it changed over a profile another writer changed since the dialog opened', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose('topicconfig.board.columns');
    const dialog = await screen.findByTestId('topicconfig.columns.dialog');
    // another writer names the second column and renames the board since the dialog read the profile
    act(() =>
      putSealed(t.store, t.org, [
        sealed(t.org, 150, BOARD_KIND, BOARD, {
          ...PROFILE,
          name: 'Team 2',
          columns: { [COL_A]: 'Open', [COL_B]: 'Doing' },
        }),
      ]),
    );
    const columns = within(dialog).getAllByTestId('topicconfig.column');
    fireEvent.change(within(columns[0]!).getByTestId('topicconfig.column.name'), { target: { value: 'Ready' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.columns.save'));
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The columns are saved.');
    // the other writer's name of the second column and of the board stay
    expect(await opened(t, 0)).toEqual({ ...PROFILE, name: 'Team 2', columns: { [COL_A]: 'Ready', [COL_B]: 'Doing' } });
  });

  it('writes only the quick filters it changed over a profile another writer changed since the dialog opened', async () => {
    const t = await world();
    boards(t, [board()]);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose('topicconfig.board.filters');
    const dialog = await screen.findByTestId('topicconfig.filters.dialog');
    const other = { id: '0190f000-0000-7000-8000-0000000e0202', name: 'Bugs', query: 'type = bug', pinned: false };
    act(() =>
      putSealed(t.store, t.org, [
        sealed(t.org, 150, BOARD_KIND, BOARD, { ...PROFILE, quick_filters: [...PROFILE.quick_filters, other] }),
      ]),
    );
    const [row] = within(dialog).getAllByTestId('topicconfig.filter');
    fireEvent.change(within(row!).getByTestId('topicconfig.filter.query'), { target: { value: 'status = todo' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.filters.save'));
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The quick filters are saved.');
    const body = (await opened(t, 0)) as { quick_filters: { id: string; query: string }[] };
    // the changed filter in its place, the other writer's filter kept
    expect(body.quick_filters.map((item) => [item.id, item.query])).toEqual([
      [FILTER, 'status = todo'],
      [other.id, 'type = bug'],
    ]);
  });

  it('saves columns without a change of their names without reading or sealing the profile', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    mount(t);
    await choose('topicconfig.board.columns');
    const dialog = await screen.findByTestId('topicconfig.columns.dialog');
    // from the save on, every read of the sealed events fails
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    const columns = within(dialog).getAllByTestId('topicconfig.column');
    fireEvent.change(within(columns[1]!).getByTestId('topicconfig.column.wip'), { target: { value: '6' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.columns.save'));
    // no name changed: the profile is neither read nor sealed, so the columns are saved, never "their names could not
    // be saved"
    const notice = await screen.findByTestId('topicconfig.boards.notice');
    expect(notice).toHaveTextContent('The columns are saved.');
    expect(notice).not.toHaveTextContent('their names could not be saved');
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('seals no second event when a save of the quick filters is repeated after a lost answer that arrived', async () => {
    const t = await world();
    boards(t, [board()]);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    // the hub stores the filters, and its answer is lost on the way; the next read finds them
    let posts = 0;
    t.client.on('POST /v1/events', () => {
      posts += 1;
      if (posts > 1) return { results: [{ scope_id: t.org, scope_seq: 9100 + posts }] };
      putSealed(t.store, t.org, [
        sealed(t.org, 200, BOARD_KIND, BOARD, {
          ...PROFILE,
          quick_filters: [{ ...PROFILE.quick_filters[0]!, query: 'status = todo' }],
        }),
      ]);
      throw new HubError('unavailable', 503);
    });
    mount(t);
    await choose('topicconfig.board.filters');
    const dialog = await screen.findByTestId('topicconfig.filters.dialog');
    const [row] = within(dialog).getAllByTestId('topicconfig.filter');
    fireEvent.change(within(row!).getByTestId('topicconfig.filter.query'), { target: { value: 'status = todo' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.filters.save'));
    expect(await within(dialog).findByTestId('topicconfig.filters.failed')).toHaveAttribute('data-code', 'unavailable');
    fireEvent.click(within(dialog).getByTestId('topicconfig.filters.save'));
    // the hub holds the filters already: said as saved, and no second event is sealed
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent('The quick filters are saved.');
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('keeps the quick filters of a board unnamed when it opened closed to a profile that arrives later', async () => {
    const t = await world();
    boards(t, [board()]);
    mount(t);
    await choose('topicconfig.board.filters');
    const dialog = await screen.findByTestId('topicconfig.filters.dialog');
    act(() => putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]));
    // the dialog writes over the profile as it opened it: what it offers follows the same, so no input is lost
    expect(within(dialog).getByTestId('topicconfig.filters.unnamed')).toHaveTextContent('Name this board first');
    expect(within(dialog).queryByTestId('topicconfig.filters.save')).toBeNull();
  });

  it('asks for a name before the column names and quick filters of an unnamed board', async () => {
    const t = await world();
    boards(t, [board()]);
    mount(t);
    const [row] = await listed();
    expect(within(row!).getByTestId('topicconfig.board.name')).toHaveTextContent('Board without a name');
    await choose('topicconfig.board.filters');
    const dialog = await screen.findByTestId('topicconfig.filters.dialog');
    expect(within(dialog).getByTestId('topicconfig.filters.unnamed')).toHaveTextContent('Name this board first');
    expect(within(dialog).queryByTestId('topicconfig.filters.save')).toBeNull();
  });

  it('keeps the name, column names and quick filters of a board whose profile this browser cannot open', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    const entry = sealed(t.org, 100, BOARD_KIND, BOARD, null, 'locked');
    (entry.event as { header: Record<string, unknown> }).header.ref = BOARD;
    putSealed(t.store, t.org, [entry]);
    mount(t);
    const [row] = await listed();
    expect(within(row!).getByTestId('topicconfig.board.name')).toHaveTextContent('Name not readable here');
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    expect(within(dialog).getByTestId('topicconfig.board.name-field')).toBeDisabled();
    expect(within(dialog).getByTestId('topicconfig.board.name-rule')).toHaveTextContent(
      'cannot be read in this browser',
    );
    // the hub's row is still the admin's to change: the name is left as it is
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    // the notice names no board it cannot name (never "The board Board without a name is saved.")
    expect(await screen.findByTestId('topicconfig.boards.notice')).toHaveTextContent(/^The board is saved\.$/);
    expect(t.client.of(`PUT /v1/orgs/${t.org}/boards/${BOARD}`)).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    await choose('topicconfig.board.filters');
    const filters = await screen.findByTestId('topicconfig.filters.dialog');
    expect(within(filters).getByTestId('topicconfig.filters.unnamed')).toHaveTextContent(
      'cannot be read in this browser',
    );
    expect(within(filters).queryByTestId('topicconfig.filters.save')).toBeNull();
  });

  /** The hub stores the first `PUT` of `BOARD` and its answer is lost; every later one names the version read before,
   *  which the hub refuses (`409 version_conflict`), as it refuses a board another writer changed. */
  function lostAnswer(t: World) {
    const target = `/v1/orgs/${t.org}/boards/${BOARD}`;
    const request = t.client.request.bind(t.client);
    let sent = 0;
    t.client.request = (async (method: string, path: string, options?: { body?: unknown }) => {
      if (method === 'PUT' && path === target) {
        sent += 1;
        if (sent === 1) {
          await request(method, path, options);
          throw new HubError('unavailable', 503);
        }
        t.client.calls.push({ method, target: path, body: options?.body });
        throw new HubError('version_conflict', 409, { expected: 4 });
      }
      return request(method, path, options);
    }) as typeof t.client.request;
  }

  async function unsure(dialog: HTMLElement, testId: string, save: string) {
    await waitFor(() => expect(within(dialog).getByTestId(testId)).toHaveAttribute('data-code', 'unavailable'));
    fireEvent.click(within(dialog).getByTestId(save));
    await waitFor(() =>
      expect(within(dialog).getByTestId(testId)).toHaveAttribute('data-code', 'version_conflict_unsure'),
    );
    const failed = within(dialog).getByTestId(testId);
    // the first save may have arrived: never "nothing was saved"
    expect(failed).toHaveTextContent('The earlier save may have arrived, or this board was changed meanwhile');
    expect(failed).not.toHaveTextContent('so nothing was saved');
    fireEvent.click(within(failed).getByTestId(`${testId}.reload`));
    await waitFor(() => expect(within(document.body).queryByTestId(dialog.dataset.testid!)).toBeNull());
  }

  it('says a repeated change of a board whose first answer was lost as maybe saved, and reads the section again', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    lostAnswer(t);
    mount(t);
    await choose('topicconfig.board.edit');
    const dialog = await screen.findByTestId('topicconfig.board.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.board.unit'), { target: { value: 'points' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.board.save'));
    const reads = t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`).length;
    await unsure(dialog, 'topicconfig.board.failed', 'topicconfig.board.save');
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`).length).toBe(reads + 1));
    // the section shows the board as the hub holds it: the first change arrived
    await waitFor(() => expect(screen.getByTestId('topicconfig.board.words')).toHaveTextContent('counts in points'));
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('says a repeated save of the columns whose first answer was lost as maybe saved', async () => {
    const t = await world();
    const state = boards(t, [board()]);
    puts(t, state, BOARD);
    putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, BOARD, PROFILE)]);
    lostAnswer(t);
    mount(t);
    await choose('topicconfig.board.columns');
    const dialog = await screen.findByTestId('topicconfig.columns.dialog');
    const columns = within(dialog).getAllByTestId('topicconfig.column');
    fireEvent.change(within(columns[1]!).getByTestId('topicconfig.column.wip'), { target: { value: '6' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.columns.save'));
    await unsure(dialog, 'topicconfig.columns.failed', 'topicconfig.columns.save');
    // the names wait for a row the section knows stored: none is sealed
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('lives only in the view of work management, reads the boards once per visit and nothing without the scope', async () => {
    // the section's one place is the view `settings`, a view of work management: with the switch off it is the
    // not-found page and nothing of it is read (e2e/topic-settings.spec.ts, the switch-off test)
    expect(topicViews.map((view) => [view.id, viewFeature(view)])).toEqual([['settings', WORK_MANAGEMENT]]);
    const t = await world();
    boards(t, [computed()], 0);
    mount(t);
    await listed();
    await waitFor(() => expect(screen.getByTestId('topicconfig')).toHaveAttribute('data-read', 'true'));
    expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`)).toHaveLength(1);
    cleanup();
    // a reader whose verified log gives no right on the organization's scope reads no board (invariant 16)
    t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-00000000beef' }));
    mount(t);
    expect(await screen.findByTestId('topicconfig.not-open')).toBeInTheDocument();
    expect(screen.queryByTestId('topicconfig.boards')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`)).toHaveLength(1);
  });

  it('says a failed read of the boards in the section while the rest of the page stays', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/boards`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t);
    expect(await screen.findByTestId('topicconfig.boards.read.failed')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('topicconfig')).toHaveAttribute('data-read', 'true'));
    expect(screen.getByTestId('topicconfig.types')).toBeInTheDocument();
  });
});
