// U-WEB-topic-settings-screen (ADR-906 sections 1, 2 and 10; WM-19b): the view `settings` of a topic and the full list
// of its types - the workflow and the numbers shown, the prefix set through its dialog (an invalid, a taken, an
// unchanged, a locked and a refused one), the types offered, hidden, moved and added, the last offered one kept, a
// refused write said, a member's page without actions, a failed read and a reader without the organization's scope.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, Outlet, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import type { AppSession } from '../../../src/core/account/session';
import { createI18n, type Locale } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { setActiveOrg } from '../../../src/core/store/slices/session';
import { TOPIC_KEY_KIND, TYPE_KIND, WORKFLOW_KIND } from '../../../src/core/work/names';
import { I18nProvider } from '../../../src/ui/i18n';
import { routes } from '../../../src/ui/screens/topic-settings/routes';
import { TopicSettingsScreen, TopicTypesAllScreen } from '../../../src/ui/screens/topic-settings/TopicSettingsScreen';
import { topicViews } from '../../../src/ui/screens/topic-settings/topic-views';
import type { TopicViewContext } from '../../../src/ui/screens/topics/context';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { WORK_MANAGEMENT } from '../../../src/core/work/features';
import { putSealed, sealed, setSwitch } from '../../core/work/fixtures';
import { taskWorld, type TaskWorld } from '../../core/tasks/world';
import { appStandIn } from '../app-stand-in';
import { explained } from '../explained';

afterEach(cleanup);

type World = TaskWorld & { readonly app: AppSession };

const TOPIC = '0190f000-0000-7000-8000-0000000c0001';
const OTHER = '0190f000-0000-7000-8000-0000000c0002';
const FLOW = '0190f000-0000-7000-8000-0000000d0001';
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
type Item = { issue_type: string; type_id: string | null; hidden: boolean };

async function world(options: { member?: boolean } = {}): Promise<World> {
  const t = await taskWorld({ member: options.member === true });
  setSwitch(t.store, true);
  setActiveOrg(t.store, t.org);
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 9000 }] }));
  return { ...t, app: appStandIn({ store: t.store, tasks: t.context }) };
}

/** The hub of a topic: its work state, the workflow's facts, its list of types (changed by every PUT) and the
 *  organization's issue types. */
function hub(
  t: World,
  options: { workflow?: string | null; keys?: unknown; listed?: boolean; items?: Item[]; types?: unknown[] } = {},
) {
  const state = { listed: options.listed ?? false, items: options.items ?? [] };
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/work`, () => ({
    topic: { topic_id: TOPIC, workflow_id: options.workflow ?? null, keys: options.keys ?? null },
  }));
  t.client.on(`GET /v1/orgs/${t.org}/workflows/${FLOW}`, () => ({
    workflow: { workflow_id: FLOW, live_statuses: 6, live_transitions: 9, archived_at: null },
  }));
  t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({
    built_in: BUILT_IN,
    types: options.types ?? [],
    icons: [],
    colors: [],
  }));
  const answer = () => ({
    topic: { topic_id: TOPIC, listed: state.listed, types: state.items, offered: 1, hidden: 0 },
  });
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, answer);
  t.client.on(`PUT /v1/orgs/${t.org}/topics/${TOPIC}/types`, (body) => {
    state.listed = true;
    state.items = (body as { types: Item[] }).types;
    return answer();
  });
  return state;
}

function name(t: World, kind: string, entries: readonly (readonly [string, unknown])[], from = 100): void {
  putSealed(
    t.store,
    t.org,
    entries.map(([ref, body], index) => sealed(t.org, from + index, kind, ref, body as Record<string, unknown>)),
  );
}

function locked(t: World, kind: string, ref: string, seq = 90): void {
  const entry = sealed(t.org, seq, kind, ref, null, 'locked');
  (entry.event as { header: Record<string, unknown> }).header.ref = ref;
  putSealed(t.store, t.org, [entry]);
}

const CONTEXT = (org: string): TopicViewContext => ({ org, topic: TOPIC, name: 'Payments', prefix: null });

function mount(t: World, path: string, locale: Locale = 'en') {
  const router = createMemoryRouter(
    [
      {
        path: '/o/:org/topics/:topic',
        element: <Outlet context={CONTEXT(t.org)} />,
        children: [
          { path: 'settings', element: <TopicSettingsScreen /> },
          { path: 'settings/types', element: <TopicTypesAllScreen /> },
        ],
      },
      { path: '*', element: <p data-testid="elsewhere" /> },
    ],
    { initialEntries: [path] },
  );
  render(
    <I18nProvider value={createI18n(locale)}>
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <RouterProvider router={router} />
      </AppEnvProvider>
    </I18nProvider>,
  );
  return router;
}

const settings = (t: World) => `/o/${t.org}/topics/${TOPIC}/settings`;
const read = async () => waitFor(() => expect(screen.getByTestId('topicconfig')).toHaveAttribute('data-read', 'true'));

async function choose(row: HTMLElement, item: string) {
  fireEvent.click(within(row).getByTestId('topicconfig.type.menu.more'));
  fireEvent.click(await within(row).findByTestId(item));
}

describe('the registration of the settings', () => {
  it('is the last view of a topic and has its full list as a route of work management', () => {
    expect(topicViews.map((view) => [view.id, view.path, view.order, view.labelKey])).toEqual([
      ['settings', 'settings', 90, 'worknav.view.settings'],
    ]);
    expect(routes.map((route) => [route.path, route.handle])).toEqual([
      ['/o/:org/topics/:topic/settings/types', { feature: WORK_MANAGEMENT }],
    ]);
  });
});

describe('the settings of a topic', () => {
  it('shows a member the built-in workflow, no key, no numbers and the default types, without actions', async () => {
    const t = await world({ member: true });
    hub(t, { types: Array.from({ length: 6 }, (_, index) => ownType(id(index))) });
    name(t, TYPE_KIND, [[id(0), { name: 'Spike' }]]);
    mount(t, settings(t));
    await read();
    expect(screen.getByTestId('topicconfig.head')).toHaveTextContent('Settings of Payments');
    expect(screen.getByTestId('topicconfig.workflow.used')).toHaveTextContent('the built-in workflow');
    expect(screen.getByTestId('topicconfig.key.state')).toHaveAttribute('data-key', 'none');
    expect(screen.getByTestId('topicconfig.key.numbers')).toHaveTextContent('not started yet');
    expect(explained('topicconfig.key.info')).toContain('for example PAY-1');
    expect(screen.getByTestId('topicconfig.types.default')).toHaveTextContent('no list of its own yet');
    expect(explained('topicconfig.types.info')).toMatch(/the built-in types and every live own type\.$/);
    // who cannot change the list is not warned of the first change
    expect(screen.queryByTestId('topicconfig.types.first')).toBeNull();
    expect(screen.queryByTestId('topicconfig.types.fallback')).toBeNull();
    // the five built-in types and the six live own types: ten shown, the rest behind "Show all"
    expect(screen.getAllByTestId('topicconfig.types.list.item')).toHaveLength(10);
    expect(screen.getByTestId('topicconfig.types.overview.show-all')).toHaveTextContent('Show all 11');
    expect(screen.queryByTestId('topicconfig.type.menu')).toBeNull();
    expect(screen.queryByTestId('topicconfig.key.edit')).toBeNull();
    expect(screen.queryByTestId('topicconfig.types.add')).toBeNull();
    expect(screen.getByTestId('topicconfig.readonly')).toBeInTheDocument();
    // the names were read to the start: the workflows, the keys and the own types
    const kinds = t.client.of(`GET /v1/scopes/${t.org}/events`).map((call) => call.target);
    for (const kind of [WORKFLOW_KIND, TOPIC_KEY_KIND, TYPE_KIND]) {
      expect(kinds.some((target) => target.includes(`kinds=${kind}`))).toBe(true);
    }
  });

  it('shows an own workflow by name, the prefix with the former ones and the start of the numbers', async () => {
    const t = await world();
    hub(t, { workflow: FLOW, keys: { started_by: USER, started_at: AT, adopted: 0 } });
    name(t, WORKFLOW_KIND, [[FLOW, { name: 'Delivery', statuses: {}, transitions: {} }]]);
    name(t, TOPIC_KEY_KIND, [[TOPIC, { key: 'PAY', former_keys: ['BILL'] }]], 200);
    mount(t, settings(t), 'de');
    await read();
    expect(screen.getByTestId('topicconfig.workflow.used')).toHaveTextContent(
      'Dieses Thema nutzt den Workflow Delivery (Status: 6, Übergänge: 9).',
    );
    expect(screen.getByTestId('topicconfig.key.state')).toHaveTextContent(
      /^Das Schlüsselpräfix dieses Themas ist PAY\.$/,
    );
    expect(screen.getByTestId('topicconfig.key.former')).toHaveTextContent('BILL');
    expect(screen.getByTestId('topicconfig.start.at')).toBeInTheDocument();
    expect(screen.getByTestId('topicconfig.key.edit')).toHaveTextContent('Präfix ändern');
  });

  it('says a workflow whose name is locked or missing, and a key that cannot be read, which it offers not to change', async () => {
    const t = await world();
    hub(t, { workflow: FLOW });
    locked(t, WORKFLOW_KIND, FLOW);
    locked(t, TOPIC_KEY_KIND, TOPIC, 91);
    mount(t, settings(t));
    await read();
    expect(screen.getByTestId('topicconfig.workflow.used')).toHaveTextContent(
      /^This topic uses a workflow whose name is not readable here \(statuses: 6, transitions: 9\)\.$/,
    );
    expect(screen.getByTestId('topicconfig.key.state')).toHaveTextContent('cannot be read in this browser');
    expect(screen.queryByTestId('topicconfig.key.edit')).toBeNull();
    cleanup();
    const u = await world();
    hub(u, { workflow: FLOW });
    mount(u, settings(u), 'de');
    await read();
    expect(screen.getByTestId('topicconfig.workflow.used')).toHaveTextContent(
      /^Dieses Thema nutzt einen Workflow ohne Namen \(Status: 6, Übergänge: 9\)\.$/,
    );
    cleanup();
    const v = await world();
    hub(v, { workflow: FLOW });
    mount(v, settings(v));
    await read();
    expect(screen.getByTestId('topicconfig.workflow.used')).toHaveTextContent(
      /^This topic uses a workflow without a name \(statuses: 6, transitions: 9\)\.$/,
    );
    cleanup();
    const w = await world();
    hub(w, { workflow: FLOW });
    locked(w, WORKFLOW_KIND, FLOW);
    mount(w, settings(w), 'de');
    await read();
    expect(screen.getByTestId('topicconfig.workflow.used')).toHaveTextContent(
      /^Dieses Thema nutzt einen Workflow, dessen Name hier nicht lesbar ist \(Status: 6, Übergänge: 9\)\.$/,
    );
  });

  it('sets a prefix: an invalid and a taken one are said, a valid one is sealed and the page read again', async () => {
    const t = await world();
    hub(t);
    name(t, TOPIC_KEY_KIND, [[OTHER, { key: 'WEB', former_keys: ['OLD'] }]]);
    mount(t, settings(t));
    await read();
    fireEvent.click(screen.getByTestId('topicconfig.key.edit'));
    const dialog = await screen.findByTestId('topicconfig.key.dialog');
    const field = within(dialog).getByTestId('topicconfig.key.field');
    // the rule stands behind the (i) until a prefix breaks it
    expect(explained('topicconfig.key.prefix.info')).toContain('A capital letter');
    expect(within(dialog).queryByTestId('topicconfig.key.rule')).toBeNull();
    expect(field).not.toHaveAttribute('aria-describedby');
    fireEvent.change(field, { target: { value: '2pay' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.key.save'));
    expect(within(dialog).getByTestId('topicconfig.key.rule')).toHaveAttribute('data-problem', 'invalid');
    expect(field).toHaveAttribute('aria-invalid', 'true');
    expect(field).toHaveAccessibleDescription(/^A capital letter/);
    // a former prefix of another topic is taken too: a key would lead to two topics
    fireEvent.change(field, { target: { value: 'old' } });
    fireEvent.submit(within(dialog).getByTestId('topicconfig.key.form'));
    expect(within(dialog).getByTestId('topicconfig.key.rule')).toHaveTextContent('Another topic uses or used');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    const reads = t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/work`).length;
    fireEvent.change(field, { target: { value: ' pay ' } });
    fireEvent.submit(within(dialog).getByTestId('topicconfig.key.form'));
    await waitFor(() => expect(screen.queryByTestId('topicconfig.key.dialog')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('The key prefix is now PAY.');
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/work`).length).toBe(reads + 1));
  });

  it('sends a prefix once while it is on its way, and Escape closes the dialog', async () => {
    const t = await world();
    hub(t);
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on('POST /v1/events', async () => {
      await gate;
      return { results: [{ scope_id: t.org, scope_seq: 9001 }] };
    });
    mount(t, settings(t));
    await read();
    fireEvent.click(screen.getByTestId('topicconfig.key.edit'));
    let dialog = await screen.findByTestId('topicconfig.key.dialog');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByTestId('topicconfig.key.dialog')).toBeNull();
    fireEvent.click(screen.getByTestId('topicconfig.key.edit'));
    dialog = await screen.findByTestId('topicconfig.key.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.key.field'), { target: { value: 'PAY' } });
    fireEvent.submit(within(dialog).getByTestId('topicconfig.key.form'));
    expect(await within(dialog).findByTestId('topicconfig.key.saving')).toBeInTheDocument();
    fireEvent.submit(within(dialog).getByTestId('topicconfig.key.form'));
    await act(async () => release());
    await waitFor(() => expect(screen.queryByTestId('topicconfig.key.dialog')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('saves an unchanged prefix without a write, says a refused and a locked one, and Cancel closes', async () => {
    const t = await world();
    hub(t);
    name(t, TOPIC_KEY_KIND, [[TOPIC, { key: 'PAY', former_keys: [] }]]);
    mount(t, settings(t));
    await read();
    fireEvent.click(screen.getByTestId('topicconfig.key.edit'));
    let dialog = await screen.findByTestId('topicconfig.key.dialog');
    expect(within(dialog).getByTestId('topicconfig.key.field')).toHaveValue('PAY');
    fireEvent.click(within(dialog).getByTestId('topicconfig.key.save'));
    await waitFor(() => expect(screen.queryByTestId('topicconfig.key.dialog')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // the hub refuses the event
    t.client.on('POST /v1/events', () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('topicconfig.key.edit'));
    dialog = await screen.findByTestId('topicconfig.key.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.key.field'), { target: { value: 'BILL' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.key.save'));
    const failed = await within(dialog).findByTestId('topicconfig.key.failed');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed).toHaveTextContent('The prefix could not be saved');
    // the newest key became one this browser cannot open since the page was read
    locked(t, TOPIC_KEY_KIND, TOPIC, 300);
    fireEvent.click(within(dialog).getByTestId('topicconfig.key.save'));
    await waitFor(() =>
      expect(within(dialog).getByTestId('topicconfig.key.failed')).toHaveAttribute('data-code', 'locked'),
    );
    expect(within(dialog).getByTestId('topicconfig.key.failed')).toHaveTextContent('cannot be replaced here');
    fireEvent.click(within(dialog).getByTestId('topicconfig.key.cancel'));
    expect(screen.queryByTestId('topicconfig.key.dialog')).toBeNull();
  });

  it('hides, offers and moves a type of the list, each a write of the whole list read again afterwards', async () => {
    const t = await world();
    const state = hub(t, {
      listed: true,
      items: [
        { issue_type: 'story', type_id: null, hidden: false },
        { issue_type: 'task', type_id: null, hidden: false },
        { issue_type: 'custom', type_id: id(1), hidden: true },
      ],
      types: [ownType(id(1), { archived_at: AT })],
    });
    mount(t, settings(t));
    await read();
    let rows = screen.getAllByTestId('topicconfig.types.list.item');
    expect(within(rows[2]!).getByTestId('topicconfig.type.name')).toHaveTextContent('Type without a name');
    expect(within(rows[2]!).getByTestId('topicconfig.type.hidden')).toBeInTheDocument();
    expect(within(rows[2]!).getByTestId('topicconfig.type.archived')).toBeInTheDocument();
    await choose(rows[0]!, 'topicconfig.type.hide');
    await waitFor(() => expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('Story is hidden.'));
    expect(state.items[0]).toEqual({ issue_type: 'story', type_id: null, hidden: true });
    await waitFor(() => expect(screen.getByTestId('topicconfig')).toHaveAttribute('data-read', 'true'));
    rows = screen.getAllByTestId('topicconfig.types.list.item');
    await choose(rows[0]!, 'topicconfig.type.offer');
    await waitFor(() => expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('Story is offered again.'));
    await waitFor(() => expect(screen.getByTestId('topicconfig')).toHaveAttribute('data-read', 'true'));
    rows = screen.getAllByTestId('topicconfig.types.list.item');
    // the first one cannot move up, the last one not down
    fireEvent.click(within(rows[0]!).getByTestId('topicconfig.type.menu.more'));
    expect(within(rows[0]!).getByTestId('topicconfig.type.up')).toBeDisabled();
    fireEvent.click(within(rows[0]!).getByTestId('topicconfig.type.down'));
    await waitFor(() => expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('Story is now at place 2.'));
    expect(state.items.map((item) => item.issue_type)).toEqual(['task', 'story', 'custom']);
    await waitFor(() => expect(screen.getByTestId('topicconfig')).toHaveAttribute('data-read', 'true'));
    rows = screen.getAllByTestId('topicconfig.types.list.item');
    fireEvent.click(within(rows[2]!).getByTestId('topicconfig.type.menu.more'));
    expect(within(rows[2]!).getByTestId('topicconfig.type.down')).toBeDisabled();
    fireEvent.click(within(rows[2]!).getByTestId('topicconfig.type.up'));
    await waitFor(() =>
      expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('Type without a name is now at place 2.'),
    );
  });

  it('keeps the last offered type, says a refused list, and offers nothing while the re-read is open', async () => {
    const t = await world();
    hub(t, {
      listed: true,
      items: [
        { issue_type: 'task', type_id: null, hidden: false },
        { issue_type: 'bug', type_id: null, hidden: true },
      ],
    });
    mount(t, settings(t));
    await read();
    await choose(screen.getAllByTestId('topicconfig.types.list.item')[0]!, 'topicconfig.type.hide');
    expect(await screen.findByTestId('topicconfig.notice')).toHaveTextContent(
      'At least one type that is not archived stays offered.',
    );
    expect(t.client.of(`PUT /v1/orgs/${t.org}/topics/${TOPIC}/types`)).toHaveLength(0);
    // the hub refuses the list; the re-read is held, so no action is offered meanwhile
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`PUT /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => {
      throw new HubError('request_invalid', 400);
    });
    const answer = { topic: { topic_id: TOPIC, listed: true, types: [], offered: 1, hidden: 0 } };
    // the read right before the write answers, the page's re-read after it waits
    let calls = 0;
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`, async () => {
      calls += 1;
      if (calls > 1) await gate;
      return {
        ...answer,
        topic: {
          ...answer.topic,
          types: [
            { issue_type: 'task', type_id: null, hidden: false },
            { issue_type: 'bug', type_id: null, hidden: true },
          ],
        },
      };
    });
    await choose(screen.getAllByTestId('topicconfig.types.list.item')[1]!, 'topicconfig.type.offer');
    await waitFor(() =>
      expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('The list of types could not be saved'),
    );
    const row = screen.getAllByTestId('topicconfig.types.list.item')[0]!;
    fireEvent.click(within(row).getByTestId('topicconfig.type.menu.more'));
    expect(within(row).getByTestId('topicconfig.type.hide')).toBeDisabled();
    expect(screen.getByTestId('topicconfig.types.add')).toBeDisabled();
    fireEvent.keyDown(within(row).getByTestId('topicconfig.type.menu.menu'), { key: 'Escape' });
    await act(async () => release());
    await read();
    expect(screen.getByTestId('topicconfig.types.add')).toBeEnabled();
  });

  it('keeps an offered type that is not archived, and says a list that offers only archived ones as the hub takes it', async () => {
    const t = await world();
    hub(t, {
      listed: true,
      items: [
        { issue_type: 'task', type_id: null, hidden: false },
        { issue_type: 'custom', type_id: id(1), hidden: false },
        { issue_type: 'bug', type_id: null, hidden: true },
      ],
      types: [ownType(id(1), { archived_at: AT })],
    });
    name(t, TYPE_KIND, [[id(1), { name: 'Legacy' }]]);
    mount(t, settings(t));
    await read();
    // the archived own type does not keep the topic's list offering: hiding Task would offer every type
    await choose(screen.getAllByTestId('topicconfig.types.list.item')[0]!, 'topicconfig.type.hide');
    expect(await screen.findByTestId('topicconfig.notice')).toHaveTextContent(
      'At least one type that is not archived stays offered.',
    );
    expect(t.client.of(`PUT /v1/orgs/${t.org}/topics/${TOPIC}/types`)).toHaveLength(0);
    cleanup();
    const u = await world();
    hub(u, {
      listed: true,
      items: [
        { issue_type: 'task', type_id: null, hidden: true },
        { issue_type: 'custom', type_id: id(1), hidden: false },
      ],
      types: [ownType(id(1), { archived_at: AT })],
    });
    mount(u, settings(u));
    await read();
    // a list that offers nothing usable is said on the page with what to do; what becomes of it stands behind the (i)
    expect(screen.getByTestId('topicconfig.types.fallback')).toHaveTextContent(
      'offers only archived types, so all built-in and live own types are offered. Offer a type that is not archived',
    );
    expect(screen.queryByTestId('topicconfig.types.default')).toBeNull();
    expect(explained('topicconfig.types.info')).toContain('The list below is kept but does not apply now.');
  });

  it('applies an action to the list the hub holds right before the write, never to the read of the page', async () => {
    const t = await world();
    const state = hub(t, {
      listed: true,
      items: [
        { issue_type: 'story', type_id: null, hidden: false },
        { issue_type: 'task', type_id: null, hidden: false },
        { issue_type: 'bug', type_id: null, hidden: false },
        { issue_type: 'epic', type_id: null, hidden: false },
      ],
    });
    mount(t, settings(t));
    await read();
    // another admin hides Bug after this page was read
    state.items = state.items.map((item) => (item.issue_type === 'bug' ? { ...item, hidden: true } : item));
    const reads = t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`).length;
    await choose(screen.getAllByTestId('topicconfig.types.list.item')[3]!, 'topicconfig.type.up');
    await waitFor(() => expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('Epic is now at place 3.'));
    // the list was read again before the write, and Bug stays hidden
    expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`).length).toBeGreaterThan(reads);
    expect(state.items).toEqual([
      { issue_type: 'story', type_id: null, hidden: false },
      { issue_type: 'task', type_id: null, hidden: false },
      { issue_type: 'epic', type_id: null, hidden: false },
      { issue_type: 'bug', type_id: null, hidden: true },
    ]);
    await read();
    // another admin takes Task out of the list and hides Story: actions on them no longer apply and write nothing
    state.items = state.items
      .filter((item) => item.issue_type !== 'task')
      .map((item) => (item.issue_type === 'story' ? { ...item, hidden: true } : item));
    const rows = screen.getAllByTestId('topicconfig.types.list.item');
    await choose(rows[1]!, 'topicconfig.type.hide');
    await waitFor(() =>
      expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('The list of types changed meanwhile'),
    );
    await read();
    await choose(screen.getAllByTestId('topicconfig.types.list.item')[0]!, 'topicconfig.type.offer');
    await waitFor(() => expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('Story is offered again.'));
    await read();
    expect(t.client.of(`PUT /v1/orgs/${t.org}/topics/${TOPIC}/types`)).toHaveLength(2);
  });

  it('starts the first list from the default one as the hub holds it right before the write', async () => {
    const t = await world();
    const state = hub(t, { types: [ownType(id(1))] });
    name(t, TYPE_KIND, [
      [id(1), { name: 'Spike' }],
      [id(2), { name: 'Chore' }],
    ]);
    mount(t, settings(t));
    await read();
    // an own type created after this page was read is part of the default list the first change stores
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({
      built_in: BUILT_IN,
      types: [ownType(id(1)), ownType(id(2))],
      icons: [],
      colors: [],
    }));
    await choose(screen.getAllByTestId('topicconfig.types.list.item')[0]!, 'topicconfig.type.hide');
    await waitFor(() => expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('Epic is hidden.'));
    expect(state.items.map((item) => [item.issue_type, item.type_id, item.hidden])).toEqual([
      ['epic', null, true],
      ['story', null, false],
      ['task', null, false],
      ['bug', null, false],
      ['subtask', null, false],
      ['custom', id(2), false],
      ['custom', id(1), false],
    ]);
  });

  it('starts its own list from the default one with the first change', async () => {
    const t = await world();
    const state = hub(t, { types: [ownType(id(1))] });
    name(t, TYPE_KIND, [[id(1), { name: 'Spike' }]]);
    mount(t, settings(t));
    await read();
    // a topic without a list offers every type: nothing is left to add
    expect(screen.queryByTestId('topicconfig.types.add')).toBeNull();
    await choose(screen.getAllByTestId('topicconfig.types.list.item')[5]!, 'topicconfig.type.hide');
    await waitFor(() => expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('Spike is hidden.'));
    expect(state.listed).toBe(true);
    expect(state.items.map((item) => [item.issue_type, item.hidden])).toEqual([
      ['epic', false],
      ['story', false],
      ['task', false],
      ['bug', false],
      ['subtask', false],
      ['custom', true],
    ]);
    // the list is there now: the warning of the first change goes
    await waitFor(() => expect(screen.queryByTestId('topicconfig.types.first')).toBeNull());
  });

  it.each([
    [
      'en',
      'Careful: your first change here gives the topic a list of its own for good. A new own type is then offered only after you add it here.',
    ],
    [
      'de',
      'Achtung: Deine erste Änderung hier gibt dem Thema für immer eine eigene Liste. Ein neuer eigener Typ wird danach erst angeboten, wenn du ihn hier hinzufügst.',
    ],
  ] as const)('warns on both pages before the first change starts a list for good (%s)', async (locale, text) => {
    const t = await world();
    hub(t);
    for (const path of [settings(t), `${settings(t)}/types`]) {
      mount(t, path, locale);
      expect(await screen.findByTestId('topicconfig.types.first')).toHaveTextContent(text);
      cleanup();
    }
  });

  it('adds a type the list does not name, offered at its end, and Cancel adds nothing', async () => {
    const t = await world();
    const state = hub(t, {
      listed: true,
      items: [
        { issue_type: 'task', type_id: null, hidden: false },
        { issue_type: 'story', type_id: null, hidden: false },
      ],
      types: [ownType(id(1))],
    });
    name(t, TYPE_KIND, [[id(1), { name: 'Spike' }]]);
    mount(t, settings(t));
    await read();
    fireEvent.click(screen.getByTestId('topicconfig.types.add'));
    let dialog = await screen.findByTestId('topicconfig.add.dialog');
    const options = within(dialog)
      .getAllByRole('option')
      .map((option) => option.textContent);
    expect(options).toEqual(['Epic', 'Bug', 'Sub-task', 'Spike']);
    fireEvent.click(within(dialog).getByTestId('topicconfig.add.cancel'));
    expect(screen.queryByTestId('topicconfig.add.dialog')).toBeNull();
    expect(t.client.of(`PUT /v1/orgs/${t.org}/topics/${TOPIC}/types`)).toHaveLength(0);
    fireEvent.click(screen.getByTestId('topicconfig.types.add'));
    dialog = await screen.findByTestId('topicconfig.add.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.add.choice'), { target: { value: '3' } });
    fireEvent.submit(within(dialog).getByTestId('topicconfig.add.form'));
    await waitFor(() => expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('Spike is offered now.'));
    expect(state.items.at(-1)).toEqual({ issue_type: 'custom', type_id: id(1), hidden: false });
  });

  it('gives the focus to the notice when the last type there was to add went with "Add a type"', async () => {
    const t = await world();
    hub(t, {
      listed: true,
      items: ['epic', 'story', 'task', 'bug', 'subtask'].map((code) => ({
        issue_type: code,
        type_id: null,
        hidden: false,
      })),
      types: [ownType(id(1))],
    });
    name(t, TYPE_KIND, [[id(1), { name: 'Spike' }]]);
    mount(t, settings(t));
    await read();
    const add = screen.getByTestId('topicconfig.types.add');
    add.focus();
    fireEvent.click(add);
    const dialog = await screen.findByTestId('topicconfig.add.dialog');
    fireEvent.submit(within(dialog).getByTestId('topicconfig.add.form'));
    await waitFor(() => expect(screen.getByTestId('topicconfig.notice')).toHaveTextContent('Spike is offered now.'));
    await read();
    expect(screen.queryByTestId('topicconfig.types.add')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('topicconfig.notice')).toHaveFocus());
  });

  it('lists every type on its full list with the same menus', async () => {
    const t = await world();
    const items = [
      ...['epic', 'story', 'task', 'bug', 'subtask'].map((code) => ({
        issue_type: code,
        type_id: null,
        hidden: false,
      })),
      ...Array.from({ length: 7 }, (_, index) => ({ issue_type: 'custom', type_id: id(index), hidden: index === 3 })),
    ];
    // an own type without a colour, and an entry whose own type the hub's list no longer names
    const owns = items.slice(5, 11).map((item, index) => ownType(item.type_id!, index === 1 ? { color: null } : {}));
    const state = hub(t, { listed: true, items, types: owns });
    locked(t, TYPE_KIND, id(0));
    mount(t, `/o/${t.org}/topics/${TOPIC}/settings/types`);
    const rows = await screen.findAllByTestId('topicconfig.types.item');
    expect(rows).toHaveLength(12);
    expect(within(rows[11]!).queryByTestId('topicconfig.type.archived')).toBeNull();
    expect(screen.getByTestId('topicconfig.types.page.read')).toHaveAttribute('data-read', 'true');
    expect(within(rows[5]!).getByTestId('topicconfig.type.name')).toHaveTextContent('Name not readable here');
    await choose(rows[8]!, 'topicconfig.type.offer');
    await waitFor(() => expect(state.items[8]!.hidden).toBe(false));
    expect(await screen.findByTestId('topicconfig.notice')).toHaveTextContent('is offered again.');
  });

  it('says a failed read with Reload, keeps the rows above a failed re-read, and reads nothing for a stranger', async () => {
    const t = await world();
    hub(t);
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/work`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { topic: { topic_id: TOPIC, workflow_id: null, keys: null } };
    });
    mount(t, settings(t));
    expect(await screen.findByTestId('topicconfig.read.failed')).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByTestId('topicconfig.read.reload'));
    await read();
    cleanup();
    mount(t, `/o/${t.org}/topics/${TOPIC}/settings/types`);
    expect(await screen.findAllByTestId('topicconfig.types.item')).toHaveLength(5);
    cleanup();
    fail = true;
    mount(t, `/o/${t.org}/topics/${TOPIC}/settings/types`);
    expect(await screen.findByTestId('topicconfig.read.failed')).toBeInTheDocument();
    cleanup();
    t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-00000000beef' }));
    const before = t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`).length;
    mount(t, settings(t));
    expect(await screen.findByTestId('topicconfig.not-open')).toBeInTheDocument();
    cleanup();
    mount(t, `/o/${t.org}/topics/${TOPIC}/settings/types`);
    expect(await screen.findByTestId('topicconfig.not-open')).toBeInTheDocument();
    expect(t.client.of(`GET /v1/orgs/${t.org}/topics/${TOPIC}/types`)).toHaveLength(before);
  });

  it('keeps the settings of an earlier read above a failed re-read', async () => {
    const t = await world();
    hub(t, { listed: true, items: [{ issue_type: 'task', type_id: null, hidden: false }] });
    mount(t, settings(t));
    await read();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/work`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`PUT /v1/orgs/${t.org}/topics/${TOPIC}/types`, () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('topicconfig.key.edit'));
    const dialog = await screen.findByTestId('topicconfig.key.dialog');
    fireEvent.change(within(dialog).getByTestId('topicconfig.key.field'), { target: { value: 'PAY' } });
    fireEvent.click(within(dialog).getByTestId('topicconfig.key.save'));
    expect(await screen.findByTestId('topicconfig.stale.failed')).toBeInTheDocument();
    expect(screen.getAllByTestId('topicconfig.types.list.item')).toHaveLength(1);
  });
});
