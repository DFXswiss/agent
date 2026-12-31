// U-WEB-automation-screens (ADR-906 sections 8 and 10; WM-15a): the automation pages - the registration of their
// routes, navigation entry and topic view; the organization's page and a topic's view with their figures, first ten
// rules and full lists (the archived rules page by page); a ready rule saved with its sealed name (a refused and a
// half-done save, a name or description out of the contract); the page of a rule with its facts in words, its name
// and description changed, archived, never switched here (the versioned switch follows #2277); its runs per
// workgroup with their full list; a member's page without actions, a failed read, an unknown rule and a reader
// without the organization's scope.
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { ReactNode } from 'react';
import { createMemoryRouter, MemoryRouter, Outlet, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AppSession } from '../../../src/core/account/session';
import { createI18n, type Locale } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { orgEntry, setLog } from '../../../src/core/store/slices/orgs';
import { setActiveOrg } from '../../../src/core/store/slices/session';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { type Paged, RULE_DESCRIPTION_MAX, RULE_KIND } from '../../../src/core/work/automation';
import { WORK_MANAGEMENT } from '../../../src/core/work/features';
import { RESOLUTION_KIND, TOPIC_KEY_KIND, TYPE_KIND, WORKFLOW_KIND } from '../../../src/core/work/names';
import { TOPIC_KIND } from '../../../src/core/tasks/tickets';
import { I18nProvider } from '../../../src/ui/i18n';
import { useLaterPages, useReadableWorkgroups, useRuns } from '../../../src/ui/screens/automation/hooks';
import { nav } from '../../../src/ui/screens/automation/nav';
import { templateWords } from '../../../src/ui/screens/automation/parts';
import { routes } from '../../../src/ui/screens/automation/routes';
import {
  CONDITION_PREVIEW_CHARS,
  DESCRIPTION_PREVIEW_CHARS,
  RuleRunsScreen,
  RuleScreen,
} from '../../../src/ui/screens/automation/RuleScreen';
import {
  AutomationAllScreen,
  AutomationScreen,
  TopicAutomationAllScreen,
  TopicAutomationScreen,
} from '../../../src/ui/screens/automation/RulesScreen';
import { topicViews } from '../../../src/ui/screens/automation/topic-views';
import type { RuleWords } from '../../../src/ui/screens/automation/words';
import type { TopicViewContext } from '../../../src/ui/screens/topics/context';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { putSealed, sealed, setSwitch } from '../../core/work/fixtures';
import { taskRow, taskWorld, type TaskWorld } from '../../core/tasks/world';
import { appStandIn } from '../app-stand-in';
import { readOn } from '../reach';
import { WEB_DIR } from '../../helpers';
import { explained } from '../explained';

// a reader of two workgroups: the choice of the runs' workgroup is shown (`readableWorkgroups` of the log otherwise)
const readable = vi.hoisted(() => ({ extra: null as string | null, none: false }));
vi.mock('../../../src/core/tasks/overview', async (original) => {
  const module = await original<typeof import('../../../src/core/tasks/overview')>();
  return {
    ...module,
    readableWorkgroups: (...args: Parameters<typeof module.readableWorkgroups>) => {
      const found = readable.none ? [] : module.readableWorkgroups(...args);
      return readable.extra === null ? found : [...found, readable.extra];
    },
  };
});

// the sealing of an event, held while a test holds it (`hold`): the step between the build of a name event and its send
const sealing = vi.hoisted(() => ({ hold: null as Promise<void> | null, reached: 0, sealed: 0 }));
vi.mock('../../../src/core/crypto/event', async (original) => {
  const module = await original<typeof import('../../../src/core/crypto/event')>();
  return {
    ...module,
    sealEvent: async (...args: Parameters<typeof module.sealEvent>) => {
      const held = sealing.hold !== null;
      if (held) {
        sealing.reached += 1;
        await sealing.hold;
      }
      const event = await module.sealEvent(...args);
      if (held) sealing.sealed += 1;
      return event;
    },
  };
});

afterEach(() => {
  cleanup();
  readable.extra = null;
  readable.none = false;
  sealing.hold = null;
  sealing.reached = 0;
  sealing.sealed = 0;
});

/** A person the organization's verified log does not know: no right on its scope (invariant 16). */
const stranger = (t: World) =>
  t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-00000000beef' }));

/** Takes the reader's admin right only (the scope stays), or the scope as `stranger`; the answer gives it back. */
function revoke(t: World, what: 'scope' | 'admin'): () => void {
  if (what === 'scope') {
    const userId = t.store.getState().me.userId;
    stranger(t);
    return () => t.store.update('me', (me) => ({ ...me, userId }));
  }
  const log = orgEntry(t.store.getState().orgs, t.org).log!;
  const state = over(log.state, { isAdmin: () => false });
  setLog(t.store, t.org, over(log, { state }));
  return () => setLog(t.store, t.org, log);
}

/** `target` with the members `changed` replaced; every other member read from `target` itself (its own methods bound). */
function over<T extends object>(target: T, changed: Record<string, unknown>): T {
  return new Proxy(target, {
    get: (object, key) => {
      if (typeof key === 'string' && key in changed) return changed[key];
      const value: unknown = Reflect.get(object, key, object);
      return typeof value === 'function' ? (value as (...args: unknown[]) => unknown).bind(object) : value;
    },
  });
}

type World = TaskWorld & { readonly app: AppSession };

const TOPIC = '0190f000-0000-7000-8000-0000000c0001';
const OTHER_TOPIC = '0190f000-0000-7000-8000-0000000c0002';
const RULE = '0190f000-0000-7000-8000-0000000e0001';
const STATUS = '0190f000-0000-7000-8000-0000000f0001';
const RESOLUTION = '0190f000-0000-7000-8000-0000000f0002';
const FLOW = '0190f000-0000-7000-8000-0000000f0003';
const UNKNOWN = '0190f000-0000-7000-8000-0000000f0009';
const OWN = '0190f000-0000-7000-8000-0000000f0004';
const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER_WG = '0190f000-0000-7000-8000-0000000d0002';
const AT = '2026-12-23T08:00:00.000Z';
const id = (index: number) => `0190f000-0000-7000-8000-0000000a${String(index).padStart(4, '0')}`;
const runId = (index: number) => `0190f000-0000-7000-8000-0000000b${String(index).padStart(4, '0')}`;

async function world(options: { member?: boolean } = {}): Promise<World> {
  const t = await taskWorld({ member: options.member === true });
  setSwitch(t.store, true);
  setActiveOrg(t.store, t.org);
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 9000 }] }));
  return { ...t, app: appStandIn({ store: t.store, tasks: t.context }) };
}

const rule = (t: World, ref: string, extra: Record<string, unknown> = {}) => ({
  rule_id: ref,
  org_id: t.org,
  topic_id: null,
  trigger: { kind: 'children_done' },
  condition: {},
  actions: [{ kind: 'status', status: 'completed' }],
  state: 'enabled',
  version: 1,
  saved_by: t.me.id,
  saved_at: AT,
  created_by: t.me.id,
  created_at: AT,
  archived_by: null,
  archived_at: null,
  ...extra,
});
const run = (index: number, extra: Record<string, unknown> = {}) => ({
  run_id: runId(index),
  rule_id: RULE,
  rule_version: 1,
  task_id: TASK,
  trigger: 'children_done',
  outcome: 'done',
  depth: 0,
  at: AT,
  ...extra,
});
const TEMPLATES = [
  {
    template: 'children_done_parent_done',
    rule: {
      topic_id: null,
      trigger: { kind: 'children_done' },
      condition: {},
      actions: [{ kind: 'status', status: 'completed' }],
      enabled: true,
    },
  },
  {
    template: 'in_progress_without_agent_offer',
    rule: {
      topic_id: null,
      trigger: { kind: 'status_changed' },
      condition: { where: { field: 'status', op: '=', value: 'inProgress' } },
      actions: [{ kind: 'offer' }],
      enabled: true,
    },
  },
];

/** The hub of the rules: the live and the archived ones (pages of `page` rules), one rule, the catalog, the runs. */
function hub(
  t: World,
  options: {
    live?: unknown[];
    archived?: unknown[];
    page?: number;
    one?: unknown;
    runs?: unknown[];
    runsPage?: number;
    /** The hub's `total` of the runs on every page; absent: a hub of before the total (#2407). */
    runsTotal?: unknown;
    /** The hub's figures and `full` of every page; absent: a hub that names none. */
    figures?: { enabled: number; disabled: number; archived: number; live?: number };
    full?: boolean;
    /** The bound `full` names (`full_reason`); absent: a hub of before the reason. */
    fullReason?: 'live' | 'stored' | null;
  } = {},
) {
  const state = { live: options.live ?? [], archived: options.archived ?? [], one: options.one ?? rule(t, RULE) };
  const most = options.page ?? 200;
  const told = {
    ...(options.figures !== undefined && { figures: options.figures }),
    ...(options.full !== undefined && { full: options.full }),
    ...(options.fullReason !== undefined && { full_reason: options.fullReason }),
  };
  t.client.on(`GET /v1/orgs/${t.org}/rules`, (_body, target) => {
    const query = new URL(target, 'https://hub').searchParams;
    const list = query.get('archived') === 'true' ? state.archived : state.live;
    const page = Math.min(Number(query.get('limit')), most);
    const before = query.get('before');
    const from = before === null ? 0 : list.findIndex((item) => (item as { rule_id: string }).rule_id === before) + 1;
    const items = list.slice(from, from + page);
    const next = from + page < list.length ? (items.at(-1) as { rule_id: string }).rule_id : null;
    return { rules: items, next_before: next, ...told };
  });
  t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, () => ({ rule: state.one }));
  t.client.on(`GET /v1/orgs/${t.org}/rule-catalog`, () => ({
    catalog: {
      triggers: [],
      trigger_fields: [],
      actions: [],
      set_fields: [],
      notify_to: [],
      actor: [],
      actions_max: 10,
      templates: TEMPLATES,
    },
  }));
  const runs = options.runs ?? [];
  const runsPage = options.runsPage ?? 10;
  t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`, (_body, target) => {
    const query = new URL(target, 'https://hub').searchParams;
    const limit = Math.min(Number(query.get('limit')), runsPage);
    const before = query.get('before');
    const from = before === null ? 0 : runs.findIndex((item) => (item as { run_id: string }).run_id === before) + 1;
    const items = runs.slice(from, from + limit);
    return {
      runs: items,
      next_before: from + limit < runs.length ? (items.at(-1) as { run_id: string }).run_id : null,
      ...(options.runsTotal !== undefined && { total: options.runsTotal }),
    };
  });
  return state;
}

function names(t: World, entries: readonly (readonly [string, string, unknown])[], from = 100): void {
  putSealed(
    t.store,
    t.org,
    entries.map(([kind, ref, body], index) => sealed(t.org, from + index, kind, ref, body as Record<string, unknown>)),
  );
}

function locked(t: World, ref: string, seq = 90): void {
  const entry = sealed(t.org, seq, RULE_KIND, ref, null, 'locked');
  (entry.event as { header: Record<string, unknown> }).header.ref = ref;
  putSealed(t.store, t.org, [entry]);
}

const CONTEXT = (org: string): TopicViewContext => ({ org, topic: TOPIC, name: 'Payments', prefix: null });

function mount(t: World, path: string, locale: Locale = 'en') {
  const router = createMemoryRouter(
    [
      { path: '/o/:org/settings/automation', element: <AutomationScreen /> },
      { path: '/o/:org/settings/automation/all', element: <AutomationAllScreen /> },
      { path: '/o/:org/settings/automation/rules/:rule', element: <RuleScreen /> },
      { path: '/o/:org/settings/automation/rules/:rule/runs', element: <RuleRunsScreen /> },
      {
        path: '/o/:org/topics/:topic',
        element: <Outlet context={CONTEXT(t.org)} />,
        children: [
          { path: 'automation', element: <TopicAutomationScreen /> },
          { path: 'automation/all', element: <TopicAutomationAllScreen /> },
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

const org = (t: World) => `/o/${t.org}/settings/automation`;
const rulePage = (t: World) => `${org(t)}/rules/${RULE}`;
const ready = async (testId: string) =>
  waitFor(() => expect(screen.getByTestId(testId)).toHaveAttribute('data-read', 'true'));

/** Chooses an action of a rule's page that stands in its menu ("More actions"), opening the menu first when it is
 *  closed; a held entry is disabled, so the click does nothing. */
function tool(testId: string): void {
  if (screen.queryByTestId(testId) === null) fireEvent.click(screen.getByTestId('automation.rule.tools.more'));
  fireEvent.click(screen.getByTestId(testId));
}

describe('the registration of the automation pages', () => {
  it('registers its routes, its entry of the category Organization and its topic view', () => {
    expect(routes.map((route) => [route.path, route.handle])).toEqual([
      ['/o/:org/settings/automation', { feature: WORK_MANAGEMENT }],
      ['/o/:org/settings/automation/all', { feature: WORK_MANAGEMENT }],
      ['/o/:org/settings/automation/rules/:rule', { feature: WORK_MANAGEMENT }],
      ['/o/:org/settings/automation/rules/:rule/runs', { feature: WORK_MANAGEMENT }],
      ['/o/:org/topics/:topic/automation/all', { feature: WORK_MANAGEMENT }],
    ]);
    expect(routes[4]!.children).toHaveLength(1);
    expect(nav.map((entry) => [entry.id, entry.to, entry.category, entry.order])).toEqual([
      ['automation', '/o/:org/settings/automation', 'org', 63.73],
    ]);
    expect(topicViews.map((view) => [view.id, view.path, view.order, view.labelKey])).toEqual([
      ['automation', 'automation', 80, 'worknav.view.automation'],
    ]);
  });
});

describe('the organization page of the rules', () => {
  it('shows a member the figures and the newest ten rules, all it reads, without actions', async () => {
    const t = await world({ member: true });
    const live = Array.from({ length: 12 }, (_, index) =>
      rule(t, id(index), index % 3 === 0 ? { state: 'disabled' } : index === 1 ? { topic_id: TOPIC } : {}),
    );
    // the hub's figures, never a count of the rows the page holds (8 on and 4 off here; invariant 7)
    hub(t, { live, figures: { enabled: 1234, disabled: 56, archived: 7 }, full: false });
    names(t, [
      [RULE_KIND, id(1), { name: 'Done when merged' }],
      [TOPIC_KIND, TOPIC, { name: 'Payments' }],
    ]);
    mount(t, org(t));
    await ready('automation.org');
    expect(screen.getByTestId('automation.org.head')).toHaveTextContent('Automation');
    expect(screen.getByTestId('automation.org.overview.figure.enabled')).toHaveTextContent('1,234');
    expect(screen.getByTestId('automation.org.overview.figure.disabled')).toHaveTextContent('56');
    const items = screen.getAllByTestId('automation.org.list.item');
    expect(items).toHaveLength(10);
    // the order of the hub, whatever a rule's state: id(1) is the second one
    expect(screen.getByTestId('automation.org.newest')).toHaveTextContent('The newest 10 rules');
    expect(within(items[1]!).getByTestId('automation.rule.link')).toHaveTextContent('Done when merged');
    expect(within(items[1]!).getByTestId('automation.rule.facts')).toHaveTextContent(
      'The topic Payments · Switched on',
    );
    expect(within(items[2]!).getByTestId('automation.rule.link')).toHaveTextContent('Rule without a name');
    expect(within(items[2]!).getByTestId('automation.rule.facts')).toHaveTextContent('The whole organization');
    // a hub of before the total (`figures.live`): the way to the full list names no number, and the page counts none of
    // its own (neither its rows nor the sum of the hub's figures)
    expect(screen.queryByTestId('automation.org.overview.show-all')).toBeNull();
    const remainder = screen.getByTestId('automation.org.overview.remainder');
    expect(remainder).toHaveTextContent('Show all rules, the archived ones too');
    expect(remainder).not.toHaveTextContent(/[0-9]/);
    expect(remainder).toHaveAttribute('href', `${org(t)}/all`);
    expect(screen.queryByTestId('automation.new.open')).toBeNull();
    expect(screen.getByTestId('automation.org.readonly')).toBeInTheDocument();
    expect(t.client.of(`GET /v1/orgs/${t.org}/rules`)[0]!.target).not.toContain('archived');
    const asked = t.client.of(`GET /v1/orgs/${t.org}/rules`);
    const limits = asked.map((call) => new URL(call.target, 'https://hub').searchParams.get('limit'));
    expect(new Set(limits)).toEqual(new Set(['10']));
    expect(
      t.client.of(`GET /v1/scopes/${t.org}/events`).some((call) => call.target.includes('kinds=rule.profile')),
    ).toBe(true);
  });

  it('links "Show all {n}" with the hub\'s number of live rules, never a count of its own (C3)', async () => {
    const t = await world({ member: true });
    // the hub's total (345) is neither the page's rows (12) nor enabled + disabled (300 + 40)
    const live = Array.from({ length: 12 }, (_, index) => rule(t, id(index)));
    hub(t, { live, figures: { enabled: 300, disabled: 40, archived: 1660, live: 345 } });
    mount(t, org(t));
    await ready('automation.org');
    expect(screen.getAllByTestId('automation.org.list.item')).toHaveLength(10);
    const all = screen.getByTestId('automation.org.overview.show-all');
    expect(all).toHaveTextContent('Show all 345');
    expect(all).toHaveAttribute('data-total', '345');
    expect(all).toHaveAttribute('href', `${org(t)}/all`);
    // one link to the full list, which lists the archived rules too
    expect(screen.queryByTestId('automation.org.overview.remainder')).toBeNull();
    cleanup();
    // ten or fewer live rules: no number, the link to the full list with the archived ones
    const u = await world({ member: true });
    hub(u, { live: [rule(u, id(1))], figures: { enabled: 1, disabled: 0, archived: 5, live: 1 } });
    mount(u, `/o/${u.org}/topics/${TOPIC}/automation`, 'de');
    await ready('automation.topic');
    expect(screen.queryByTestId('automation.topic.overview.show-all')).toBeNull();
    expect(screen.queryByTestId('automation.topic.newest')).toBeNull();
    expect(screen.getByTestId('automation.topic.overview.remainder')).toHaveTextContent(
      'Alle Regeln, auch die archivierten',
    );
  });

  it('says an empty list to a member and to an admin, and links the archived ones', async () => {
    const t = await world({ member: true });
    hub(t);
    mount(t, org(t));
    await ready('automation.org');
    expect(screen.getByTestId('automation.org.empty')).toHaveTextContent('There is no rule yet.');
    expect(screen.getByTestId('automation.org.overview.remainder')).toHaveTextContent('the archived ones too');
    // what a rule is and whose rights it has stands behind the (i) of the heading
    expect(explained('automation.org.info')).toContain('the rights of the person who saved it last');
    cleanup();
    // `full` is the hub's, counted over the whole organization: a long list need not be full
    const w = await world();
    hub(w, { live: Array.from({ length: 200 }, (_, index) => rule(w, id(index))), full: false });
    mount(w, org(w));
    await ready('automation.org');
    expect(screen.queryByTestId('automation.org.full')).toBeNull();
    expect(screen.getByTestId('automation.new.open')).toBeInTheDocument();
    cleanup();
    const v = await world();
    hub(v);
    mount(v, org(v));
    await ready('automation.org');
    expect(screen.getByTestId('automation.org.empty')).toHaveTextContent('"New rule"');
  });

  it('says the bound of the organization the hub names, in one true sentence, and offers no new rule then', async () => {
    // `full` and `full_reason` are the hub's, of the whole organization (#2323): the stored bound counts the archived
    // rules too, so archiving frees no place there; a hub of before the reason is full without saying why
    const cases = [
      ['en', 'live', /has 200 rules that are not archived.*Archive one to add another/, null],
      ['de', 'live', /hat 200 Regeln, die nicht archiviert sind.*Archiviere eine/, null],
      [
        'en',
        'stored',
        /as many rules as the platform can store, the archived ones included.*No new rule/,
        /Archive|200/,
      ],
      [
        'de',
        'stored',
        /so viele Regeln, wie die Plattform speichern kann.*archivierten.*keine neue Regel/,
        /Archiviere|200/,
      ],
      ['en', undefined, /as many rules as the platform allows, so no new rule can be added now/, /Archive|200/],
      ['de', undefined, /so viele Regeln, wie die Plattform erlaubt.*keine neue Regel/, /Archiviere|200/],
    ] as const;
    for (const [locale, reason, words, not] of cases) {
      const t = await world();
      // 50 rules not archived and 1,950 archived: the stored bound, never the live one
      hub(t, {
        live: [rule(t, id(1))],
        figures: { enabled: 40, disabled: 10, archived: 1950 },
        full: true,
        ...(reason !== undefined && { fullReason: reason }),
      });
      mount(t, org(t), locale);
      await ready('automation.org');
      expect(screen.getByTestId('automation.org.full')).toHaveTextContent(words);
      if (not !== null) expect(screen.getByTestId('automation.org.full')).not.toHaveTextContent(not);
      expect(screen.queryByTestId('automation.new.open')).toBeNull();
      cleanup();
    }
  });

  it('tells an admin of an empty topic in a full organization why, without pointing to a hidden "New rule"', async () => {
    const t = await world();
    // the topic has no rule; the organization's bound is the hub's, never read from the topic's figures
    hub(t, { figures: { enabled: 0, disabled: 0, archived: 0 }, full: true, fullReason: 'live' });
    mount(t, `/o/${t.org}/topics/${TOPIC}/automation`);
    await ready('automation.topic');
    expect(screen.queryByTestId('automation.new.open')).toBeNull();
    expect(screen.getByTestId('automation.topic.empty')).toHaveTextContent('There is no rule yet.');
    expect(screen.getByTestId('automation.topic.empty')).not.toHaveTextContent('New rule');
    expect(explained('automation.topic.info')).toContain('The rules of this topic and of the whole organization');
    expect(screen.getByTestId('automation.topic.full')).toHaveTextContent('The organization has 200 rules');
  });

  it('shows the figures the hub names for a topic, and no figure where the hub names none', async () => {
    const t = await world({ member: true });
    hub(t, { live: [rule(t, id(1), { topic_id: TOPIC })], figures: { enabled: 9, disabled: 3, archived: 2 } });
    mount(t, `/o/${t.org}/topics/${TOPIC}/automation`);
    await ready('automation.topic');
    expect(screen.getByTestId('automation.topic.overview.figure.enabled')).toHaveTextContent('9');
    expect(screen.getByTestId('automation.topic.overview.figure.disabled')).toHaveTextContent('3');
    expect(t.client.of(`GET /v1/orgs/${t.org}/rules`)[0]!.target).toContain(`topic=${TOPIC}`);
    cleanup();
    // a hub of before the figures names none: the page counts nothing in their place, and offers a new rule
    const u = await world();
    hub(u, { live: [rule(u, id(1)), rule(u, id(2), { state: 'disabled' })] });
    mount(u, org(u));
    await ready('automation.org');
    expect(screen.getAllByTestId('automation.org.list.item')).toHaveLength(2);
    expect(screen.queryByTestId('automation.org.overview.figure.enabled')).toBeNull();
    expect(screen.queryByTestId('automation.org.overview.figure.disabled')).toBeNull();
    expect(screen.queryByTestId('automation.org.full')).toBeNull();
    expect(screen.getByTestId('automation.new.open')).toBeInTheDocument();
  });

  it('says a failed read with its reason, reads again, and keeps the list when a re-read fails', async () => {
    const t = await world();
    let fail = true;
    hub(t, { live: [rule(t, id(1))] });
    const list = t.client.on.bind(t.client);
    list(`GET /v1/orgs/${t.org}/rules`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { rules: [rule(t, id(1))], next_before: null };
    });
    mount(t, org(t));
    expect(await screen.findByTestId('automation.org.read.failed')).toBeInTheDocument();
    fail = false;
    fireEvent.click(within(screen.getByTestId('automation.org.read.failed')).getByRole('button'));
    await ready('automation.org');
    expect(screen.getAllByTestId('automation.org.list.item')).toHaveLength(1);
  });

  it('tells a reader without the organization scope that its configuration is not open', async () => {
    const t = await world();
    hub(t);
    stranger(t);
    const before = t.client.calls.length;
    mount(t, org(t));
    expect(await screen.findByTestId('automation.org.not-open')).toBeInTheDocument();
    // nothing of the organization is read for such a reader
    expect(t.client.calls.length).toBe(before);
  });
});

describe('the controls the volume gate waits for', () => {
  it('render on both landing pages with the volume data, as the volume spec names them', async () => {
    // `primary` of the two landing views of `e2e/volume/automation.spec.ts`, which cannot run on one core here: its
    // first control is the numbered link the volume data's 200 live rules show with the hub's total, its second the
    // link without a number of a hub of before the total; each must stand on its page, or the gate waits for a control
    // that never appears
    const spec = readFileSync(join(WEB_DIR, 'e2e/volume/automation.spec.ts'), 'utf8');
    const primary = new Map(
      [...spec.matchAll(/id: '(route:[^']+)',[\s\S]*?primary: ([\s\S]*?),\n\s*(?:also:|\}\))/g)].map((found) => [
        found[1]!,
        [...found[2]!.matchAll(/getByTestId\('([^']+)'\)/g)].map((id) => id[1]!),
      ]),
    );
    const views = [
      ['route:/o/:org/settings/automation', (t: World) => org(t), 'automation.org'],
      [
        'route:/o/:org/topics/:topic/automation',
        (t: World) => `/o/${t.org}/topics/${TOPIC}/automation`,
        'automation.topic',
      ],
    ] as const;
    for (const [route, path, testId] of views) {
      const controls = primary.get(route);
      expect(controls, route).toEqual([`${testId}.overview.show-all`, `${testId}.overview.remainder`]);
      const [numbered, plain] = controls!;
      for (const live of [200, undefined]) {
        const t = await world();
        hub(t, {
          live: Array.from({ length: 12 }, (_, index) => rule(t, id(index))),
          figures: { enabled: 150, disabled: 50, archived: 1800, ...(live !== undefined && { live }) },
        });
        mount(t, path(t));
        await ready(testId);
        const shown = live === undefined ? plain! : numbered!;
        const other = live === undefined ? numbered! : plain!;
        expect(screen.getByTestId(shown)).toHaveAttribute('href');
        expect(screen.queryByTestId(other)).toBeNull();
        if (live !== undefined) expect(screen.getByTestId(shown)).toHaveTextContent('Show all 200');
        cleanup();
      }
    }
  });
});

describe('a new rule', () => {
  it('saves a ready rule with its name, its description and the switch, and reads the page again', async () => {
    const t = await world();
    hub(t);
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    const dialog = await screen.findByTestId('automation.new');
    expect(within(dialog).getAllByTestId('automation.new.choice')).toHaveLength(2);
    const name = within(dialog).getByTestId('automation.dialog.name') as HTMLInputElement;
    expect(name.value).toBe('Sub-tasks done, parent done');
    // the name follows the choice until the person types one
    fireEvent.click(within(within(dialog).getAllByTestId('automation.new.choice')[1]!).getByRole('radio'));
    expect(name.value).toBe('In progress without an agent: offer an agent');
    fireEvent.change(name, { target: { value: '  Offer an agent  ' } });
    fireEvent.click(within(within(dialog).getAllByTestId('automation.new.choice')[0]!).getByRole('radio'));
    expect(name.value).toBe('  Offer an agent  ');
    fireEvent.click(within(within(dialog).getAllByTestId('automation.new.choice')[1]!).getByRole('radio'));
    fireEvent.change(within(dialog).getByTestId('automation.dialog.description'), { target: { value: 'Why.' } });
    fireEvent.click(within(dialog).getByTestId('automation.new.enabled'));
    t.client.on(`PUT /v1/orgs/${t.org}/rules/${'x'}`, () => null);
    const reads = t.client.of(`GET /v1/orgs/${t.org}/rules`).length;
    const topicReads = () =>
      t.client.of(`GET /v1/scopes/${t.org}/events`).filter((call) => call.target.includes(TOPIC_KIND)).length;
    const named = topicReads();
    let put: { target: string; body: unknown } | null = null;
    t.client.on('PUT', () => null);
    const original = t.client.request.bind(t.client);
    vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) => {
      if (method === 'PUT' && target.startsWith(`/v1/orgs/${t.org}/rules/`)) {
        put = { target, body: init?.body };
        const ref = target.split('/').at(-1)!;
        return { rule: rule(t, ref, { state: 'disabled', trigger: { kind: 'status_changed' } }) };
      }
      return original(method, target, init);
    });
    fireEvent.submit(within(dialog).getByTestId('automation.new.form'));
    await waitFor(() => expect(screen.queryByTestId('automation.new')).toBeNull());
    expect(put!.body).toEqual({
      topic_id: null,
      trigger: { kind: 'status_changed' },
      condition: { where: { field: 'status', op: '=', value: 'inProgress' } },
      actions: [{ kind: 'offer' }],
      enabled: false,
    });
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    expect(screen.getByTestId('automation.org.notice')).toHaveTextContent('The rule "Offer an agent" is saved.');
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/rules`).length).toBe(reads + 1));
    // the names of the topics are read again with the list after the write
    await waitFor(() => expect(topicReads()).toBe(named + 1));
  });

  it('refuses a name or a description out of the contract before anything is sent', async () => {
    const t = await world();
    hub(t);
    mount(t, org(t), 'de');
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    const dialog = await screen.findByTestId('automation.new');
    fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: 'x'.repeat(101) } });
    fireEvent.click(within(dialog).getByTestId('automation.new.save'));
    expect(within(dialog).getByTestId('automation.dialog.invalid')).toHaveTextContent('1 bis 100 Zeichen');
    expect(within(dialog).getByTestId('automation.dialog.name')).toHaveAttribute('aria-invalid', 'true');
    fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: 'Gut' } });
    fireEvent.change(within(dialog).getByTestId('automation.dialog.description'), {
      target: { value: 'x'.repeat(2001) },
    });
    fireEvent.click(within(dialog).getByTestId('automation.new.save'));
    expect(within(dialog).getByTestId('automation.dialog.invalid')).toHaveTextContent('höchstens 2000 Zeichen');
    expect(t.client.calls.some((call) => call.method === 'PUT')).toBe(false);
    fireEvent.click(within(dialog).getByTestId('automation.new.cancel'));
    expect(screen.queryByTestId('automation.new')).toBeNull();
    fireEvent.click(screen.getByTestId('automation.new.open'));
    fireEvent.keyDown(await screen.findByTestId('automation.new'), { key: 'Escape' });
    expect(screen.queryByTestId('automation.new')).toBeNull();
  });

  it('says a refused rule, keeps a stored rule whose name failed, and reads the page again when closed', async () => {
    const t = await world();
    hub(t);
    let refuse = true;
    let saved: Record<string, unknown> | null = null;
    const original = t.client.request.bind(t.client);
    vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) => {
      const own = target.startsWith(`/v1/orgs/${t.org}/rules/`) && !target.includes('?');
      if (method === 'PUT' && own) {
        if (refuse) throw new HubError('quota_exceeded', 413);
        const { enabled, ...spec } = (init as { body: Record<string, unknown> }).body;
        saved = { ...rule(t, target.split('/').at(-1)!), ...spec, state: enabled ? 'enabled' : 'disabled' };
        return { rule: saved };
      }
      if (method === 'GET' && own && saved !== null) return { rule: saved };
      if (method === 'POST' && target === '/v1/events') throw new HubError('forbidden', 403);
      return original(method, target, init);
    });
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    const dialog = await screen.findByTestId('automation.new');
    fireEvent.click(within(dialog).getByTestId('automation.new.save'));
    expect(await within(dialog).findByTestId('automation.new.failed')).toHaveTextContent('could not be saved');
    refuse = false;
    fireEvent.click(within(dialog).getByTestId('automation.new.save'));
    expect(await within(dialog).findByTestId('automation.new.stored')).toBeInTheDocument();
    expect(await within(dialog).findByTestId('automation.new.failed')).toHaveTextContent('its name could not be saved');
    const puts = vi.mocked(t.client.request).mock.calls.filter(([method]) => method === 'PUT');
    // the second save stored the rule; a third one reads it again and sends only the name again, never a second PUT
    fireEvent.click(within(dialog).getByTestId('automation.new.save'));
    await waitFor(() => expect(within(dialog).queryByTestId('automation.new.saving')).toBeNull());
    expect(vi.mocked(t.client.request).mock.calls.filter(([method]) => method === 'PUT')).toHaveLength(puts.length);
    const reads = t.client.of(`GET /v1/orgs/${t.org}/rules`).length;
    fireEvent.click(within(dialog).getByTestId('automation.new.cancel'));
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/rules`).length).toBe(reads + 1));
  });

  /** A hub that stores the rule a `PUT` sends and loses its answer; `change` then alters the stored rule as another
   *  admin would (by default it stays as stored). */
  function lostAnswer(t: World, change: (stored: Record<string, unknown>) => Record<string, unknown> = (s) => s) {
    const state: { stored: Record<string, unknown> | null } = { stored: null };
    const original = t.client.request.bind(t.client);
    vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) => {
      const own = target.startsWith(`/v1/orgs/${t.org}/rules/`) && !target.includes('?');
      if (method === 'PUT' && own) {
        const { enabled, ...spec } = (init as { body: Record<string, unknown> }).body;
        const stored = { ...rule(t, target.split('/').at(-1)!), ...spec, state: enabled ? 'enabled' : 'disabled' };
        state.stored = change(stored);
        throw new HubError('unavailable', 503);
      }
      if (method === 'GET' && own && state.stored !== null) return { rule: state.stored };
      return original(method, target, init);
    });
    return state;
  }
  const puts = (t: World) => vi.mocked(t.client.request).mock.calls.filter(([method]) => method === 'PUT');

  async function submitLost(t: World) {
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    const dialog = await screen.findByTestId('automation.new');
    const offer = within(dialog)
      .getAllByTestId('automation.new.choice')
      .find((choice) => choice.getAttribute('data-template') === 'in_progress_without_agent_offer')!;
    fireEvent.click(within(offer).getByRole('radio'));
    fireEvent.click(within(dialog).getByTestId('automation.new.enabled'));
    fireEvent.click(within(dialog).getByTestId('automation.new.save'));
    expect(await within(dialog).findByTestId('automation.new.failed')).toHaveTextContent('could not be saved');
    return dialog;
  }

  it('holds the submitted rule after a lost answer and announces only the rule that is stored', async () => {
    const t = await world();
    hub(t);
    const state = lostAnswer(t);
    const dialog = await submitLost(t);
    // the submission is held: no other ready rule, switch, name or description - only "Try again" or close
    expect(within(dialog).getByTestId('automation.new.held')).toHaveTextContent('exactly this rule');
    for (const choice of within(dialog).getAllByTestId('automation.new.choice')) {
      expect(within(choice).getByRole('radio')).toBeDisabled();
    }
    expect(within(dialog).getByTestId('automation.new.enabled')).toBeDisabled();
    expect(within(dialog).getByTestId('automation.dialog.name')).toBeDisabled();
    expect(within(dialog).getByTestId('automation.dialog.description')).toBeDisabled();
    expect(within(dialog).getByTestId('automation.new.save')).toHaveTextContent('Try again');
    fireEvent.click(within(dialog).getByTestId('automation.new.save'));
    await waitFor(() => expect(screen.queryByTestId('automation.new')).toBeNull());
    expect(puts(t)).toHaveLength(1);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    // the rule announced is the rule stored: the ready rule chosen, switched off as submitted
    expect(screen.getByTestId('automation.org.notice')).toHaveTextContent(
      'The rule "In progress without an agent: offer an agent" is saved.',
    );
    expect(state.stored).toMatchObject({
      trigger: { kind: 'status_changed' },
      actions: [{ kind: 'offer' }],
      state: 'disabled',
    });
  });

  const meanwhile: readonly (readonly [string, (stored: Record<string, unknown>) => Record<string, unknown>])[] = [
    ['changed', (stored) => ({ ...stored, version: 2, state: 'enabled' })],
    ['archived', (stored) => ({ ...stored, version: 2, state: 'archived', archived_at: AT })],
  ];
  for (const [what, change] of meanwhile) {
    it(`writes nothing more when the rule its lost save stored was ${what} meanwhile, and links the rule`, async () => {
      const t = await world();
      hub(t);
      const state = lostAnswer(t, change);
      const dialog = await submitLost(t);
      fireEvent.click(within(dialog).getByTestId('automation.new.save'));
      const changed = await within(dialog).findByTestId('automation.new.changed');
      expect(changed).toHaveTextContent('The rule exists and was changed');
      expect(within(changed).getByRole('link')).toHaveAttribute(
        'href',
        `/o/${t.org}/settings/automation/rules/${state.stored!.rule_id as string}`,
      );
      expect(within(dialog).queryByTestId('automation.new.save')).toBeNull();
      expect(puts(t)).toHaveLength(1);
      expect(t.client.of('POST /v1/events')).toHaveLength(0);
      expect(screen.queryByTestId('automation.org.notice')).toBeNull();
      const reads = t.client.of(`GET /v1/orgs/${t.org}/rules`).length;
      fireEvent.click(within(dialog).getByTestId('automation.new.cancel'));
      await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/rules`).length).toBe(reads + 1));
    });
  }

  /** A hub that stores and answers the rule a `PUT` sends and refuses its name events as unavailable while `refuse`;
   *  the test may alter `stored` as another admin would. */
  function nameLost(t: World) {
    const state: { stored: Record<string, unknown> | null; refuse: boolean } = { stored: null, refuse: true };
    const original = t.client.request.bind(t.client);
    vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) => {
      const own = target.startsWith(`/v1/orgs/${t.org}/rules/`) && !target.includes('?');
      if (method === 'PUT' && own) {
        const { enabled, ...spec } = (init as { body: Record<string, unknown> }).body;
        state.stored = { ...rule(t, target.split('/').at(-1)!), ...spec, state: enabled ? 'enabled' : 'disabled' };
        return { rule: state.stored };
      }
      if (method === 'GET' && own && state.stored !== null) return { rule: state.stored };
      if (method === 'POST' && target === '/v1/events' && state.refuse) throw new HubError('unavailable', 503);
      return original(method, target, init);
    });
    return state;
  }
  const events = (t: World) =>
    vi.mocked(t.client.request).mock.calls.filter(([method, target]) => method === 'POST' && target === '/v1/events');

  async function submitNameLost(t: World) {
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    const dialog = await screen.findByTestId('automation.new');
    fireEvent.click(within(dialog).getByTestId('automation.new.save'));
    expect(await within(dialog).findByTestId('automation.new.failed')).toHaveTextContent('its name could not be saved');
    expect(puts(t)).toHaveLength(1);
    expect(events(t)).toHaveLength(1);
    return dialog;
  }

  it('names a stored rule whose name failed when it still is the rule submitted', async () => {
    const t = await world();
    hub(t);
    const state = nameLost(t);
    const dialog = await submitNameLost(t);
    state.refuse = false;
    fireEvent.click(within(dialog).getByTestId('automation.new.save'));
    await waitFor(() => expect(screen.queryByTestId('automation.new')).toBeNull());
    expect(puts(t)).toHaveLength(1);
    expect(events(t)).toHaveLength(2);
    expect(screen.getByTestId('automation.org.notice')).toHaveTextContent('is saved.');
  });

  // the rule submitted here is switched on: another action is a change of it, archiving it another
  const meanwhileNamed: readonly (readonly [string, (stored: Record<string, unknown>) => Record<string, unknown>])[] = [
    ['changed', (stored) => ({ ...stored, version: 2, actions: [{ kind: 'offer' }] })],
    ['archived', (stored) => ({ ...stored, version: 2, state: 'archived', archived_at: AT })],
  ];
  for (const [what, change] of meanwhileNamed) {
    it(`names no stored rule whose name failed once it was ${what} meanwhile, and links the rule`, async () => {
      const t = await world();
      hub(t);
      const state = nameLost(t);
      const dialog = await submitNameLost(t);
      // another admin changes or archives the rule before the name is tried again
      state.stored = change(state.stored!);
      state.refuse = false;
      fireEvent.click(within(dialog).getByTestId('automation.new.save'));
      const changed = await within(dialog).findByTestId('automation.new.changed');
      expect(changed).toHaveTextContent('The rule exists and was changed');
      expect(within(changed).getByRole('link')).toHaveAttribute(
        'href',
        `/o/${t.org}/settings/automation/rules/${state.stored.rule_id as string}`,
      );
      expect(within(dialog).queryByTestId('automation.new.save')).toBeNull();
      expect(puts(t)).toHaveLength(1);
      expect(events(t)).toHaveLength(1);
      expect(screen.queryByTestId('automation.org.notice')).toBeNull();
      const reads = t.client.of(`GET /v1/orgs/${t.org}/rules`).length;
      fireEvent.click(within(dialog).getByTestId('automation.new.cancel'));
      await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/rules`).length).toBe(reads + 1));
    });
  }

  it('says a catalog that could not be read, asks once while the read is on its way, and drops a late answer', async () => {
    const t = await world();
    hub(t);
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/rule-catalog`, async () => {
      await gate;
      if (fail) throw new HubError('unavailable', 503);
      return { catalog: { templates: TEMPLATES } };
    });
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    expect(screen.getByTestId('automation.new.open')).toHaveTextContent('Loading the ready rules');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    await act(async () => release());
    // the failed read is the shared failed-read state with its reason and "Reload", never a notice that stays
    expect(await screen.findByTestId('automation.new.catalog.failed')).toHaveTextContent('could not be read');
    expect(screen.queryByTestId('automation.org.notice')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/rule-catalog`)).toHaveLength(1);
    fail = false;
    fireEvent.click(screen.getByTestId('automation.new.open'));
    expect(await screen.findByTestId('automation.new')).toBeInTheDocument();
    // the read that recovered took the failure away: cancelling the dialog returns to a page that reports none
    fireEvent.click(screen.getByTestId('automation.new.cancel'));
    expect(screen.queryByTestId('automation.new')).toBeNull();
    expect(screen.queryByTestId('automation.new.catalog.failed')).toBeNull();
    expect(screen.queryByText(/could not be read/)).toBeNull();
  });

  it('reads the catalog again with the Reload of its failed read, which leaves no failure behind', async () => {
    const t = await world();
    hub(t);
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/rule-catalog`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { catalog: { templates: TEMPLATES } };
    });
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    expect(await screen.findByTestId('automation.new.catalog.failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('automation.new.catalog.reload'));
    expect(await screen.findByTestId('automation.new')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('automation.new.cancel'));
    expect(screen.queryByTestId('automation.new.catalog.failed')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/rule-catalog`)).toHaveLength(2);
  });

  it('drops the answer of the catalog when the page went away', async () => {
    const t = await world();
    hub(t);
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`GET /v1/orgs/${t.org}/rule-catalog`, async () => {
      await gate;
      throw new HubError('unavailable', 503);
    });
    const router = mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    await act(async () => router.navigate('/elsewhere'));
    await act(async () => release());
    expect(screen.getByTestId('elsewhere')).toBeInTheDocument();
    cleanup();
    const u = await world();
    hub(u);
    let let_go = () => {};
    const later = new Promise<void>((resolve) => {
      let_go = resolve;
    });
    u.client.on(`GET /v1/orgs/${u.org}/rule-catalog`, async () => {
      await later;
      return { catalog: { templates: TEMPLATES } };
    });
    const second = mount(u, org(u));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    await act(async () => second.navigate('/elsewhere'));
    await act(async () => let_go());
    expect(screen.queryByTestId('automation.new')).toBeNull();
  });

  it('says a catalog without a ready rule instead of an empty dialog', async () => {
    const t = await world();
    hub(t);
    t.client.on(`GET /v1/orgs/${t.org}/rule-catalog`, () => ({ catalog: { templates: [] } }));
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    expect(await screen.findByTestId('automation.new.catalog.empty')).toHaveTextContent('no ready rule');
    expect(screen.queryByTestId('automation.new')).toBeNull();
  });

  it('sends a new rule once while it is on its way', async () => {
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
    const original = t.client.request.bind(t.client);
    vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) =>
      method === 'PUT' ? { rule: rule(t, target.split('/').at(-1)!) } : original(method, target, init),
    );
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    const dialog = await screen.findByTestId('automation.new');
    fireEvent.submit(within(dialog).getByTestId('automation.new.form'));
    expect(await within(dialog).findByTestId('automation.new.saving')).toBeInTheDocument();
    fireEvent.submit(within(dialog).getByTestId('automation.new.form'));
    await act(async () => release());
    await waitFor(() => expect(screen.queryByTestId('automation.new')).toBeNull());
    expect(vi.mocked(t.client.request).mock.calls.filter(([method]) => method === 'PUT')).toHaveLength(1);
  });

  it('names a ready rule the page does not know by its sentences', () => {
    const words = {
      trigger: () => 'When a task is created.',
      action: () => 'Tell the watchers.',
    } as unknown as RuleWords;
    const t = (key: string) => key;
    expect(
      templateWords(t, words, {
        template: 'later_rule',
        rule: {
          topic_id: null,
          trigger: { kind: 'task_created' },
          condition: {},
          actions: [{ kind: 'notify', to: 'watchers' }],
          enabled: true,
        },
      }),
    ).toEqual({ name: 'automation.template.other', what: 'When a task is created. Tell the watchers.' });
  });
});

describe('the full lists of the rules', () => {
  it('lists every rule with the archived ones page by page, and says a failed next page', async () => {
    const t = await world();
    const archived = Array.from({ length: 5 }, (_, index) =>
      rule(t, id(100 + index), { state: 'archived', archived_at: AT }),
    );
    hub(t, { live: [rule(t, id(1))], archived, page: 2 });
    mount(t, `${org(t)}/all`);
    await waitFor(() =>
      expect(screen.getByTestId('automation.org.all.page.read')).toHaveAttribute('data-read', 'true'),
    );
    expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(3);
    await screen.findByTestId('automation.org.all.page.rows.older');
    readOn('automation.org.all.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(5));
    const list = t.client.of(`GET /v1/orgs/${t.org}/rules`);
    expect(list.at(-1)!.target).toContain(`before=${id(101)}`);
    t.client.on(`GET /v1/orgs/${t.org}/rules`, () => {
      throw new HubError('unavailable', 503);
    });
    readOn('automation.org.all.page.rows');
    // the failed next page is said by the shared read state above the rows read before, with "Reload"
    const failed = await screen.findByTestId('automation.org.all.more.failed');
    expect(failed).toHaveTextContent('could not be read');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(5);
    hub(t, { live: [rule(t, id(1))], archived, page: 2 });
    fireEvent.click(screen.getByTestId('automation.org.all.more.reload'));
    await waitFor(() => expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(6));
    expect(screen.queryByTestId('automation.org.all.more.failed')).toBeNull();
  });

  it('reads every loaded page of the archived rules again, and shows them at once', async () => {
    const t = await world();
    const archived = Array.from({ length: 5 }, (_, index) =>
      rule(t, id(100 + index), { state: 'archived', archived_at: AT }),
    );
    hub(t, { live: [rule(t, id(1))], archived, page: 2 });
    mount(t, `${org(t)}/all`);
    await screen.findByTestId('automation.org.all.page.rows.older');
    readOn('automation.org.all.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(5));
    const later = () =>
      t.client.of(`GET /v1/orgs/${t.org}/rules`).filter((call) => call.target.includes('before=')).length;
    expect(later()).toBe(1);
    // the scope goes and comes back: the list is read again
    let back = () => {};
    act(() => (back = revoke(t, 'scope')));
    expect(await screen.findByTestId('automation.org.all.not-open')).toBeInTheDocument();
    act(() => back());
    await waitFor(() => expect(later()).toBe(2));
    await waitFor(() =>
      expect(screen.getByTestId('automation.org.all.page.read')).toHaveAttribute('data-read', 'true'),
    );
    expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(5);
    // and reading on goes on from there
    readOn('automation.org.all.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(6));
  });

  it('says an empty full list, a failed read and a reader without the scope', async () => {
    const t = await world();
    hub(t);
    mount(t, `${org(t)}/all`);
    expect(await screen.findByTestId('automation.org.all.empty')).toBeInTheDocument();
    cleanup();
    const u = await world();
    u.client.on(`GET /v1/orgs/${u.org}/rules`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(u, `${org(u)}/all`);
    expect(await screen.findByTestId('automation.org.all.read.failed')).toBeInTheDocument();
    cleanup();
    const v = await world();
    hub(v);
    stranger(v);
    mount(v, `${org(v)}/all`);
    expect(await screen.findByTestId('automation.org.all.not-open')).toBeInTheDocument();
  });
});

describe('a rule archived between the two reads of a full list', () => {
  /** A hub whose `n`-th answer of the live and of the archived rules (from 0) is `answer(archived, n)`. */
  function interleaved(t: World, answer: (archived: boolean, n: number) => Record<string, unknown>) {
    const asked = { live: 0, archived: 0 };
    t.client.on(`GET /v1/orgs/${t.org}/rules`, (_body, target) => {
      const archived = new URL(target, 'https://hub').searchParams.get('archived') === 'true';
      const n = archived ? asked.archived++ : asked.live++;
      return { next_before: null, ...answer(archived, n) };
    });
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, () => ({ rule: rule(t, RULE) }));
    return asked;
  }
  const shown = () => screen.getAllByTestId('automation.org.all.item').map((item) => item.getAttribute('data-rule'));
  const loaded = () =>
    waitFor(() => expect(screen.getByTestId('automation.org.all.page.read')).toHaveAttribute('data-read', 'true'));

  it('shows a rule both answers name once, as the archived one', async () => {
    const t = await world();
    const gone = id(7);
    // the live rules were read before the rule was archived, the archived ones after: both name it (a hub of before the
    // figures, so nothing tells the reads apart)
    interleaved(t, (archived) =>
      archived
        ? { rules: [rule(t, gone, { state: 'archived', archived_at: AT })] }
        : { rules: [rule(t, id(1)), rule(t, gone)] },
    );
    mount(t, `${org(t)}/all`);
    await loaded();
    expect(shown()).toEqual([id(1), gone]);
    const row = screen.getAllByTestId('automation.org.all.item')[1]!;
    expect(within(row).getByTestId('automation.rule.facts')).toHaveTextContent('Archived');
  });

  it('reads both again once when their figures differ, so a rule neither answer named is shown', async () => {
    const t = await world();
    const gone = id(7);
    const before = { enabled: 2, disabled: 0, archived: 0, live: 2 };
    const after = { enabled: 1, disabled: 0, archived: 1, live: 1 };
    // the archived rules were read before the rule was archived, the live ones after: neither names it, and their
    // figures differ; the second reads agree
    const asked = interleaved(t, (archived, n) =>
      n > 0
        ? archived
          ? { rules: [rule(t, gone, { state: 'archived', archived_at: AT })], figures: after }
          : { rules: [rule(t, id(1))], figures: after }
        : archived
          ? { rules: [], figures: before }
          : { rules: [rule(t, id(1))], figures: after },
    );
    mount(t, `${org(t)}/all`);
    await waitFor(() => expect(shown()).toEqual([id(1), gone]));
    await loaded();
    expect(asked).toEqual({ live: 2, archived: 2 });
  });

  it('reads again at most once, however often the figures differ, and then shows no list', async () => {
    const t = await world();
    const gone = id(7);
    const asked = interleaved(t, (archived, n) =>
      archived
        ? {
            rules: [rule(t, gone, { state: 'archived', archived_at: AT })],
            figures: { enabled: 1, disabled: 0, archived: 1 + n, live: 1 },
          }
        : { rules: [rule(t, id(1)), rule(t, gone)], figures: { enabled: 2, disabled: 0, archived: 0, live: 2 } },
    );
    mount(t, `${org(t)}/all`);
    expect(await screen.findByTestId('automation.org.all.read.failed')).toHaveAttribute(
      'data-code',
      'rules_inconsistent',
    );
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(asked).toEqual({ live: 2, archived: 2 });
    expect(screen.queryAllByTestId('automation.org.all.item')).toHaveLength(0);
  });

  /** Rule A archived across the first two reads (the live ones read before, the archived ones after), rule B across
   *  the second two (the archived ones read before, the live ones after): the second pair names neither B row and its
   *  figures differ again; a third pair, read on request, agrees. */
  function twoArchives(t: World) {
    const [a, b] = [id(7), id(8)];
    const gone = (ref: string) => rule(t, ref, { state: 'archived', archived_at: AT });
    const three = { enabled: 3, disabled: 0, archived: 0, live: 3 };
    const two = { enabled: 2, disabled: 0, archived: 1, live: 2 };
    const one = { enabled: 1, disabled: 0, archived: 2, live: 1 };
    const asked = interleaved(t, (archived, n) => {
      if (n === 0)
        return archived
          ? { rules: [gone(a)], figures: two }
          : { rules: [rule(t, id(1)), rule(t, a), rule(t, b)], figures: three };
      if (n === 1) return archived ? { rules: [gone(a)], figures: two } : { rules: [rule(t, id(1))], figures: one };
      return archived ? { rules: [gone(a), gone(b)], figures: one } : { rules: [rule(t, id(1))], figures: one };
    });
    return { a, b, asked };
  }

  it('publishes no list whose second reads differ again, says so calmly, and reads it again on request', async () => {
    const t = await world();
    const { a, b, asked } = twoArchives(t);
    mount(t, `${org(t)}/all`);
    const failed = await screen.findByTestId('automation.org.all.read.failed');
    expect(failed).toHaveAttribute('data-code', 'rules_inconsistent');
    expect(failed).toHaveTextContent('The rules changed while they were read');
    // B is in neither answer of the second pair: no list is shown as complete
    expect(screen.queryAllByTestId('automation.org.all.item')).toHaveLength(0);
    expect(asked).toEqual({ live: 2, archived: 2 });
    fireEvent.click(within(failed).getByTestId('automation.org.all.read.reload'));
    await waitFor(() => expect(shown()).toEqual([id(1), a, b]));
    expect(asked).toEqual({ live: 3, archived: 3 });
  });

  it('says a list it could not read consistently in German', async () => {
    const t = await world();
    twoArchives(t);
    mount(t, `${org(t)}/all`, 'de');
    expect(await screen.findByTestId('automation.org.all.read.failed')).toHaveTextContent(
      'Die Regeln haben sich beim Lesen geändert',
    );
  });
});

describe('the automation of a topic', () => {
  it('shows the rules of the topic and of the organization, and saves a new rule for the topic', async () => {
    const t = await world();
    hub(t, { live: [rule(t, id(1), { topic_id: TOPIC }), rule(t, id(2))] });
    names(t, [[TOPIC_KIND, TOPIC, { name: 'Payments' }]]);
    mount(t, `/o/${t.org}/topics/${TOPIC}/automation`);
    await ready('automation.topic');
    expect(screen.getByTestId('automation.topic.head')).toHaveTextContent('Automation of Payments');
    expect(t.client.of(`GET /v1/orgs/${t.org}/rules`)[0]!.target).toContain(`topic=${TOPIC}`);
    expect(screen.getAllByTestId('automation.topic.list.item')).toHaveLength(2);
    const original = t.client.request.bind(t.client);
    let body: unknown = null;
    vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) => {
      if (method === 'PUT') {
        body = init?.body;
        return { rule: rule(t, target.split('/').at(-1)!, { topic_id: TOPIC }) };
      }
      return original(method, target, init);
    });
    fireEvent.click(screen.getByTestId('automation.new.open'));
    const dialog = await screen.findByTestId('automation.new');
    expect(dialog).toHaveTextContent('New rule for this topic');
    fireEvent.submit(within(dialog).getByTestId('automation.new.form'));
    await waitFor(() => expect(screen.queryByTestId('automation.new')).toBeNull());
    expect(body).toMatchObject({ topic_id: TOPIC, enabled: true });
  });

  it('lists the topic full list with its way back', async () => {
    const t = await world();
    hub(t, { live: [rule(t, id(1), { topic_id: OTHER_TOPIC })] });
    mount(t, `/o/${t.org}/topics/${TOPIC}/automation/all`, 'de');
    await waitFor(() => expect(screen.getAllByTestId('automation.topic.all.item')).toHaveLength(1));
    // a topic whose name is not known here is said in words
    expect(screen.getByTestId('automation.rule.facts')).toHaveTextContent(
      'Ein Thema, dessen Name hier nicht bekannt ist',
    );
    expect(screen.getByText('Zurück zur Automatisierung des Themas')).toBeInTheDocument();
    expect(t.client.of(`GET /v1/orgs/${t.org}/rules`).some((call) => call.target.includes(`topic=${TOPIC}`))).toBe(
      true,
    );
  });
});

describe('the page of a rule', () => {
  it('says a rule with every kind of action and condition in words', async () => {
    const t = await world({ member: true });
    hub(t, {
      one: rule(t, RULE, {
        topic_id: TOPIC,
        trigger: { kind: 'field_changed', field: 'urgency' },
        condition: {
          actor: 'person',
          where: {
            and: [
              { field: 'topic', op: '=', value: TOPIC },
              { field: 'workflow_status', op: '=', value: STATUS },
            ],
          },
        },
        actions: [
          { kind: 'status', status: 'inProgress' },
          { kind: 'status', status_id: STATUS },
          { kind: 'status', status_id: UNKNOWN },
          { kind: 'assign', to: 'actor' },
          { kind: 'assign', to: 'nobody' },
          { kind: 'field', field: 'urgency', value: 'high' },
          { kind: 'field', field: 'resolution_id', value: RESOLUTION },
          { kind: 'field', field: 'estimate_seconds', value: 9000 },
          { kind: 'field', field: 'due_date', value: null },
          { kind: 'offer' },
        ],
        version: 3,
      }),
    });
    names(t, [
      [RULE_KIND, RULE, { name: 'Busy work', description: 'Line one\nline two' }],
      [TOPIC_KIND, TOPIC, { name: 'Payments' }],
      [WORKFLOW_KIND, FLOW, { name: 'Flow', statuses: { [STATUS]: 'Review' }, transitions: {} }],
      [RESOLUTION_KIND, RESOLUTION, { name: 'Fixed' }],
    ]);
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    expect(screen.getByTestId('automation.rule.head')).toHaveTextContent('Busy work');
    // what only an admin does is not said to a member
    expect(screen.queryByTestId('automation.rule.edit-later')).toBeNull();
    expect(screen.getByTestId('automation.runs.scope')).toHaveTextContent('a workgroup you read');
    expect(explained('automation.runs.info')).toContain('Every run is recorded');
    expect(screen.getByTestId('automation.rule.description')).toHaveTextContent('Line one');
    expect(screen.getByTestId('automation.rule.scope')).toHaveTextContent('The topic Payments');
    expect(screen.getByTestId('automation.rule.trigger')).toHaveTextContent(
      'When the field "Priority" of a task changes.',
    );
    expect(screen.getByTestId('automation.rule.condition')).toHaveTextContent(
      'Only when a person or their agent with full access caused the change.Only when the task matches the query: topic = Payments AND workflow_status = Review',
    );
    const actions = within(screen.getByTestId('automation.rule.actions')).getAllByRole('listitem');
    expect(actions.map((item) => item.textContent)).toEqual([
      'Move the task to "In progress".',
      'Move the task to "Review".',
      'Move the task to a status whose name is not known here.',
      'Assign the task to the person who caused the change.',
      'Take the task from its assignee.',
      'Set the field "Priority" to "High".',
      'Set the field "Resolution" to "Fixed".',
      'Set the field "Original estimate" to "2 h 30 min".',
      'Clear the field "Due date".',
      'Offer to start an agent on the task. The platform starts nothing by itself.',
    ]);
    expect(screen.getByTestId('automation.rule.saved')).toHaveTextContent('version 3');
    expect(screen.queryByTestId('automation.rule.tools')).toBeNull();
  });

  it('shows a long description as a bounded preview and the whole text only on request (C2)', async () => {
    const t = await world({ member: true });
    hub(t);
    // the longest description the contract takes, in the most lines: 1,000 lines of one character
    const whole = Array.from({ length: 1000 }, (_, index) => String(index % 10)).join('\n');
    expect([...whole]).toHaveLength(RULE_DESCRIPTION_MAX - 1);
    names(t, [[RULE_KIND, RULE, { name: 'Long', description: whole }]]);
    mount(t, rulePage(t), 'de');
    await ready('automation.rule.page');
    const preview = screen.getByTestId('automation.rule.description');
    // one line of at most the preview's characters, the whole text not on the page while it is closed
    expect([...preview.textContent!].length).toBeLessThanOrEqual(DESCRIPTION_PREVIEW_CHARS + 1);
    expect(preview.textContent).toMatch(/^0 1 2 3 4 5 6 7 8 9 0 .*…$/);
    expect(preview.className).not.toContain('pre-line');
    const more = screen.getByTestId('automation.rule.description.more');
    expect(more).toHaveAttribute('data-open', 'false');
    const toggle = screen.getByTestId('automation.rule.description.more.toggle');
    expect(toggle).toHaveTextContent('Ganze Beschreibung zeigen');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByTestId('automation.rule.description.more.panel')).toBeEmptyDOMElement();
    fireEvent.click(toggle);
    const panel = screen.getByTestId('automation.rule.description.more.panel');
    expect(panel.querySelector('p')!.textContent).toBe(whole);
    expect(panel.querySelector('p')!.className).toContain('whitespace-pre-line');
  });

  it('shows a description of one short line as it is, without a way to more', async () => {
    const t = await world({ member: true });
    hub(t);
    names(t, [[RULE_KIND, RULE, { name: 'Short', description: 'Closes the parent when its children are done.' }]]);
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    expect(screen.getByTestId('automation.rule.description')).toHaveTextContent(
      /^Closes the parent when its children are done\.$/,
    );
    expect(screen.queryByTestId('automation.rule.description.more')).toBeNull();
  });

  it('says the other actions, conditions and triggers in German, with names not known here in words', async () => {
    const t = await world({ member: true });
    hub(t, {
      one: rule(t, RULE, {
        topic_id: UNKNOWN,
        trigger: { kind: 'field_changed', field: 'later_field' },
        condition: {
          actor: t.me.id,
          where: {
            and: [
              { field: 'assignee', op: 'in', values: [UNKNOWN, t.me.id] },
              { field: 'own_type', op: 'in', values: [OWN, UNKNOWN] },
              { field: 'resolution', op: '=', value: UNKNOWN },
              { field: 'sprint', op: '=', value: UNKNOWN },
            ],
          },
        },
        actions: [
          { kind: 'assign', to: t.me.id },
          { kind: 'field', field: 'topic_id', value: UNKNOWN },
          { kind: 'field', field: 'topic_id', value: TOPIC },
          { kind: 'field', field: 'resolution_id', value: UNKNOWN },
          { kind: 'field', field: 'sprint_id', value: UNKNOWN },
          { kind: 'field', field: 'points', value: 5 },
          { kind: 'field', field: 'start_date', value: '2026-12-24' },
          { kind: 'watch', who: 'actor' },
          { kind: 'notify', to: 'watchers' },
          { kind: 'notify', to: t.me.id },
        ],
      }),
    });
    names(t, [
      [TOPIC_KIND, TOPIC, { name: 'Payments' }],
      [TYPE_KIND, OWN, { name: 'Spike' }],
    ]);
    const profile = sealed(t.org, 50, 'member.profile', t.me.id, { display_name: 'Bob' });
    putSealed(t.store, t.org, [{ ...profile, header: { ...profile.header!, author: t.me.id } }]);
    mount(t, rulePage(t), 'de');
    await ready('automation.rule.page');
    expect(screen.getByTestId('automation.rule.no-name')).toHaveTextContent('noch keinen Namen');
    expect(screen.getByTestId('automation.rule.scope')).toHaveTextContent(
      'Ein Thema, dessen Name hier nicht bekannt ist',
    );
    expect(screen.getByTestId('automation.rule.trigger')).toHaveTextContent('"later_field"');
    expect(screen.getByTestId('automation.rule.condition')).toHaveTextContent('die Änderung verursacht hat');
    // the query's sentence is longer than the preview: its whole text is behind "Ganze Bedingung zeigen" (C2)
    fireEvent.click(screen.getByTestId('automation.rule.condition.more.toggle'));
    expect(screen.getByTestId('automation.rule.condition.more.panel')).toHaveTextContent(
      'assignee IN ((hier nicht bekannt), Bob) AND own_type IN (Spike, (hier nicht bekannt)) AND resolution = (hier nicht bekannt) AND sprint = (hier nicht bekannt)',
    );
    const actions = within(screen.getByTestId('automation.rule.actions')).getAllByRole('listitem');
    expect(actions.map((item) => item.textContent)).toEqual([
      'Den Task dieser Person zuweisen: Bob.',
      'Das Feld "Thema" auf "ein Thema, dessen Name hier nicht bekannt ist" setzen.',
      'Das Feld "Thema" auf "Payments" setzen.',
      'Das Feld "Lösung" auf "eine Lösung, deren Name hier nicht bekannt ist" setzen.',
      'Das Feld "Sprint" auf "ein gewählter Sprint" setzen.',
      'Das Feld "Story Points" auf "5" setzen.',
      'Das Feld "Startdatum" auf "24. Dez. 2026" setzen.',
      'Die Person, die die Änderung verursacht hat, als Beobachter hinzufügen.',
      'Die Beobachter benachrichtigen.',
      'Diese Person benachrichtigen: Bob.',
    ]);
  });

  it('says a day as the reader writes it, and one that is no day as the hub sent it', async () => {
    const t = await world({ member: true });
    hub(t, {
      one: rule(t, RULE, {
        actions: [
          { kind: 'field', field: 'due_date', value: '2026-12-24' },
          { kind: 'field', field: 'due_date', value: '2026-13-40' },
        ],
      }),
    });
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    const actions = within(screen.getByTestId('automation.rule.actions')).getAllByRole('listitem');
    expect(actions[0]).toHaveTextContent('Dec 24, 2026');
    expect(actions[1]).toHaveTextContent('to "2026-13-40"');
  });

  it('says both estimates with their seconds, zero and whole minutes and hours, in the reader language', async () => {
    const values = [1, 90, 0, 60, 3600, 3661, 9000, 36_000_000];
    const actions = values.map((value, index) => ({
      kind: 'field',
      field: index % 2 === 0 ? 'estimate_seconds' : 'remaining_seconds',
      value,
    }));
    const said = {
      en: ['1 s', '1 min 30 s', '0 min', '1 min', '1 h', '1 h 1 min 1 s', '2 h 30 min', '10,000 h'],
      de: [
        '1 Sek.',
        '1 Min. 30 Sek.',
        '0 Min.',
        '1 Min.',
        '1 Std.',
        '1 Std. 1 Min. 1 Sek.',
        '2 Std. 30 Min.',
        '10.000 Std.',
      ],
    } as const;
    const field = {
      en: ['Original estimate', 'Remaining estimate'],
      de: ['Ursprüngliche Schätzung', 'Verbleibende Schätzung'],
    } as const;
    for (const locale of ['en', 'de'] as const) {
      const t = await world({ member: true });
      hub(t, { one: rule(t, RULE, { actions }) });
      mount(t, rulePage(t), locale);
      await ready('automation.rule.page');
      const items = within(screen.getByTestId('automation.rule.actions')).getAllByRole('listitem');
      expect(items.map((item) => item.textContent)).toEqual(
        said[locale].map((words, index) =>
          locale === 'en'
            ? `Set the field "${field.en[index % 2]}" to "${words}".`
            : `Das Feld "${field.de[index % 2]}" auf "${words}" setzen.`,
        ),
      );
      cleanup();
    }
  });

  it('says a rule without a condition, one whose actor is nobody, and a locked name', async () => {
    const t = await world({ member: true });
    hub(t);
    locked(t, RULE);
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    expect(screen.getByTestId('automation.rule.condition')).toHaveTextContent('Always.');
    expect(screen.getByTestId('automation.rule.head')).toHaveTextContent('Name not readable here');
    expect(screen.getByTestId('automation.rule.no-name')).toHaveTextContent('cannot be read in this browser');
    cleanup();
    const u = await world({ member: true });
    hub(u, {
      one: rule(u, RULE, {
        condition: { actor: 'nobody' },
        actions: [
          { kind: 'watch', who: u.me.id },
          { kind: 'assign', to: u.me.id },
        ],
      }),
    });
    mount(u, rulePage(u));
    await ready('automation.rule.page');
    expect(screen.getByTestId('automation.rule.condition')).toHaveTextContent(
      'Only when no person caused the change (the platform, the agent of a session or a rule did).',
    );
    const actions = within(screen.getByTestId('automation.rule.actions')).getAllByRole('listitem');
    expect(actions[0]).toHaveTextContent(/^Add this person as a watcher: .+\.$/);
    expect(actions[1]).toHaveTextContent(/^Assign the task to this person: .+\.$/);
  });

  it('says an unknown rule, a failed read with its stale state, and a reader without the scope', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, () => {
      throw new HubError('not_found', 404);
    });
    mount(t, rulePage(t));
    expect(await screen.findByTestId('automation.rule.unknown')).toBeInTheDocument();
    expect(screen.getByTestId('automation.rule.head')).toHaveTextContent('Rule');
    cleanup();
    const u = await world();
    u.client.on(`GET /v1/orgs/${u.org}/rules/${RULE}`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(u, rulePage(u));
    expect(await screen.findByTestId('automation.rule.read.failed')).toBeInTheDocument();
    cleanup();
    const v = await world();
    hub(v);
    stranger(v);
    mount(v, rulePage(v));
    expect(await screen.findByTestId('automation.rule.not-open')).toBeInTheDocument();
  });

  it('changes the name and description of a rule, refuses one out of contract, and says a refused and a locked write', async () => {
    const t = await world();
    hub(t);
    names(t, [[RULE_KIND, RULE, { name: 'Old', description: 'Old text' }]]);
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    tool('automation.rule.rename');
    let dialog = await screen.findByTestId('automation.profile');
    expect((within(dialog).getByTestId('automation.dialog.description') as HTMLTextAreaElement).value).toBe('Old text');
    fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: '' } });
    fireEvent.click(within(dialog).getByTestId('automation.profile.save'));
    expect(within(dialog).getByTestId('automation.dialog.invalid')).toBeInTheDocument();
    fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: 'New' } });
    fireEvent.change(within(dialog).getByTestId('automation.dialog.description'), {
      target: { value: 'x'.repeat(2001) },
    });
    fireEvent.click(within(dialog).getByTestId('automation.profile.save'));
    expect(within(dialog).getByTestId('automation.dialog.invalid')).toHaveTextContent('2000');
    fireEvent.change(within(dialog).getByTestId('automation.dialog.description'), { target: { value: '' } });
    t.client.on('POST /v1/events', () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.submit(within(dialog).getByTestId('automation.profile.form'));
    expect(await within(dialog).findByTestId('automation.profile.failed')).toHaveTextContent('could not be saved');
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 9001 }] }));
    fireEvent.submit(within(dialog).getByTestId('automation.profile.form'));
    await waitFor(() => expect(screen.queryByTestId('automation.profile')).toBeNull());
    expect(screen.getByTestId('automation.rule.notice')).toHaveTextContent('"New" are saved');
    // a newest name this browser cannot open cannot be replaced here
    locked(t, RULE, 9500);
    tool('automation.rule.rename');
    dialog = await screen.findByTestId('automation.profile');
    fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: 'Other' } });
    fireEvent.submit(within(dialog).getByTestId('automation.profile.form'));
    expect(await within(dialog).findByTestId('automation.profile.failed')).toHaveAttribute('data-code', 'locked');
    fireEvent.click(within(dialog).getByTestId('automation.profile.cancel'));
    expect(screen.queryByTestId('automation.profile')).toBeNull();
  });

  it('changes a name that has no description, once while it is on its way', async () => {
    const t = await world();
    hub(t);
    names(t, [[RULE_KIND, RULE, { name: 'Only a name' }]]);
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on('POST /v1/events', async () => {
      await gate;
      return { results: [{ scope_id: t.org, scope_seq: 9001 }] };
    });
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    expect(screen.queryByTestId('automation.rule.description')).toBeNull();
    tool('automation.rule.rename');
    const dialog = await screen.findByTestId('automation.profile');
    expect((within(dialog).getByTestId('automation.dialog.description') as HTMLTextAreaElement).value).toBe('');
    fireEvent.submit(within(dialog).getByTestId('automation.profile.form'));
    expect(await within(dialog).findByTestId('automation.profile.saving')).toBeInTheDocument();
    fireEvent.submit(within(dialog).getByTestId('automation.profile.form'));
    await act(async () => release());
    await waitFor(() => expect(screen.queryByTestId('automation.profile')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
  });

  it('shows the rule when the names of its actions cannot be read', async () => {
    const t = await world({ member: true });
    hub(t, { one: rule(t, RULE, { actions: [{ kind: 'status', status_id: STATUS }] }) });
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      if (['workflow.profile', 'resolution.profile', 'topic.profile'].some((kind) => target.includes(kind))) {
        throw new HubError('unavailable', 503);
      }
      return { events: [], next_before: null };
    });
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    expect(screen.getByTestId('automation.rule.actions')).toHaveTextContent('a status whose name is not known here');
    // the failed read of the names is said above the page, never swallowed (06-web.md 12.1g)
    expect(screen.getByTestId('automation.names.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('automation.names.reload')).toBeInTheDocument();
  });

  it('offers no switch: an admin renames and archives a rule, and the page writes no stored rule whole', async () => {
    for (const state of ['enabled', 'disabled'] as const) {
      const t = await world();
      hub(t, { one: rule(t, RULE, { state }) });
      mount(t, rulePage(t));
      await ready('automation.rule.page');
      const tools = screen.getByTestId('automation.rule.tools');
      // the versioned switch (`POST …/switch` with the version, #2277) comes with its own pull request: until then the
      // page offers none, so no write can replace another admin's save
      expect(within(tools).queryByTestId('automation.rule.switch')).toBeNull();
      expect(screen.queryByText(/^Switch (on|off)$/)).toBeNull();
      fireEvent.click(within(tools).getByTestId('automation.rule.tools.more'));
      const menu = screen.getByTestId('automation.rule.tools.menu');
      expect(within(menu).getByTestId('automation.rule.rename')).toBeInTheDocument();
      expect(within(menu).getByTestId('automation.rule.archive')).toBeInTheDocument();
      expect(screen.getByTestId('automation.rule.state')).toHaveAttribute('data-state', state);
      // what the page does not offer is said with the tool that does it
      expect(screen.getByTestId('automation.rule.edit-later')).toHaveTextContent('with the agent tool');
      expect(t.client.calls.filter((call) => call.method === 'PUT')).toHaveLength(0);
      cleanup();
    }
  });

  it('keeps the archive apart from the harmless actions, in the destructive group of the menu (C13)', async () => {
    const t = await world();
    hub(t);
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    const tools = screen.getByTestId('automation.rule.tools');
    // the head's group stands at the page's left edge on a phone: its menu opens from the group's start there
    expect(tools).toHaveAttribute('data-flips-start', 'true');
    // no action stands beside the menu: neither the archive nor the name, and no switch
    expect(within(tools).queryByTestId('automation.rule.switch')).toBeNull();
    expect(within(tools).queryByTestId('automation.rule.archive')).toBeNull();
    expect(within(tools).queryByTestId('automation.rule.rename')).toBeNull();
    fireEvent.click(within(tools).getByTestId('automation.rule.tools.more'));
    const menu = screen.getByTestId('automation.rule.tools.menu');
    expect(within(menu).getByTestId('automation.rule.rename')).toHaveAttribute('data-destructive', 'false');
    const destructive = within(menu).getByTestId('automation.rule.tools.destructive');
    expect(within(destructive).getByTestId('automation.rule.archive')).toHaveAttribute('data-destructive', 'true');
    expect(within(destructive).queryByTestId('automation.rule.rename')).toBeNull();
    // the archive keeps its confirmation
    fireEvent.click(within(destructive).getByTestId('automation.rule.archive'));
    expect(await screen.findByTestId('automation.archive')).toHaveTextContent('cannot be switched on again');
    expect(t.client.of(`POST /v1/orgs/${t.org}/rules/${RULE}/archive`)).toHaveLength(0);
  });

  it('archives a rule after its confirmation, and says a refused archive', async () => {
    const t = await world();
    const state = hub(t);
    t.client.on(`POST /v1/orgs/${t.org}/rules/${RULE}/archive`, () => {
      state.one = rule(t, RULE, { state: 'archived', archived_at: AT });
      return { rule: state.one };
    });
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    tool('automation.rule.archive');
    let dialog = await screen.findByTestId('automation.archive');
    fireEvent.click(within(dialog).getByTestId('automation.archive.cancel'));
    expect(screen.queryByTestId('automation.archive')).toBeNull();
    tool('automation.rule.archive');
    dialog = await screen.findByTestId('automation.archive');
    fireEvent.click(within(dialog).getByTestId('automation.archive.confirm'));
    await waitFor(() => expect(screen.getByTestId('automation.rule.notice')).toHaveTextContent('is archived'));
    await ready('automation.rule.page');
    expect(screen.getByTestId('automation.rule.state')).toHaveAttribute('data-state', 'archived');
    cleanup();
    const u = await world();
    hub(u);
    u.client.on(`POST /v1/orgs/${u.org}/rules/${RULE}/archive`, () => {
      throw new HubError('forbidden', 403);
    });
    mount(u, rulePage(u));
    await ready('automation.rule.page');
    // held while the page reads: a click on a held action does nothing
    tool('automation.rule.archive');
    fireEvent.click(within(await screen.findByTestId('automation.archive')).getByTestId('automation.archive.confirm'));
    await waitFor(() =>
      expect(screen.getByTestId('automation.rule.notice')).toHaveTextContent('could not be archived'),
    );
  });

  it('holds the name and the archive while the page reads again', async () => {
    const t = await world();
    hub(t);
    let release = () => {};
    let gate = Promise.resolve();
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, async () => {
      await gate;
      return { rule: rule(t, RULE) };
    });
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    tool('automation.rule.rename');
    const dialog = await screen.findByTestId('automation.profile');
    fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: 'Named' } });
    fireEvent.submit(within(dialog).getByTestId('automation.profile.form'));
    await waitFor(() => expect(screen.queryByTestId('automation.profile')).toBeNull());
    tool('automation.rule.rename');
    expect(screen.getByTestId('automation.rule.rename')).toBeDisabled();
    expect(screen.queryByTestId('automation.profile')).toBeNull();
    tool('automation.rule.archive');
    expect(screen.queryByTestId('automation.archive')).toBeNull();
    await act(async () => release());
    await ready('automation.rule.page');
    expect(t.client.of(`PUT /v1/orgs/${t.org}/rules/${RULE}`)).toHaveLength(0);
  });

  it('holds the name while an archive and its re-read are on their way, and sends no name for the archived rule', async () => {
    const t = await world();
    const state = hub(t);
    // the page writes one kind of event, the rule's sealed name and description (rule.profile)
    const profiles = () => t.client.of('POST /v1/events').length;
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 9001 }] }));
    let archived = () => {};
    t.client.on(`POST /v1/orgs/${t.org}/rules/${RULE}/archive`, async () => {
      await new Promise<void>((resolve) => {
        archived = resolve;
      });
      state.one = rule(t, RULE, { state: 'archived', archived_at: AT });
      return { rule: state.one };
    });
    let reread = () => {};
    let gate = Promise.resolve();
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, async () => {
      await gate;
      return { rule: state.one };
    });
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    gate = new Promise<void>((resolve) => {
      reread = resolve;
    });
    tool('automation.rule.archive');
    fireEvent.click(within(await screen.findByTestId('automation.archive')).getByTestId('automation.archive.confirm'));
    // the archive is on its way: the name is held like the archive
    await waitFor(() => expect(t.client.of(`POST /v1/orgs/${t.org}/rules/${RULE}/archive`)).toHaveLength(1));
    if (screen.queryByTestId('automation.rule.rename') === null) {
      fireEvent.click(screen.getByTestId('automation.rule.tools.more'));
    }
    expect(screen.getByTestId('automation.rule.rename')).toBeDisabled();
    fireEvent.click(screen.getByTestId('automation.rule.rename'));
    expect(screen.queryByTestId('automation.profile')).toBeNull();
    // the archive answered, its re-read has not: the hub's answer is the state shown, with no action
    await act(async () => archived());
    await waitFor(() => expect(screen.getByTestId('automation.rule.notice')).toHaveTextContent('is archived'));
    expect(screen.getByTestId('automation.rule.state')).toHaveAttribute('data-state', 'archived');
    expect(screen.queryByTestId('automation.rule.tools')).toBeNull();
    expect(screen.queryByTestId('automation.profile')).toBeNull();
    await act(async () => reread());
    await ready('automation.rule.page');
    expect(screen.queryByTestId('automation.rule.tools')).toBeNull();
    expect(screen.queryByTestId('automation.profile')).toBeNull();
    expect(profiles()).toBe(0);
  });

  it('closes an open name dialog when a re-read finds the rule archived, and sends nothing', async () => {
    const t = await world();
    const state = hub(t);
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 9001 }] }));
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    // a refused archive reads again, and that read fails: the rule shown is the last one read, and editable
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { rule: state.one };
    });
    t.client.on(`POST /v1/orgs/${t.org}/rules/${RULE}/archive`, () => {
      throw new HubError('forbidden', 403);
    });
    tool('automation.rule.archive');
    fireEvent.click(within(await screen.findByTestId('automation.archive')).getByTestId('automation.archive.confirm'));
    await waitFor(() => expect(screen.getByTestId('automation.rule.stale.failed')).toBeInTheDocument());
    tool('automation.rule.rename');
    const dialog = await screen.findByTestId('automation.profile');
    fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: 'Late' } });
    // meanwhile another admin archived it: the next read finds it archived
    fail = false;
    state.one = rule(t, RULE, { state: 'archived', archived_at: AT });
    fireEvent.click(screen.getByTestId('automation.rule.stale.reload'));
    await ready('automation.rule.page');
    expect(screen.getByTestId('automation.rule.state')).toHaveAttribute('data-state', 'archived');
    await waitFor(() => expect(screen.queryByTestId('automation.profile')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('keeps an archive the hub confirmed when the re-read fails: no action is offered and no name is sent', async () => {
    const t = await world();
    hub(t);
    t.client.on('POST /v1/events', () => ({ results: [{ scope_id: t.org, scope_seq: 9001 }] }));
    t.client.on(`POST /v1/orgs/${t.org}/rules/${RULE}/archive`, () => ({
      rule: rule(t, RULE, { state: 'archived', archived_at: AT }),
    }));
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    // the archive is done; the read after it fails, so the last read rule is still the enabled one
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, () => {
      throw new HubError('unavailable', 503);
    });
    tool('automation.rule.archive');
    fireEvent.click(within(await screen.findByTestId('automation.archive')).getByTestId('automation.archive.confirm'));
    await waitFor(() => expect(screen.getByTestId('automation.rule.stale.failed')).toBeInTheDocument());
    expect(screen.getByTestId('automation.rule.notice')).toHaveTextContent('is archived');
    // the hub's answer of the archive is the state shown: no switch, no name, no archive
    expect(screen.getByTestId('automation.rule.state')).toHaveAttribute('data-state', 'archived');
    expect(screen.getByTestId('automation.rule.archived')).toBeInTheDocument();
    expect(screen.queryByTestId('automation.rule.edit-later')).toBeNull();
    expect(screen.queryByTestId('automation.rule.tools')).toBeNull();
    expect(screen.queryByTestId('automation.rule.rename')).toBeNull();
    // the dialog closed itself and the menu it came from is gone: the focus is on the notice of the archive
    expect(screen.queryByTestId('automation.archive')).toBeNull();
    expect(document.activeElement).toBe(screen.getByTestId('automation.rule.notice'));
    // a reload that fails again keeps it so
    fireEvent.click(screen.getByTestId('automation.rule.stale.reload'));
    await waitFor(() => expect(screen.getByTestId('automation.rule.stale.failed')).toBeInTheDocument());
    expect(screen.queryByTestId('automation.rule.tools')).toBeNull();
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('shows a long condition as a bounded preview and the whole expression only on request (C2)', async () => {
    const t = await world({ member: true });
    // the longest list one clause takes (`MAX_VALUES` of the hub's query language), each a topic with a long name
    const topics = Array.from(
      { length: 100 },
      (_, index) => `0190f000-0000-7000-8000-0000000c${String(index + 100).padStart(4, '0')}`,
    );
    hub(t, {
      one: rule(t, RULE, { condition: { actor: 'person', where: { field: 'topic', op: 'in', values: topics } } }),
    });
    names(
      t,
      topics.map(
        (ref, index) => [TOPIC_KIND, ref, { name: `${'Topic with a long name '.repeat(4)}${index}` }] as const,
      ),
    );
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    const condition = screen.getByTestId('automation.rule.condition');
    const lines = within(condition).getAllByTestId('automation.rule.condition.line');
    // the actor's sentence as it is, the query as one line of at most the preview's characters, ended by "…"
    expect(lines[0]).toHaveTextContent(/^Only when a person or their agent with full access caused the change\.$/);
    expect([...lines[1]!.textContent!].length).toBeLessThanOrEqual(CONDITION_PREVIEW_CHARS + 1);
    expect(lines[1]!.textContent).toMatch(/^Only when the task matches the query: topic IN \(.*…$/);
    // the whole expression - about 10,000 characters - is not on the page while it is closed
    expect([...condition.textContent!].length).toBeLessThan(400);
    const toggle = within(condition).getByTestId('automation.rule.condition.more.toggle');
    expect(toggle).toHaveTextContent('Show the whole condition');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(condition).getByTestId('automation.rule.condition.more.panel')).toBeEmptyDOMElement();
    fireEvent.click(toggle);
    const panel = within(condition).getByTestId('automation.rule.condition.more.panel');
    expect(panel).toHaveTextContent('Only when a person or their agent with full access caused the change.');
    // a name with spaces is quoted, as the query field writes it
    expect(panel.textContent).toContain(`topic IN ("${'Topic with a long name '.repeat(4)}0", `);
    expect(panel.textContent).toContain(`"${'Topic with a long name '.repeat(4)}99")`);
    expect([...panel.textContent!].length).toBeGreaterThan(9000);
  });

  it('says a long condition in German with its way to the whole expression', async () => {
    const t = await world({ member: true });
    // topics whose names are not known here: each is "(hier nicht bekannt)"
    const values = Array.from(
      { length: 100 },
      (_, index) => `0190f000-0000-7000-8000-0000000c${String(index + 300).padStart(4, '0')}`,
    );
    hub(t, { one: rule(t, RULE, { condition: { where: { field: 'topic', op: 'in', values } } }) });
    mount(t, rulePage(t), 'de');
    await ready('automation.rule.page');
    expect(screen.getByTestId('automation.rule.condition.more.toggle')).toHaveTextContent('Ganze Bedingung zeigen');
  });

  it('shows a short condition as it is, without a way to more', async () => {
    const t = await world({ member: true });
    hub(t, { one: rule(t, RULE, { condition: { where: { field: 'status', op: '=', value: 'inProgress' } } }) });
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    expect(screen.getByTestId('automation.rule.condition')).toHaveTextContent(
      /^Only when the task matches the query: status = inProgress$/,
    );
    expect(screen.queryByTestId('automation.rule.condition.more')).toBeNull();
  });
});

describe('the reads of a rule after a write and at a revisit (06-web.md 12.1g, 12.2a)', () => {
  for (const write of ['rename', 'archive'] as const) {
    it(`reads the runs again after the ${write} of the rule`, async () => {
      const t = await world();
      const runs = [run(0)];
      const state = hub(t, { runs });
      t.client.on(`POST /v1/orgs/${t.org}/rules/${RULE}/archive`, () => {
        state.one = rule(t, RULE, { state: 'archived', archived_at: AT });
        return { rule: state.one };
      });
      names(t, [[RULE_KIND, RULE, { name: 'Old' }]]);
      mount(t, rulePage(t));
      await ready('automation.rule.page');
      expect(await screen.findAllByTestId('automation.runs.list.item')).toHaveLength(1);
      const asked = t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`).length;
      // the rule ran meanwhile: the hub holds a newer run, which the read after the write shows
      runs.unshift(run(1));
      if (write === 'rename') {
        tool('automation.rule.rename');
        const dialog = await screen.findByTestId('automation.profile');
        fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: 'New' } });
        fireEvent.submit(within(dialog).getByTestId('automation.profile.form'));
        await waitFor(() => expect(screen.queryByTestId('automation.profile')).toBeNull());
      } else {
        tool('automation.rule.archive');
        fireEvent.click(
          within(await screen.findByTestId('automation.archive')).getByTestId('automation.archive.confirm'),
        );
        await waitFor(() => expect(screen.getByTestId('automation.rule.notice')).toHaveTextContent('is archived'));
      }
      await ready('automation.rule.page');
      await waitFor(() => expect(screen.getAllByTestId('automation.runs.list.item')).toHaveLength(2));
      expect(
        within(screen.getAllByTestId('automation.runs.list.item')[0]!).getByTestId('automation.run'),
      ).toHaveAttribute('data-run', runId(1));
      expect(t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`)).toHaveLength(asked + 1);
    });
  }

  /** A hub whose events answer the names of `current` as they are now: the stand-in puts what it answers into the
   *  store, as the reader does with the events it opens. */
  function currentNames(t: World, current: { topic: string; status: string; resolution: string }) {
    let seq = 200;
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      if (target.includes(TOPIC_KIND)) names(t, [[TOPIC_KIND, TOPIC, { name: current.topic }]], (seq += 1));
      if (target.includes(WORKFLOW_KIND)) {
        names(
          t,
          [[WORKFLOW_KIND, FLOW, { name: 'Flow', statuses: { [STATUS]: current.status }, transitions: {} }]],
          (seq += 1),
        );
      }
      if (target.includes(RESOLUTION_KIND)) {
        names(t, [[RESOLUTION_KIND, RESOLUTION, { name: current.resolution }]], (seq += 1));
      }
      return { events: [], next_before: null };
    });
  }

  it('reads the names a rule shows again at every visit, so a name changed between visits is the new one', async () => {
    const t = await world({ member: true });
    hub(t, {
      one: rule(t, RULE, {
        topic_id: TOPIC,
        actions: [
          { kind: 'status', status_id: STATUS },
          { kind: 'field', field: 'resolution_id', value: RESOLUTION },
        ],
      }),
    });
    const current = { topic: 'Payments', status: 'Review', resolution: 'Fixed' };
    currentNames(t, current);
    const router = mount(t, rulePage(t));
    await ready('automation.rule.page');
    await waitFor(() => expect(screen.getByTestId('automation.rule.scope')).toHaveTextContent('The topic Payments'));
    expect(screen.getByTestId('automation.rule.actions')).toHaveTextContent('Move the task to "Review".');
    expect(screen.getByTestId('automation.rule.actions')).toHaveTextContent('Set the field "Resolution" to "Fixed".');
    await act(async () => router.navigate('/elsewhere'));
    // another member renames the topic, the status and the resolution before the next visit
    Object.assign(current, { topic: 'Billing', status: 'Checked', resolution: 'Solved' });
    await act(async () => router.navigate(rulePage(t)));
    await ready('automation.rule.page');
    await waitFor(() => expect(screen.getByTestId('automation.rule.scope')).toHaveTextContent('The topic Billing'));
    expect(screen.getByTestId('automation.rule.actions')).toHaveTextContent('Move the task to "Checked".');
    expect(screen.getByTestId('automation.rule.actions')).toHaveTextContent('Set the field "Resolution" to "Solved".');
  });

  it('reads the names of the topics again at every visit of the list of rules', async () => {
    const t = await world({ member: true });
    hub(t, { live: [rule(t, RULE, { topic_id: TOPIC })] });
    const current = { topic: 'Payments', status: 'Review', resolution: 'Fixed' };
    currentNames(t, current);
    const router = mount(t, org(t));
    await ready('automation.org');
    await waitFor(() => expect(screen.getByTestId('automation.rule.facts')).toHaveTextContent('The topic Payments'));
    await act(async () => router.navigate('/elsewhere'));
    current.topic = 'Billing';
    await act(async () => router.navigate(org(t)));
    await ready('automation.org');
    await waitFor(() => expect(screen.getByTestId('automation.rule.facts')).toHaveTextContent('The topic Billing'));
  });

  it('reads no name for a reader without the organization scope at a visit', async () => {
    const t = await world();
    hub(t);
    stranger(t);
    mount(t, rulePage(t));
    expect(await screen.findByTestId('automation.rule.not-open')).toBeInTheDocument();
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)).toHaveLength(0);
  });
});

describe('every read of the pages side by side, at every visit and after every write (06-web.md 12.1g, 12.2a)', () => {
  const runsRoute = (t: World) => `GET /v1/orgs/${t.org}/rules/${RULE}/runs`;

  /** A hub whose events answer the name of the member who saved the rule (the reader) and of the reader's workgroup as
   *  they are now: the stand-in puts what it answers into the store, as the reader does with the events it opens. */
  function currentProfiles(t: World, current: { member: string; wg: string }) {
    let seq = 300;
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      if (target.includes('member.profile')) {
        const entry = sealed(t.org, (seq += 1), 'member.profile', t.me.id, { display_name: current.member });
        putSealed(t.store, t.org, [{ ...entry, header: { ...entry.header!, author: t.me.id } }]);
      }
      if (target.includes('wg.profile')) {
        const entry = sealed(t.org, (seq += 1), 'wg.profile', t.wg, { name: current.wg });
        putSealed(t.store, t.org, [{ ...entry, header: { ...entry.header!, wg: t.wg } }]);
      }
      return { events: [], next_before: null };
    });
  }

  /** Renames or archives the rule on its page and waits until the write is answered. */
  async function writeRule(write: 'rename' | 'archive') {
    if (write === 'rename') {
      tool('automation.rule.rename');
      const dialog = await screen.findByTestId('automation.profile');
      fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: 'New' } });
      fireEvent.submit(within(dialog).getByTestId('automation.profile.form'));
      await waitFor(() => expect(screen.queryByTestId('automation.profile')).toBeNull());
    } else {
      tool('automation.rule.archive');
      fireEvent.click(
        within(await screen.findByTestId('automation.archive')).getByTestId('automation.archive.confirm'),
      );
      await waitFor(() => expect(screen.getByTestId('automation.rule.notice')).toHaveTextContent('is archived'));
    }
  }

  /** A rule the hub archives when asked. */
  function archivable(t: World, state: { one: unknown }) {
    t.client.on(`POST /v1/orgs/${t.org}/rules/${RULE}/archive`, () => {
      state.one = rule(t, RULE, { state: 'archived', archived_at: AT });
      return { rule: state.one };
    });
  }

  const shownRuns = () =>
    screen
      .queryAllByTestId('automation.runs.list.item')
      .map((item) => within(item).getByTestId('automation.run').getAttribute('data-run'));

  it('reads the names of the members and the workgroups again at every visit of a rule and of its runs', async () => {
    readable.extra = OTHER_WG;
    const t = await world({ member: true });
    hub(t, { runs: [run(1)] });
    const current = { member: 'Ada', wg: 'Team A' };
    currentProfiles(t, current);
    const router = mount(t, rulePage(t));
    await ready('automation.rule.page');
    await waitFor(() => expect(screen.getByTestId('automation.rule.saved')).toHaveTextContent('Ada'));
    expect(screen.getByTestId('automation.runs.workgroup')).toHaveTextContent('Team A');
    await act(async () => router.navigate('/elsewhere'));
    // another member renames the reader and the workgroup before the next visit, without a live event
    Object.assign(current, { member: 'Bea', wg: 'Team B' });
    await act(async () => router.navigate(rulePage(t)));
    await ready('automation.rule.page');
    await waitFor(() => expect(screen.getByTestId('automation.rule.saved')).toHaveTextContent('Bea'));
    expect(screen.getByTestId('automation.runs.workgroup')).toHaveTextContent('Team B');
    current.wg = 'Team C';
    await act(async () => router.navigate(`${rulePage(t)}/runs`));
    await waitFor(() => expect(screen.getByTestId('automation.runs.page.workgroup')).toHaveTextContent('Team C'));
  });

  it('reads the names of the members and the workgroups again after a write of the rule', async () => {
    readable.extra = OTHER_WG;
    const t = await world();
    hub(t, { runs: [run(1)] });
    names(t, [[RULE_KIND, RULE, { name: 'Old' }]]);
    const current = { member: 'Ada', wg: 'Team A' };
    currentProfiles(t, current);
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    await waitFor(() => expect(screen.getByTestId('automation.rule.saved')).toHaveTextContent('Ada'));
    Object.assign(current, { member: 'Bea', wg: 'Team B' });
    await writeRule('rename');
    await ready('automation.rule.page');
    await waitFor(() => expect(screen.getByTestId('automation.rule.saved')).toHaveTextContent('Bea'));
    expect(screen.getByTestId('automation.runs.workgroup')).toHaveTextContent('Team B');
  });

  it('starts the read of the runs beside the reads of the rule and its names, not after them', async () => {
    const t = await world({ member: true });
    hub(t, { runs: [run(1)] });
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, async () => {
      await gate;
      return { rule: rule(t, RULE) };
    });
    t.client.on(`GET /v1/scopes/${t.org}/events`, async () => {
      await gate;
      return { events: [], next_before: null };
    });
    mount(t, rulePage(t));
    // the rule and its names are still on their way: the runs are asked for all the same
    await waitFor(() => expect(t.client.of(runsRoute(t))).toHaveLength(1));
    expect(t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}`)).toHaveLength(1);
    expect(screen.queryByTestId('automation.rule.facts')).toBeNull();
    await act(async () => release());
    await ready('automation.rule.page');
    expect(await screen.findAllByTestId('automation.runs.list.item')).toHaveLength(1);
    expect(t.client.of(runsRoute(t))).toHaveLength(1);
  });

  for (const write of ['rename', 'archive'] as const) {
    it(`keeps the runs read before while they are read again after the ${write}, and says a failed re-read above them`, async () => {
      const t = await world();
      const state = hub(t);
      archivable(t, state);
      names(t, [[RULE_KIND, RULE, { name: 'Old' }]]);
      const runs = [run(0)];
      let hold = false;
      let fail = false;
      let release = () => {};
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      t.client.on(runsRoute(t), async () => {
        if (hold) await gate;
        if (fail) throw new HubError('unavailable', 503);
        return { runs: [...runs], next_before: null };
      });
      mount(t, rulePage(t));
      await ready('automation.rule.page');
      await waitFor(() => expect(shownRuns()).toEqual([runId(0)]));
      const asked = t.client.of(runsRoute(t)).length;
      hold = true;
      fail = true;
      await writeRule(write);
      // while the runs are read again, the runs read before stay
      await waitFor(() => expect(t.client.of(runsRoute(t))).toHaveLength(asked + 1));
      expect(shownRuns()).toEqual([runId(0)]);
      expect(screen.queryByTestId('automation.runs.loading')).toBeNull();
      await act(async () => release());
      // the failed re-read is said above them with "Reload", never in their place
      expect(await screen.findByTestId('automation.runs.stale.failed')).toHaveAttribute('data-code', 'unavailable');
      expect(shownRuns()).toEqual([runId(0)]);
      expect(screen.queryByTestId('automation.runs.failed')).toBeNull();
      hold = false;
      fail = false;
      runs.unshift(run(1));
      fireEvent.click(screen.getByTestId('automation.runs.stale.reload'));
      await waitFor(() => expect(shownRuns()).toEqual([runId(1), runId(0)]));
      expect(screen.queryByTestId('automation.runs.stale.failed')).toBeNull();
    });
  }

  it('never keeps the runs of one workgroup for another', async () => {
    readable.extra = OTHER_WG;
    const t = await world();
    hub(t);
    names(t, [[RULE_KIND, RULE, { name: 'Old' }]]);
    let fail = false;
    let hold = false;
    const gate = new Promise<void>(() => {});
    t.client.on(runsRoute(t), async () => {
      if (hold) await gate;
      if (fail) throw new HubError('unavailable', 503);
      return { runs: [run(0)], next_before: null };
    });
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    await waitFor(() => expect(shownRuns()).toEqual([runId(0)]));
    fail = true;
    await writeRule('rename');
    expect(await screen.findByTestId('automation.runs.stale.failed')).toBeInTheDocument();
    hold = true;
    fireEvent.change(screen.getByTestId('automation.runs.workgroup'), { target: { value: OTHER_WG } });
    expect(await screen.findByTestId('automation.runs.loading')).toBeInTheDocument();
    expect(shownRuns()).toEqual([]);
    expect(screen.queryByTestId('automation.runs.stale.failed')).toBeNull();
  });

  it('says a failed read of the rule on the full list of its runs, keeps its runs and reads it again on request', async () => {
    const t = await world({ member: true });
    hub(t, { runs: [run(1)] });
    names(t, [[RULE_KIND, RULE, { name: 'Busy work' }]]);
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { rule: rule(t, RULE) };
    });
    mount(t, `${rulePage(t)}/runs`);
    expect(await screen.findByTestId('automation.runs.page.rule.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Runs of the rule');
    await waitFor(() => expect(screen.getAllByTestId('automation.runs.item')).toHaveLength(1));
    fail = false;
    fireEvent.click(screen.getByTestId('automation.runs.page.rule.reload'));
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Runs of Busy work'));
    expect(screen.queryByTestId('automation.runs.page.rule.failed')).toBeNull();
    expect(screen.getAllByTestId('automation.runs.item')).toHaveLength(1);
  });

  it('says a failed read of the names above each page, keeps what it shows and reads them again on request', async () => {
    const t = await world({ member: true });
    hub(t, {
      live: [rule(t, RULE, { topic_id: TOPIC })],
      one: rule(t, RULE, { topic_id: TOPIC, actions: [{ kind: 'status', status_id: STATUS }] }),
      runs: [run(1)],
    });
    let fail = true;
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      // the names of the rules themselves are read with the rules; every other name fails while `fail` holds
      if (fail && !target.includes(RULE_KIND)) throw new HubError('unavailable', 503);
      if (target.includes(WORKFLOW_KIND)) {
        names(t, [[WORKFLOW_KIND, FLOW, { name: 'Flow', statuses: { [STATUS]: 'Review' }, transitions: {} }]], 400);
      }
      return { events: [], next_before: null };
    });
    for (const [path, shown] of [
      [org(t), 'automation.org.list'],
      [rulePage(t), 'automation.rule.facts'],
      [`${rulePage(t)}/runs`, 'automation.runs.item'],
    ] as const) {
      fail = true;
      mount(t, path);
      expect(await screen.findByTestId('automation.names.failed')).toHaveAttribute('data-code', 'unavailable');
      await waitFor(() => expect(screen.getAllByTestId(shown).length).toBeGreaterThan(0));
      fail = false;
      fireEvent.click(screen.getByTestId('automation.names.reload'));
      await waitFor(() => expect(screen.queryByTestId('automation.names.failed')).toBeNull());
      if (path === rulePage(t)) {
        expect(screen.getByTestId('automation.rule.actions')).toHaveTextContent('Move the task to "Review".');
      }
      cleanup();
    }
  });
});

describe('the prefixes, the read state and "New rule" after a write, a re-read or a lost right', () => {
  const runsRoute = (t: World) => `GET /v1/orgs/${t.org}/rules/${RULE}/runs`;
  const pages = [
    ['the page of a rule', rulePage, 'automation.runs.list.item'],
    ['the full list of its runs', (t: World) => `${rulePage(t)}/runs`, 'automation.runs.item'],
  ] as const;

  for (const [where, path, shown] of pages) {
    it(`reads the key prefixes again at every visit of ${where}, so a stored task row shows a changed prefix`, async () => {
      const t = await world({ member: true });
      hub(t, { runs: [run(1)] });
      putTasks(t.store, [
        taskRow(t, { task_id: TASK, number: 7, key: { topic_id: TOPIC, number: 7 } }) as unknown as TaskRow,
      ]);
      const current = { prefix: 'OPS' };
      let seq = 500;
      t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
        if (decodeURIComponent(target).includes(TOPIC_KEY_KIND)) {
          names(t, [[TOPIC_KEY_KIND, TOPIC, { key: current.prefix, former_keys: [] }]], (seq += 1));
        }
        return { events: [], next_before: null };
      });
      const key = () => within(screen.getAllByTestId('automation.run')[0]!).queryByTestId('work.key');
      const router = mount(t, path(t));
      await waitFor(() => expect(key()).toHaveTextContent('OPS-7'));
      await act(async () => router.navigate('/elsewhere'));
      // another admin changes the topic's prefix before the next visit, without a live event
      current.prefix = 'SEC';
      await act(async () => router.navigate(path(t)));
      await waitFor(() => expect(key()).toHaveTextContent('SEC-7'));
    });

    it(`says a failed first read of the runs on ${where} with the shared read state, and its Reload hands the focus to the heading`, async () => {
      const t = await world({ member: true });
      hub(t, { runs: [run(1)] });
      let fail = true;
      t.client.on(runsRoute(t), () => {
        if (fail) throw new HubError('unavailable', 503);
        return { runs: [run(1)], next_before: null };
      });
      mount(t, path(t));
      expect(await screen.findByTestId('automation.runs.failed')).toHaveAttribute('data-code', 'unavailable');
      const reload = screen.getByTestId('automation.runs.reload');
      expect(reload).toHaveTextContent('Reload');
      // the keyboard's Reload: the button has the focus when it is pressed
      reload.focus();
      fail = false;
      fireEvent.click(reload);
      expect(await screen.findAllByTestId(shown)).toHaveLength(1);
      expect(screen.queryByTestId('automation.runs.failed')).toBeNull();
      await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { level: 1 })));
    });
  }

  it('holds "New rule" while the list is read again after a save, and offers none when the organization is full then', async () => {
    const t = await world();
    hub(t);
    const original = t.client.request.bind(t.client);
    vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) =>
      method === 'PUT' ? { rule: rule(t, target.split('/').at(-1)!) } : original(method, target, init),
    );
    mount(t, org(t));
    await ready('automation.org');
    // the keyboard's way: "New rule" has the focus when it opens the dialog, and gets it back when the dialog closes
    screen.getByTestId('automation.new.open').focus();
    fireEvent.click(screen.getByTestId('automation.new.open'));
    const dialog = await screen.findByTestId('automation.new');
    // the read after the save and a catalog asked meanwhile answer only when released: the saved rule was the last the
    // organization may hold, so the read after it says the organization is full
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`GET /v1/orgs/${t.org}/rules`, async () => {
      await gate;
      return { rules: [rule(t, RULE)], next_before: null, full: true, full_reason: 'live' };
    });
    t.client.on(`GET /v1/orgs/${t.org}/rule-catalog`, async () => {
      await gate;
      return { catalog: { templates: TEMPLATES } };
    });
    const catalogs = t.client.of(`GET /v1/orgs/${t.org}/rule-catalog`).length;
    fireEvent.submit(within(dialog).getByTestId('automation.new.form'));
    await waitFor(() => expect(screen.queryByTestId('automation.new')).toBeNull());
    // the save is answered, its re-read is not: "New rule" waits for it and asks for no catalog
    expect(screen.getByTestId('automation.new.open')).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    await act(async () => {});
    expect(t.client.of(`GET /v1/orgs/${t.org}/rule-catalog`)).toHaveLength(catalogs);
    await act(async () => release());
    await waitFor(() => expect(screen.getByTestId('automation.org.full')).toBeInTheDocument());
    expect(screen.queryByTestId('automation.new.open')).toBeNull();
    expect(screen.queryByTestId('automation.new')).toBeNull();
    // "New rule" went with the focus in it: the notice of the save takes it, never the page's body
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('automation.org.notice')));
    expect(screen.getByTestId('automation.org.notice')).toHaveTextContent('is saved');
  });

  it('opens no dialog from a catalog that answers after the reader lost the right to add a rule', async () => {
    const t = await world();
    hub(t);
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`GET /v1/orgs/${t.org}/rule-catalog`, async () => {
      await gate;
      return { catalog: { templates: TEMPLATES } };
    });
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    act(() => stranger(t));
    await act(async () => release());
    expect(await screen.findByTestId('automation.org.not-open')).toBeInTheDocument();
    expect(screen.queryByTestId('automation.new')).toBeNull();
  });

  it('says no failure of a catalog that fails after the reader lost the right to add a rule, also not later', async () => {
    const t = await world();
    hub(t);
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`GET /v1/orgs/${t.org}/rule-catalog`, async () => {
      await gate;
      throw new HubError('unavailable', 503);
    });
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    let back = () => {};
    act(() => (back = revoke(t, 'admin')));
    await waitFor(() => expect(screen.queryByTestId('automation.new.open')).toBeNull());
    await act(async () => release());
    expect(screen.queryByTestId('automation.new.catalog.failed')).toBeNull();
    // the right comes back: "New rule" is offered again, without the failure of the read before
    act(() => back());
    expect(await screen.findByTestId('automation.new.open')).toHaveTextContent('New rule');
    expect(screen.queryByTestId('automation.new.catalog.failed')).toBeNull();
    expect(screen.queryByTestId('automation.new')).toBeNull();
  });

  it('closes an unsubmitted dialog when the reader loses the right, and keeps a submitted one to recover it', async () => {
    const t = await world();
    hub(t);
    mount(t, org(t));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    await screen.findByTestId('automation.new');
    act(() => stranger(t));
    await waitFor(() => expect(screen.queryByTestId('automation.new')).toBeNull());
    cleanup();
    // a creation without an answer may be stored: its dialog stays, held, so "Try again" recovers exactly it
    const u = await world();
    hub(u);
    const original = u.client.request.bind(u.client);
    vi.spyOn(u.client, 'request').mockImplementation(async (method, target, init) => {
      if (method === 'PUT') throw new HubError('unavailable', 503);
      return original(method, target, init);
    });
    mount(u, org(u));
    await ready('automation.org');
    fireEvent.click(screen.getByTestId('automation.new.open'));
    const dialog = await screen.findByTestId('automation.new');
    fireEvent.click(within(dialog).getByTestId('automation.new.save'));
    expect(await within(dialog).findByTestId('automation.new.held')).toBeInTheDocument();
    act(() => stranger(u));
    await act(async () => {});
    expect(screen.getByTestId('automation.new')).toBeInTheDocument();
    expect(within(screen.getByTestId('automation.new')).getByTestId('automation.new.held')).toBeInTheDocument();
    // without the access its recovery sends nothing - no creation, no read of the stored rule - and says why
    const sent = vi.mocked(u.client.request).mock.calls.length;
    fireEvent.click(within(screen.getByTestId('automation.new')).getByTestId('automation.new.save'));
    await act(async () => {});
    expect(
      vi
        .mocked(u.client.request)
        .mock.calls.slice(sent)
        .map(([method, target]) => `${method} ${target}`),
    ).toEqual([]);
    expect(within(screen.getByTestId('automation.new')).getByTestId('automation.new.no-access')).toBeInTheDocument();
    expect(within(screen.getByTestId('automation.new')).getByTestId('automation.new.save')).toHaveAttribute(
      'aria-disabled',
      'true',
    );
  });

  /** An answer of the hub that waits until the test opens it; `reached` counts the requests waiting for it. */
  function gated() {
    let open = () => {};
    const opened = new Promise<void>((resolve) => {
      open = resolve;
    });
    const gate = { on: false, reached: 0, opened, open };
    return gate;
  }
  const passGate = async (gate: ReturnType<typeof gated>) => {
    if (!gate.on) return;
    gate.reached += 1;
    await gate.opened;
  };
  const ownPuts = (t: World) => vi.mocked(t.client.request).mock.calls.filter(([method]) => method === 'PUT');
  const nameEvents = (t: World) =>
    vi.mocked(t.client.request).mock.calls.filter(([method, target]) => method === 'POST' && target === '/v1/events');
  const newFields = (dialog: HTMLElement) => [
    ...within(dialog)
      .getAllByTestId('automation.new.choice')
      .map((choice) => within(choice).getByRole('radio')),
    within(dialog).getByTestId('automation.new.enabled'),
    ...profileFields(dialog),
  ];
  const profileFields = (dialog: HTMLElement) => [
    within(dialog).getByTestId('automation.dialog.name'),
    within(dialog).getByTestId('automation.dialog.description'),
  ];

  for (const what of ['scope', 'admin'] as const) {
    it(`sends no creation once the ${what} is lost while the read before it is on its way, and saves once it is back`, async () => {
      const t = await world();
      hub(t);
      const gate = gated();
      const original = t.client.request.bind(t.client);
      vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) => {
        const own = target.startsWith(`/v1/orgs/${t.org}/rules/`) && !target.includes('?');
        if (method === 'GET' && own) {
          await passGate(gate);
          throw new HubError('not_found', 404);
        }
        if (method === 'PUT' && own) return { rule: rule(t, target.split('/').at(-1)!) };
        return original(method, target, init);
      });
      mount(t, org(t));
      await ready('automation.org');
      fireEvent.click(screen.getByTestId('automation.new.open'));
      const dialog = await screen.findByTestId('automation.new');
      gate.on = true;
      fireEvent.click(within(dialog).getByTestId('automation.new.save'));
      await waitFor(() => expect(gate.reached).toBe(1));
      let back = () => {};
      act(() => {
        back = revoke(t, what);
      });
      gate.on = false;
      await act(async () => gate.open());
      await waitFor(() => expect(within(dialog).queryByTestId('automation.new.saving')).toBeNull());
      // the read was on its way and is answered; the creation after it is not sent, and nothing of it can be changed
      expect(ownPuts(t)).toHaveLength(0);
      expect(within(dialog).queryByTestId('automation.new.failed')).toBeNull();
      expect(within(dialog).getByTestId('automation.new.no-access')).toBeInTheDocument();
      for (const field of newFields(dialog)) expect(field).toBeDisabled();
      act(() => back());
      await waitFor(() => {
        for (const field of newFields(dialog)) expect(field).toBeEnabled();
      });
      fireEvent.click(within(dialog).getByTestId('automation.new.save'));
      await waitFor(() => expect(screen.queryByTestId('automation.new')).toBeNull());
      expect(ownPuts(t)).toHaveLength(1);
      expect(nameEvents(t)).toHaveLength(1);
      expect(screen.getByTestId('automation.org.notice')).toHaveTextContent('is saved');
    });

    for (const step of ['creation', 'recovery', 'name read'] as const) {
      it(`writes no name once the ${what} is lost while the ${step} is on its way, and names the rule once it is back`, async () => {
        const t = await world();
        hub(t);
        const gate = gated();
        // the recovery: the first creation is stored and its answer lost, so "Try again" reads the stored rule
        const state = { stored: null as Record<string, unknown> | null, lose: step === 'recovery' };
        const original = t.client.request.bind(t.client);
        vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) => {
          const own = target.startsWith(`/v1/orgs/${t.org}/rules/`) && !target.includes('?');
          if (method === 'PUT' && own) {
            const { enabled, ...spec } = (init as { body: Record<string, unknown> }).body;
            state.stored = { ...rule(t, target.split('/').at(-1)!), ...spec, state: enabled ? 'enabled' : 'disabled' };
            if (state.lose) throw new HubError('unavailable', 503);
            if (step === 'creation') await passGate(gate);
            return { rule: state.stored };
          }
          if (method === 'GET' && own && state.stored !== null) {
            if (step === 'recovery') await passGate(gate);
            return { rule: state.stored };
          }
          if (method === 'GET' && target.startsWith(`/v1/scopes/${t.org}/events`) && step === 'name read') {
            await passGate(gate);
          }
          return original(method, target, init);
        });
        mount(t, org(t));
        await ready('automation.org');
        fireEvent.click(screen.getByTestId('automation.new.open'));
        const dialog = await screen.findByTestId('automation.new');
        if (step === 'recovery') {
          fireEvent.click(within(dialog).getByTestId('automation.new.save'));
          expect(await within(dialog).findByTestId('automation.new.held')).toBeInTheDocument();
          state.lose = false;
        }
        gate.on = true;
        fireEvent.click(within(dialog).getByTestId('automation.new.save'));
        await waitFor(() => expect(gate.reached).toBe(1));
        let back = () => {};
        act(() => {
          back = revoke(t, what);
        });
        gate.on = false;
        await act(async () => gate.open());
        await waitFor(() => expect(within(dialog).queryByTestId('automation.new.saving')).toBeNull());
        // the rule is stored; its name is not sent without the access, and the dialog stays to name it once it is back
        expect(nameEvents(t)).toHaveLength(0);
        expect(within(dialog).queryByTestId('automation.new.failed')).toBeNull();
        expect(within(dialog).getByTestId('automation.new.stored')).toBeInTheDocument();
        expect(within(dialog).getByTestId('automation.new.no-access')).toBeInTheDocument();
        for (const field of newFields(dialog)) expect(field).toBeDisabled();
        act(() => back());
        await waitFor(() => {
          for (const field of profileFields(dialog)) expect(field).toBeEnabled();
        });
        fireEvent.click(within(dialog).getByTestId('automation.new.save'));
        await waitFor(() => expect(screen.queryByTestId('automation.new')).toBeNull());
        expect(ownPuts(t)).toHaveLength(1);
        expect(nameEvents(t)).toHaveLength(1);
        expect(screen.getByTestId('automation.org.notice')).toHaveTextContent('is saved');
      });
    }

    for (const failed of ['name', 'creation'] as const) {
      it(`keeps nothing editable after a failed ${failed} while the ${what} is lost, and again once it is back`, async () => {
        const t = await world();
        hub(t);
        let stored: Record<string, unknown> | null = null;
        const original = t.client.request.bind(t.client);
        vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) => {
          const own = target.startsWith(`/v1/orgs/${t.org}/rules/`) && !target.includes('?');
          if (method === 'PUT' && own) {
            // a refusal of the hub stored nothing: the submission is not held, its fields stay its own
            if (failed === 'creation') throw new HubError('quota_exceeded', 413);
            const { enabled, ...spec } = (init as { body: Record<string, unknown> }).body;
            stored = { ...rule(t, target.split('/').at(-1)!), ...spec, state: enabled ? 'enabled' : 'disabled' };
            return { rule: stored };
          }
          if (method === 'GET' && own && stored !== null) return { rule: stored };
          if (method === 'POST' && target === '/v1/events') throw new HubError('unavailable', 503);
          return original(method, target, init);
        });
        mount(t, org(t));
        await ready('automation.org');
        fireEvent.click(screen.getByTestId('automation.new.open'));
        const dialog = await screen.findByTestId('automation.new');
        fireEvent.click(within(dialog).getByTestId('automation.new.save'));
        expect(await within(dialog).findByTestId('automation.new.failed')).toBeInTheDocument();
        const editable = () => (failed === 'creation' ? newFields(dialog) : profileFields(dialog));
        for (const field of editable()) expect(field).toBeEnabled();
        let back = () => {};
        act(() => {
          back = revoke(t, what);
        });
        await waitFor(() => expect(within(dialog).getByTestId('automation.new.no-access')).toBeInTheDocument());
        for (const field of newFields(dialog)) expect(field).toBeDisabled();
        act(() => back());
        await waitFor(() => {
          for (const field of editable()) expect(field).toBeEnabled();
        });
      });
    }

    it(`writes no name of a rule whose dialog closed because the ${what} was lost while the newest name was read`, async () => {
      const t = await world();
      hub(t);
      const gate = gated();
      const original = t.client.request.bind(t.client);
      vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) => {
        if (method === 'GET' && target.startsWith(`/v1/scopes/${t.org}/events`)) await passGate(gate);
        return original(method, target, init);
      });
      mount(t, rulePage(t));
      await ready('automation.rule.page');
      tool('automation.rule.rename');
      const dialog = await screen.findByTestId('automation.profile');
      fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: 'Quiet rule' } });
      gate.on = true;
      fireEvent.click(within(dialog).getByTestId('automation.profile.save'));
      await waitFor(() => expect(gate.reached).toBe(1));
      act(() => {
        revoke(t, what);
      });
      await waitFor(() => expect(screen.queryByTestId('automation.profile')).toBeNull());
      gate.on = false;
      await act(async () => gate.open());
      await act(async () => {});
      expect(nameEvents(t)).toHaveLength(0);
      expect(screen.queryByTestId('automation.rule.notice')).toBeNull();
    });
  }

  /** Holds the sealing of the next event until the answer is called. */
  function holdSealing(): () => void {
    let open = () => {};
    sealing.hold = new Promise<void>((resolve) => {
      open = resolve;
    });
    return () => {
      sealing.hold = null;
      open();
    };
  }

  for (const what of ['scope', 'admin'] as const) {
    it(`starts no name event of a new rule once the ${what} is lost while the event is sealed`, async () => {
      const t = await world();
      hub(t);
      // the hub answers the rule its `PUT` stored, also to the read before the name is tried again
      let stored: Record<string, unknown> | null = null;
      const original = t.client.request.bind(t.client);
      vi.spyOn(t.client, 'request').mockImplementation(async (method, target, init) => {
        const own = target.startsWith(`/v1/orgs/${t.org}/rules/`) && !target.includes('?');
        if (method === 'PUT' && own) {
          const { enabled, ...spec } = (init as { body: Record<string, unknown> }).body;
          stored = { ...rule(t, target.split('/').at(-1)!), ...spec, state: enabled ? 'enabled' : 'disabled' };
          return { rule: stored };
        }
        if (method === 'GET' && own && stored !== null) return { rule: stored };
        return original(method, target, init);
      });
      mount(t, org(t));
      await ready('automation.org');
      fireEvent.click(screen.getByTestId('automation.new.open'));
      const dialog = await screen.findByTestId('automation.new');
      const release = holdSealing();
      fireEvent.click(within(dialog).getByTestId('automation.new.save'));
      await waitFor(() => expect(sealing.reached).toBe(1));
      let back = () => {};
      act(() => {
        back = revoke(t, what);
      });
      await act(async () => release());
      await waitFor(() => expect(sealing.sealed).toBe(1));
      await waitFor(() => expect(within(dialog).queryByTestId('automation.new.saving')).toBeNull());
      // the event was sealed, not sent: no request of it starts without the access, and the rule waits for its name
      expect(t.client.of('POST /v1/events')).toHaveLength(0);
      expect(within(dialog).queryByTestId('automation.new.failed')).toBeNull();
      expect(within(dialog).getByTestId('automation.new.stored')).toBeInTheDocument();
      expect(within(dialog).getByTestId('automation.new.no-access')).toBeInTheDocument();
      act(() => back());
      await waitFor(() => expect(within(dialog).getByTestId('automation.dialog.name')).toBeEnabled());
      fireEvent.click(within(dialog).getByTestId('automation.new.save'));
      await waitFor(() => expect(screen.queryByTestId('automation.new')).toBeNull());
      expect(t.client.of('POST /v1/events')).toHaveLength(1);
    });

    it(`starts no name event of a rename once the ${what} is lost while the event is sealed`, async () => {
      const t = await world();
      hub(t);
      mount(t, rulePage(t));
      await ready('automation.rule.page');
      tool('automation.rule.rename');
      const dialog = await screen.findByTestId('automation.profile');
      fireEvent.change(within(dialog).getByTestId('automation.dialog.name'), { target: { value: 'Quiet rule' } });
      const release = holdSealing();
      fireEvent.click(within(dialog).getByTestId('automation.profile.save'));
      await waitFor(() => expect(sealing.reached).toBe(1));
      act(() => {
        revoke(t, what);
      });
      await waitFor(() => expect(screen.queryByTestId('automation.profile')).toBeNull());
      await act(async () => release());
      await waitFor(() => expect(sealing.sealed).toBe(1));
      await act(async () => {});
      expect(t.client.of('POST /v1/events')).toHaveLength(0);
      expect(screen.queryByTestId('automation.rule.notice')).toBeNull();
    });
  }

  it('keeps nothing of a full list of rules once the reader lost the scope: no row, no further page', async () => {
    const t = await world();
    const archived = Array.from({ length: 5 }, (_, index) =>
      rule(t, id(100 + index), { state: 'archived', archived_at: AT }),
    );
    hub(t, { live: [rule(t, id(1))], archived, page: 2 });
    mount(t, `${org(t)}/all`);
    await waitFor(() => expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(3));
    expect(screen.getByTestId('automation.org.all.page.rows.older')).toBeInTheDocument();
    act(() => stranger(t));
    expect(await screen.findByTestId('automation.org.all.not-open')).toBeInTheDocument();
    expect(screen.queryAllByTestId('automation.org.all.item')).toHaveLength(0);
    expect(screen.queryByTestId('automation.org.all.page.rows.older')).toBeNull();
  });

  it('says a failed re-read of a full list above its last state when the reader gets the scope back', async () => {
    const t = await world();
    const live = [rule(t, id(1)), rule(t, id(2))];
    hub(t, { live });
    mount(t, `${org(t)}/all`);
    await waitFor(() => expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(2));
    // the scope comes back while the hub fails: the rules read before with the reason
    let back = () => {};
    act(() => (back = revoke(t, 'scope')));
    expect(await screen.findByTestId('automation.org.all.not-open')).toBeInTheDocument();
    t.client.on(`GET /v1/orgs/${t.org}/rules`, () => {
      throw new HubError('unavailable', 503);
    });
    act(() => back());
    const failed = await screen.findByTestId('automation.org.all.stale.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('The rules could not be read again');
    expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(2);
    // read again on request, but the live and the archived answers differ twice: said in its own words
    t.client.on(`GET /v1/orgs/${t.org}/rules`, (_body, target) =>
      target.includes('archived=true')
        ? { rules: [], next_before: null, figures: { enabled: 1, disabled: 0, archived: 1, live: 1 } }
        : { rules: live, next_before: null, figures: { enabled: 2, disabled: 0, archived: 0, live: 2 } },
    );
    fireEvent.click(screen.getByTestId('automation.org.all.stale.reload'));
    await waitFor(() =>
      expect(screen.getByTestId('automation.org.all.stale.failed')).toHaveAttribute('data-code', 'rules_inconsistent'),
    );
    expect(screen.getByTestId('automation.org.all.stale.failed')).toHaveTextContent(
      'The rules changed while they were read again. The list shows the last consistent state.',
    );
    expect(screen.getAllByTestId('automation.org.all.item')).toHaveLength(2);
  });

  it('says a failed re-read of the rule above its runs when the reader gets the scope back', async () => {
    const t = await world({ member: true });
    hub(t, { runs: [run(1)] });
    names(t, [[RULE_KIND, RULE, { name: 'Busy work' }]]);
    mount(t, `${rulePage(t)}/runs`);
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Runs of Busy work'));
    let back = () => {};
    act(() => (back = revoke(t, 'scope')));
    expect(await screen.findByTestId('automation.runs.not-open')).toBeInTheDocument();
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, () => {
      throw new HubError('unavailable', 503);
    });
    act(() => back());
    const failed = await screen.findByTestId('automation.runs.page.rule.failed');
    expect(failed).toHaveTextContent('The rule could not be read again');
    // the rule read before still names the page, and its runs are read on their own
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Runs of Busy work');
    await waitFor(() => expect(screen.getAllByTestId('automation.runs.item')).toHaveLength(1));
  });

  it('keeps no sealed name of a rule in the heading of its page or of its runs once the reader lost the scope', async () => {
    for (const [path, open] of [
      [rulePage, 'automation.rule.not-open'],
      [(t: World) => `${rulePage(t)}/runs`, 'automation.runs.not-open'],
    ] as const) {
      const t = await world({ member: true });
      hub(t, { runs: [run(1)] });
      names(t, [[RULE_KIND, RULE, { name: 'Secret plan' }]]);
      mount(t, path(t));
      await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Secret plan'));
      act(() => stranger(t));
      expect(await screen.findByTestId(open)).toBeInTheDocument();
      expect(screen.getByRole('heading', { level: 1 })).not.toHaveTextContent('Secret plan');
      expect(screen.queryAllByTestId('automation.run')).toHaveLength(0);
      cleanup();
    }
  });

  it('hands the focus on to the heading when a control that has it goes with a lost scope', async () => {
    readable.extra = OTHER_WG;
    const heading = () => screen.getByRole('heading', { level: 1 });
    // "New rule" on the list
    const t = await world();
    hub(t);
    mount(t, org(t));
    await ready('automation.org');
    screen.getByTestId('automation.new.open').focus();
    act(() => stranger(t));
    await waitFor(() => expect(document.activeElement).toBe(heading()));
    cleanup();
    // the rule's actions on its page
    const u = await world();
    hub(u);
    names(u, [[RULE_KIND, RULE, { name: 'Old' }]]);
    mount(u, rulePage(u));
    await ready('automation.rule.page');
    screen.getByTestId('automation.rule.tools.more').focus();
    act(() => stranger(u));
    await waitFor(() => expect(document.activeElement).toBe(heading()));
    cleanup();
    // the choice of the workgroup on the full list of runs
    const v = await world({ member: true });
    hub(v, { runs: [run(1)] });
    mount(v, `${rulePage(v)}/runs`);
    const choice = await screen.findByTestId('automation.runs.page.workgroup');
    choice.focus();
    act(() => stranger(v));
    await waitFor(() => expect(document.activeElement).toBe(heading()));
  });
});

describe('the runs of a rule', () => {
  it('shows the first five runs of the reader workgroup with their task, outcome and depth, and links the rest', async () => {
    const t = await world({ member: true });
    const runs = Array.from({ length: 12 }, (_, index) =>
      run(index, index === 1 ? { outcome: 'loop', depth: 2 } : index === 2 ? { task_id: UNKNOWN } : {}),
    );
    hub(t, { runs });
    putTasks(t.store, [taskRow(t, { task_id: TASK, number: 7 }) as unknown as TaskRow]);
    const title = sealed(t.wg, 1, 'task.meta', 'unused', { title: 'Ship the invoice' });
    putSealed(t.store, t.wg, [{ ...title, header: { ...title.header!, task: TASK, author: t.me.id } }]);
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    const items = await screen.findAllByTestId('automation.runs.list.item');
    // as many as the task page shows, so the page stays within one screen height (calm page C2)
    expect(items).toHaveLength(5);
    expect(within(items[1]!).getByTestId('automation.run.outcome')).toHaveTextContent(
      'the rule already ran in this chain',
    );
    expect(within(items[1]!).getByTestId('automation.run.depth')).toHaveTextContent('Step 2');
    expect(within(items[0]!).getByTestId('automation.run.task')).toHaveTextContent('Ship the invoice');
    expect(within(items[2]!).getByTestId('automation.run.task')).toHaveTextContent('Task');
    expect(within(items[2]!).getByTestId('automation.run.task')).toHaveAttribute('href', `/o/${t.org}/t/${UNKNOWN}`);
    expect(t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`)[0]!.target).toContain(`workgroup=${t.wg}&limit=5`);
    expect(screen.getByTestId('automation.runs.overview.remainder')).toHaveAttribute(
      'href',
      `/o/${t.org}/settings/automation/rules/${RULE}/runs?workgroup=${t.wg}`,
    );
    expect(screen.queryByTestId('automation.runs.workgroup')).toBeNull();
    // a hub of before the total (#2407): the way to the full list names no number, and the page counts none of its own
    expect(screen.getByTestId('automation.runs.overview.remainder')).not.toHaveTextContent(/[0-9]/);
    expect(screen.queryByTestId('automation.runs.overview.show-all')).toBeNull();
  });

  it('links "Show all {n}" with the hub\'s total of the runs, never a count of its own (C3)', async () => {
    const t = await world({ member: true });
    // the hub's total (345) is neither the runs shown (5) nor the runs it holds (12)
    hub(t, { runs: Array.from({ length: 12 }, (_, index) => run(index)), runsTotal: 345 });
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    expect(await screen.findAllByTestId('automation.runs.list.item')).toHaveLength(5);
    const all = screen.getByTestId('automation.runs.overview.show-all');
    expect(all).toHaveTextContent('Show all 345');
    expect(all).toHaveAttribute('href', `/o/${t.org}/settings/automation/rules/${RULE}/runs?workgroup=${t.wg}`);
    expect(screen.queryByTestId('automation.runs.overview.remainder')).toBeNull();
  });

  it('says "more than" the hub\'s bound of the total, and no link for five runs or fewer', async () => {
    const t = await world({ member: true });
    hub(t, { runs: Array.from({ length: 12 }, (_, index) => run(index)), runsTotal: 10_001 });
    mount(t, rulePage(t), 'de');
    await ready('automation.rule.page');
    await screen.findAllByTestId('automation.runs.list.item');
    const more = screen.getByTestId('automation.runs.overview.remainder');
    expect(more).toHaveTextContent('Alle anzeigen, mehr als 10.000');
    expect(more).not.toHaveTextContent('10.001');
    expect(more).toHaveAttribute('href', `/o/${t.org}/settings/automation/rules/${RULE}/runs?workgroup=${t.wg}`);
    expect(screen.queryByTestId('automation.runs.overview.show-all')).toBeNull();
    cleanup();
    // more than the five shown and fewer than the overview's ten: the link with the hub's total all the same
    const s = await world({ member: true });
    hub(s, { runs: Array.from({ length: 7 }, (_, index) => run(index)), runsTotal: 7 });
    mount(s, rulePage(s));
    await ready('automation.rule.page');
    expect(await screen.findAllByTestId('automation.runs.list.item')).toHaveLength(5);
    expect(screen.getByTestId('automation.runs.overview.show-all')).toHaveTextContent('Show all 7');
    cleanup();
    const u = await world({ member: true });
    hub(u, { runs: Array.from({ length: 4 }, (_, index) => run(index)), runsTotal: 4 });
    mount(u, rulePage(u));
    await ready('automation.rule.page');
    expect(await screen.findAllByTestId('automation.runs.list.item')).toHaveLength(4);
    expect(screen.queryByTestId('automation.runs.overview.show-all')).toBeNull();
    expect(screen.queryByTestId('automation.runs.overview.remainder')).toBeNull();
  });

  it("says a total out of the contract's range as a failed read, never as a number", async () => {
    const t = await world({ member: true });
    hub(t, { runs: [run(1)], runsTotal: 10_002 });
    mount(t, rulePage(t));
    expect(await screen.findByTestId('automation.runs.failed')).toBeInTheDocument();
    expect(screen.queryByTestId('automation.runs.overview.show-all')).toBeNull();
  });

  it('says no runs, a failed read that reads again, and a reader of no workgroup', async () => {
    const t = await world({ member: true });
    hub(t);
    mount(t, rulePage(t));
    expect(await screen.findByTestId('automation.runs.empty')).toBeInTheDocument();
    cleanup();
    const u = await world({ member: true });
    hub(u, { runs: [run(1)] });
    let fail = true;
    const runsRoute = `GET /v1/orgs/${u.org}/rules/${RULE}/runs`;
    u.client.on(runsRoute, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { runs: [run(1)], next_before: null };
    });
    mount(u, rulePage(u));
    expect(await screen.findByTestId('automation.runs.failed')).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByTestId('automation.runs.reload'));
    expect(await screen.findAllByTestId('automation.runs.list.item')).toHaveLength(1);
  });

  it('lets a reader of two workgroups choose whose runs are shown', async () => {
    readable.extra = OTHER_WG;
    const t = await world({ member: true });
    hub(t, { runs: [run(1)] });
    mount(t, rulePage(t));
    await ready('automation.rule.page');
    const choice = (await screen.findByTestId('automation.runs.workgroup')) as HTMLSelectElement;
    expect(within(choice).getAllByRole('option')).toHaveLength(2);
    fireEvent.change(choice, { target: { value: OTHER_WG } });
    await waitFor(() =>
      expect(t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`).at(-1)!.target).toContain(`workgroup=${OTHER_WG}`),
    );
  });

  it('lists every run of a workgroup page by page, and says a failed next page', async () => {
    readable.extra = OTHER_WG;
    const t = await world({ member: true });
    names(t, [[RULE_KIND, RULE, { name: 'Busy work' }]]);
    hub(t, { runs: Array.from({ length: 5 }, (_, index) => run(index)), runsPage: 2 });
    mount(t, `${rulePage(t)}/runs?workgroup=${OTHER_WG}`);
    await waitFor(() => expect(screen.getByTestId('automation.runs.page.read')).toHaveAttribute('data-read', 'true'));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Runs of Busy work');
    expect(screen.getAllByTestId('automation.runs.item')).toHaveLength(2);
    expect((screen.getByTestId('automation.runs.page.workgroup') as HTMLSelectElement).value).toBe(OTHER_WG);
    readOn('automation.runs.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('automation.runs.item')).toHaveLength(4));
    expect(t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`).at(-1)!.target).toContain(`before=${runId(1)}`);
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`, () => {
      throw new HubError('unavailable', 503);
    });
    readOn('automation.runs.page.rows');
    // the failed next page is said by the shared read state above the runs read before, with "Reload"
    expect(await screen.findByTestId('automation.runs.more.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('automation.runs.item')).toHaveLength(4);
    hub(t, { runs: Array.from({ length: 5 }, (_, index) => run(index)), runsPage: 2 });
    fireEvent.click(screen.getByTestId('automation.runs.more.reload'));
    await waitFor(() => expect(screen.getAllByTestId('automation.runs.item')).toHaveLength(5));
    expect(screen.queryByTestId('automation.runs.more.failed')).toBeNull();
  });

  it('drops a next page of runs that answers after the workgroup changed', async () => {
    readable.extra = OTHER_WG;
    const t = await world({ member: true });
    const runs = Array.from({ length: 4 }, (_, index) => run(index));
    hub(t, { runs, runsPage: 2 });
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`, async (_body, target) => {
      if (target.includes('before=')) await gate;
      return {
        runs: runs.slice(target.includes('before=') ? 2 : 0).slice(0, 2),
        next_before: target.includes('before=') ? null : runId(1),
      };
    });
    mount(t, `${rulePage(t)}/runs`);
    await waitFor(() => expect(screen.getAllByTestId('automation.runs.item')).toHaveLength(2));
    readOn('automation.runs.page.rows');
    readOn('automation.runs.page.rows');
    fireEvent.change(screen.getByTestId('automation.runs.page.workgroup'), { target: { value: OTHER_WG } });
    await act(async () => release());
    await waitFor(() => expect(screen.getAllByTestId('automation.runs.item')).toHaveLength(2));
    expect(
      t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`).filter((call) => call.target.includes('before=')).length,
    ).toBe(1);
  });

  it('reads the runs of a workgroup afresh when the reader comes back to it, and drops the answers of the visit before', async () => {
    readable.extra = OTHER_WG;
    const t = await world({ member: true });
    hub(t);
    let first = true;
    let releaseLater = () => {};
    let releaseFirst = () => {};
    let releaseB = () => {};
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`, async (_body, target) => {
      const a = target.includes(`workgroup=${t.wg}`);
      if (target.includes('before=')) {
        await new Promise<void>((resolve) => {
          releaseLater = resolve;
        });
        return { runs: [run(2), run(3)], next_before: null };
      }
      if (a && !first) {
        await new Promise<void>((resolve) => {
          releaseFirst = resolve;
        });
        return { runs: [run(9)], next_before: null };
      }
      if (!a) {
        await new Promise<void>((resolve) => {
          releaseB = resolve;
        });
        return { runs: [run(5)], next_before: null };
      }
      first = false;
      return { runs: [run(0), run(1)], next_before: runId(1) };
    });
    const shown = () => screen.queryAllByTestId('automation.runs.item').map((item) => item.getAttribute('data-run'));
    const choose = (wg: string) =>
      fireEvent.change(screen.getByTestId('automation.runs.page.workgroup'), { target: { value: wg } });
    mount(t, `${rulePage(t)}/runs`);
    await waitFor(() => expect(shown()).toEqual([runId(0), runId(1)]));
    // A's next page is on its way when the reader goes to B and, before B answered, back to A
    readOn('automation.runs.page.rows');
    choose(OTHER_WG);
    await waitFor(() => expect(shown()).toEqual([]));
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`)).toHaveLength(3));
    choose(t.wg);
    // the second visit of A reads its first page again: nothing of the first visit is shown meanwhile
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`)).toHaveLength(4));
    expect(screen.getByTestId('automation.runs.page.read')).toHaveAttribute('data-read', 'false');
    expect(shown()).toEqual([]);
    // the late answers of A's first visit and of B land on nothing
    await act(async () => releaseLater());
    await act(async () => releaseB());
    expect(shown()).toEqual([]);
    expect(screen.getByTestId('automation.runs.page.read')).toHaveAttribute('data-read', 'false');
    await act(async () => releaseFirst());
    await waitFor(() => expect(shown()).toEqual([runId(9)]));
    expect(screen.queryByTestId('automation.runs.page.rows.older')).toBeNull();
  });

  it('says an empty full list of runs, a failed read and the state of the reader', async () => {
    const t = await world({ member: true });
    hub(t);
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, `${rulePage(t)}/runs`);
    expect(await screen.findByTestId('automation.runs.empty')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Runs of the rule');
    cleanup();
    const u = await world({ member: true });
    hub(u);
    let fail = true;
    u.client.on(`GET /v1/orgs/${u.org}/rules/${RULE}/runs`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { runs: [], next_before: null };
    });
    mount(u, `${rulePage(u)}/runs`);
    expect(await screen.findByTestId('automation.runs.failed')).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByTestId('automation.runs.reload'));
    expect(await screen.findByTestId('automation.runs.empty')).toBeInTheDocument();
    cleanup();
    const v = await world({ member: true });
    hub(v);
    stranger(v);
    mount(v, `${rulePage(v)}/runs`);
    expect(await screen.findByTestId('automation.runs.not-open')).toBeInTheDocument();
    cleanup();
    readable.none = true;
    const w = await world({ member: true });
    hub(w);
    mount(w, `${rulePage(w)}/runs`);
    expect(await screen.findByTestId('automation.runs.no-workgroup')).toBeInTheDocument();
    cleanup();
    mount(w, rulePage(w));
    expect(await screen.findByTestId('automation.runs.no-workgroup')).toBeInTheDocument();
  });
});

describe('a reader of a workgroup who does not read the organization', () => {
  it('reads no runs and offers no workgroup on either page of a rule', async () => {
    // a support person of a released workgroup: the organization's scope is not theirs (ADR-906, 06-web.md 12.1g)
    readable.extra = OTHER_WG;
    const t = await world({ member: true });
    hub(t, { runs: [run(1)] });
    stranger(t);
    const runs = `GET /v1/orgs/${t.org}/rules/${RULE}/runs`;
    mount(t, `${rulePage(t)}/runs`);
    await act(async () => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(t.client.of(runs)).toHaveLength(0);
    expect(await screen.findByTestId('automation.runs.not-open')).toBeInTheDocument();
    expect(screen.queryByTestId('automation.runs.page.workgroup')).toBeNull();
    expect(screen.queryByTestId('automation.runs.item')).toBeNull();
    cleanup();
    mount(t, rulePage(t));
    expect(await screen.findByTestId('automation.rule.not-open')).toBeInTheDocument();
    await act(async () => new Promise((resolve) => setTimeout(resolve, 30)));
    expect(screen.queryByTestId('automation.runs.workgroup')).toBeNull();
    expect(t.client.of(runs)).toHaveLength(0);
    // nothing of the organization's rules is read either, on the organization's page and a topic's view
    cleanup();
    for (const path of [org(t), `${org(t)}/all`, `/o/${t.org}/topics/${TOPIC}/automation`]) {
      mount(t, path);
      await act(async () => new Promise((resolve) => setTimeout(resolve, 30)));
      cleanup();
    }
    expect(t.client.of(`GET /v1/orgs/${t.org}/rules`)).toHaveLength(0);
    expect(t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}`)).toHaveLength(0);
    expect(t.client.of(`GET /v1/orgs/${t.org}/rule-catalog`)).toHaveLength(0);
  });
});

describe('the guards of the reads of later pages', () => {
  function wrapper(t: World) {
    return ({ children }: { children: ReactNode }) => (
      <I18nProvider value={createI18n('en')}>
        <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
          <MemoryRouter>{children}</MemoryRouter>
        </AppEnvProvider>
      </I18nProvider>
    );
  }

  it('reads later pages one at a time and drops an answer for an older first page', async () => {
    const t = await world();
    const gates: (() => void)[] = [];
    const answers: unknown[] = [];
    const read = vi.fn(
      (before: string) =>
        new Promise<Paged<string>>((resolve, reject) => {
          gates.push(() => {
            const answer = answers.shift();
            if (answer instanceof Error) reject(answer);
            else resolve(answer as Paged<string>);
          });
          void before;
        }),
    );
    const a: Paged<string> = { items: ['a'], next: 'a1' };
    const b: Paged<string> = { items: ['b'], next: 'b1' };
    const hook = renderHook(({ first }) => useLaterPages(first, read), {
      initialProps: { first: a as Paged<string> | null },
      wrapper: wrapper(t),
    });
    act(() => hook.result.current.loadMore());
    expect(hook.result.current.loading).toBe(true);
    act(() => hook.result.current.loadMore());
    expect(read).toHaveBeenCalledTimes(1);
    // the list is read again: the pages start afresh, and a page asked for the new list is on its way
    hook.rerender({ first: b });
    expect(hook.result.current.loading).toBe(false);
    act(() => hook.result.current.loadMore());
    answers.push({ items: ['a-late'], next: null }, { items: ['b2'], next: null });
    await act(async () => gates.shift()!());
    expect(hook.result.current.items).toEqual([]);
    await act(async () => gates.shift()!());
    expect(hook.result.current.items).toEqual(['b2']);
    expect(hook.result.current.hasMore).toBe(false);
    // a failure after a newer read of the list is dropped too
    const c: Paged<string> = { items: [], next: 'c1' };
    hook.rerender({ first: c });
    act(() => hook.result.current.loadMore());
    const d: Paged<string> = { items: [], next: 'd1' };
    hook.rerender({ first: d });
    act(() => hook.result.current.loadMore());
    answers.push(new HubError('unavailable', 503), new HubError('forbidden', 403));
    await act(async () => gates.shift()!());
    expect(hook.result.current.failed).toBeNull();
    await act(async () => gates.shift()!());
    expect(hook.result.current.failed).toBe('forbidden');
    // without a first page there is nothing to read
    hook.rerender({ first: null });
    act(() => hook.result.current.loadMore());
    expect(read).toHaveBeenCalledTimes(4);
  });

  it('reads the workgroups of an organization without a verified log as none', async () => {
    const t = await world();
    const hook = renderHook(() => useReadableWorkgroups('0190f000-0000-7000-8000-00000000dead'), {
      wrapper: wrapper(t),
    });
    expect(hook.result.current).toEqual([]);
  });

  it('reads every loaded page of the runs again after a write, and one page of another workgroup', async () => {
    const t = await world();
    const path = `GET /v1/orgs/${t.org}/rules/${RULE}/runs`;
    const all = Array.from({ length: 5 }, (_, index) => run(index));
    let failLater = false;
    t.client.on(path, (_body, target) => {
      const before = new URLSearchParams(target.split('?')[1]).get('before');
      if (before !== null && failLater) throw new HubError('unavailable', 503);
      const from = all.findIndex((item) => item.run_id === before) + 1;
      return { runs: all.slice(from, from + 2), next_before: from + 2 < all.length ? runId(from + 1) : null };
    });
    const hook = renderHook(({ wg, written }) => useRuns(t.org, RULE, wg, 2, written), {
      initialProps: { wg: t.wg, written: 0 },
      wrapper: wrapper(t),
    });
    await waitFor(() => expect(hook.result.current.runs).toHaveLength(2));
    act(() => hook.result.current.loadMore());
    await waitFor(() => expect(hook.result.current.runs).toHaveLength(4));
    hook.rerender({ wg: t.wg, written: 1 });
    // the runs read before stay while the pages are read again
    expect(hook.result.current.runs).toHaveLength(4);
    await waitFor(() => expect(hook.result.current.read.status).toBe('ready'));
    expect(hook.result.current.runs).toHaveLength(4);
    expect(t.client.of(path)).toHaveLength(4);
    // a page that cannot be read again keeps the runs and says so
    failLater = true;
    hook.rerender({ wg: t.wg, written: 2 });
    await waitFor(() => expect(hook.result.current.read.status).toBe('error'));
    expect(hook.result.current.runs).toHaveLength(4);
    expect(t.client.of(path)).toHaveLength(6);
    // another workgroup starts with its first page
    hook.rerender({ wg: OTHER_WG, written: 2 });
    await waitFor(() => expect(hook.result.current.read.status).toBe('ready'));
    expect(hook.result.current.runs).toHaveLength(2);
    expect(t.client.of(path)).toHaveLength(7);
  });

  it('reads no runs without a workgroup and drops an answer after it went', async () => {
    const t = await world();
    const hook = renderHook(({ wg }) => useRuns(t.org, RULE, wg, 10), {
      initialProps: { wg: null as string | null },
      wrapper: wrapper(t),
    });
    act(() => hook.result.current.loadMore());
    expect(hook.result.current.read.status).toBe('loading');
    expect(t.client.of(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`)).toHaveLength(0);
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let fail = false;
    t.client.on(`GET /v1/orgs/${t.org}/rules/${RULE}/runs`, async () => {
      await gate;
      if (fail) throw new HubError('unavailable', 503);
      return { runs: [run(1)], next_before: null };
    });
    hook.rerender({ wg: t.wg });
    hook.rerender({ wg: OTHER_WG });
    fail = true;
    await act(async () => release());
    await waitFor(() => expect(hook.result.current.read.status).toBe('error'));
  });
});
