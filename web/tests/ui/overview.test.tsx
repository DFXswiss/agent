// U-WEB-ui-tasks (overview, KOR-32): the task overview of an organization in jsdom against the core test world – the
// readable workgroups only (an unreadable one is never requested nor offered), the merged rows with their workgroup,
// the filters (state, workgroup, only mine, title search), the empty states, errors with retry, "Load more", and the
// fallback when the chosen workgroup is no longer readable. The Playwright spec runs the same screen against the hub.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { parse, type AtRule, type Container, type Document } from 'postcss';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { applyFrame, frameHandlers } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { flushAttention, queueAttention } from '../../src/core/store/slices/attention';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { putOperations } from '../../src/core/store/slices/operations';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { listLoading, listPage, putSession, taskList, type TaskRow } from '../../src/core/store/slices/tasks';
import { ensureOrg, setLog } from '../../src/core/store/slices/orgs';
import { I18nProvider } from '../../src/ui/i18n';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { boardFilterKey, listSituationFilterKey } from '../../src/ui/screens/tasks/TaskTable';
import { OTHER_ORGS_MS } from '../../src/ui/screens/home/Overview';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { record as attention } from '../core/attention/rows';
import { idOf, World } from '../core/log/world';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { readSource } from '../helpers';

function mount(t: TaskWorld, locale: 'en' | 'de' = 'en', query = '') {
  const router = createMemoryRouter(
    [
      { path: '/o/:org/tasks', element: <OverviewScreen /> },
      { path: '*', element: <p data-testid="elsewhere">elsewhere</p> },
    ],
    { initialEntries: [`/o/${t.org}/tasks${query}`] },
  );
  const app = { store: t.store, tasks: t.context } as never;
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

function event(t: TaskWorld, scope: string, seq: number, header: Record<string, unknown>, body: unknown): EventEntry {
  return {
    org: t.org,
    scopeId: scope,
    scopeSeq: seq,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: { id: `${scope}-${seq}`, ts: '2026-11-21T12:00:00.000Z', ...header },
    body,
  };
}

const at = (minute: number) => `2026-11-21T12:${String(minute).padStart(2, '0')}:00.000Z`;

/** A member (Bob) of Ada's org: the default workgroup, "Research" (read), "Secret" (no access), "Old" (archived). */
async function world() {
  const t = await taskWorld({ member: true });
  const [research, secret, old] = [await idOf('research'), await idOf('secret'), await idOf('old')];
  const before = t.world.log!;
  await t.world.batch(t.ada, [
    { type: 'wg_create', wg: research, epoch: 1 },
    { type: 'grant', subject: t.me.id, wg: research, access: 'read' },
    { type: 'wg_create', wg: secret, epoch: 1 },
    { type: 'wg_create', wg: old, epoch: 1 },
    { type: 'grant', subject: t.me.id, wg: old, access: 'read' },
  ]);
  await t.world.batch(t.ada, [{ type: 'wg_archive', wg: old }]);
  setLog(t.store, t.org, t.world.log!);
  putEvents(t.store, t.org, [
    event(t, t.org, 1, { kind: 'wg.profile', wg: t.wg, author: t.ada.id }, { name: 'Default' }),
    event(t, t.org, 2, { kind: 'wg.profile', wg: research, author: t.ada.id }, { name: 'Research' }),
    event(t, t.org, 3, { kind: 'wg.profile', wg: secret, author: t.ada.id }, { name: 'Secret' }),
    event(t, t.org, 4, { kind: 'member.profile', ref: t.me.id, author: t.me.id }, { display_name: 'Bob' }),
    event(t, t.org, 5, { kind: 'member.profile', ref: t.ada.id, author: t.ada.id }, { display_name: 'Ada' }),
  ]);
  const titles = (wg: string, items: [string, string, string][]) =>
    putEvents(
      t.store,
      wg,
      items.map(([task, author, title], index) =>
        event(t, wg, index + 1, { kind: 'task.meta', task, author }, { title }),
      ),
    );
  titles(t.wg, [
    ['d1', t.me.id, 'Weekly report'],
    ['d2', t.ada.id, 'Invoice check'],
  ]);
  titles(research, [['r1', t.ada.id, 'Market report']]);
  const pages: Record<string, unknown[]> = {
    [t.wg]: [
      taskRow(t, { task_id: 'd1', last_activity_at: at(5), state: 'working' }),
      taskRow(t, { task_id: 'd2', last_activity_at: at(1) }),
    ],
    [research]: [taskRow(t, { task_id: 'r1', wg_id: research, last_activity_at: at(3) })],
    [old]: [],
  };
  for (const [wg, rows] of Object.entries(pages)) {
    t.client.on(`GET /v1/workgroups/${wg}/tasks`, (_body, target) => {
      const params = new URL(target, 'https://hub.example').searchParams;
      const overview = params.get('overview');
      const situation = params.get('situation');
      const state = params.get('state');
      const tasks = rows.filter((value) => {
        const row = value as TaskRow;
        if (state !== null && row.state !== state) return false;
        if (situation === 'working') return row.task_id === 'd1';
        if (situation === 'answer' || situation === 'person' || situation === 'merge' || situation === 'decision')
          return row.task_id === 'd2' || row.task_id === 'r1';
        if (situation !== null) return false;
        if (overview === 'waiting') return row.task_id === 'd2' || row.task_id === 'r1';
        if (overview === 'working') return row.task_id === 'd1';
        if (overview === 'no_agent') return false;
        return true;
      });
      return { tasks, next_before: null };
    });
  }
  for (const scope of [t.org, t.wg, research, old]) {
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
  }
  return { t, research, secret, old, before };
}

const titles = () => screen.queryAllByTestId('tasks.row.title').map((node) => node.textContent);
const listed = (t: TaskWorld) => new Set(t.client.calls.map((call) => call.target.split('?')[0]!));

/** Two readable organizations, with the first active and the second refreshed by the Board fallback timer. */
async function fallbackBoardWorld(label: string) {
  const t = await taskWorld();
  const other = new World(await idOf(`${label} org`), await idOf(`${label} wg`));
  other.add(t.me);
  await other.batch(t.me, [
    { type: 'genesis', subject: t.me.id, pub: t.me.identity.public(), default_wg: other.defaultWg, private: false },
  ]);
  ensureOrg(t.store, other.org);
  setLog(t.store, other.org, other.log!);
  t.store.update('me', (me) => ({
    ...me,
    profile: {
      orgs: [
        { org_id: t.org, role: 'admin', private: true, default_wg: t.wg },
        { org_id: other.org, role: 'admin', private: false, default_wg: other.defaultWg },
      ],
    },
  }));
  setActiveOrg(t.store, t.org);
  const activeRoute = `GET /v1/workgroups/${t.wg}/tasks`;
  const otherRoute = `GET /v1/workgroups/${other.defaultWg}/tasks`;
  t.client.on(activeRoute, () => ({ tasks: [], next_before: null }));
  for (const scope of [t.org, t.wg, other.org, other.defaultWg])
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));
  return { t, other, activeRoute, otherRoute };
}

const boardKeys = (['waiting', 'working', 'no-agent', 'closed'] as const).map((stage) => boardFilterKey(null, stage)!);
const LIST_HISTORY =
  'keeps List as the default, opens a real row preview, and puts the explicit Board choice in browser history';

async function waitForBoardReady(t: TaskWorld, wg: string): Promise<void> {
  await waitFor(() =>
    expect(boardKeys.map((key) => taskList(t.store.getState().tasks, wg, key).status)).toEqual([
      'ready',
      'ready',
      'ready',
      'ready',
    ]),
  );
}

describe('task overview', () => {
  it('keeps every task toolbar control at least 44 px high', () => {
    const root = parse(readSource('src/index.css'));
    const baseDeclarations: Array<{ height?: string; minimum?: string }> = [];
    const mediaDeclarations: Array<{ property: string; value: string }> = [];
    root.walkRules((rule) => {
      if (!rule.selectors.includes('.dw-filter-field select')) return;
      let nestedInMedia = false;
      for (let parent: Container | Document | undefined = rule.parent; parent; parent = parent.parent) {
        if (parent.type === 'atrule' && (parent as AtRule).name === 'media') {
          nestedInMedia = true;
          break;
        }
      }
      const declarations: { height?: string; minimum?: string } = {};
      rule.walkDecls('height', (decl) => {
        if (nestedInMedia) mediaDeclarations.push({ property: 'height', value: decl.value });
        else declarations.height = decl.value;
      });
      rule.walkDecls('min-height', (decl) => {
        if (nestedInMedia) mediaDeclarations.push({ property: 'min-height', value: decl.value });
        else declarations.minimum = decl.value;
      });
      if (!nestedInMedia && (declarations.height !== undefined || declarations.minimum !== undefined)) {
        baseDeclarations.push(declarations);
      }
    });
    expect(baseDeclarations).toEqual([{ height: '44px', minimum: '44px' }]);
    for (const declaration of mediaDeclarations) {
      expect(Number.parseFloat(declaration.value)).toBeGreaterThanOrEqual(44);
    }
    const baseDeclaration = (selector: string, property: string): string | undefined => {
      let value: string | undefined;
      root.walkRules((rule) => {
        if (!rule.selectors.includes(selector)) return;
        for (let parent: Container | Document | undefined = rule.parent; parent; parent = parent.parent) {
          if (parent.type === 'atrule' && (parent as AtRule).name === 'media') return;
        }
        rule.walkDecls(property, (decl) => {
          value = decl.value;
        });
      });
      return value;
    };
    expect(baseDeclaration('.dw-view-switch', 'height')).toBe('48px');
    expect(baseDeclaration('.dw-view-switch button', 'min-height')).toBe('44px');
    for (const selector of ['.dw-capture-toggle', '.dw-mine-filter', '.dw-filter-reset']) {
      expect(baseDeclaration(selector, 'height')).toBe('44px');
      expect(baseDeclaration(selector, 'min-height')).toBe('44px');
    }
    for (const selector of ['.dw-capture-actions .dw-btn', '.dw-topic-create']) {
      const baseHeight = baseDeclaration(selector, 'height');
      const baseMinimum = baseDeclaration(selector, 'min-height');
      expect(baseHeight).toBe('44px');
      expect(baseMinimum).toBe('44px');
      root.walkRules((rule) => {
        if (!rule.selectors.includes(selector)) return;
        let nestedInMedia = false;
        for (let parent: Container | Document | undefined = rule.parent; parent; parent = parent.parent) {
          if (parent.type === 'atrule' && (parent as AtRule).name === 'media') {
            nestedInMedia = true;
            break;
          }
        }
        if (!nestedInMedia) return;
        let height = baseHeight;
        let minimum = baseMinimum;
        rule.walkDecls('height', (decl) => {
          height = decl.value;
        });
        rule.walkDecls('min-height', (decl) => {
          minimum = decl.value;
        });
        expect(Number.parseFloat(height ?? '0')).toBeGreaterThanOrEqual(44);
        expect(Number.parseFloat(minimum ?? '0')).toBeGreaterThanOrEqual(44);
      });
    }
  });

  it('uses one content-sized desktop subgrid chain and overrides the WindowedList utilities', () => {
    const css = readSource('src/index.css');
    const root = parse(css);
    const media: AtRule[] = [];
    root.walkAtRules('media', (rule) => {
      media.push(rule);
    });
    const inLayer = (rule: AtRule, layer: string) =>
      rule.parent?.type === 'atrule' &&
      rule.parent.name === 'layer' &&
      rule.parent.params === layer &&
      rule.parent.parent?.type === 'root';
    const desktop = media.find((rule) => rule.params === '(min-width: 861px)' && inLayer(rule, 'components'))!;
    const medium = media.find(
      (rule) => rule.params === '(min-width: 861px) and (max-width: 1360px)' && inLayer(rule, 'components'),
    )!;
    const overrides = media.find((rule) => rule.params === '(min-width: 861px)' && inLayer(rule, 'utilities'))!;
    const declaration = (scope: AtRule, selector: string, property: string): string | undefined => {
      let value: string | undefined;
      scope.walkRules((rule) => {
        if (!rule.selectors.includes(selector)) return;
        rule.walkDecls(property, (decl) => {
          value = decl.value;
        });
      });
      return value;
    };

    expect(declaration(desktop, '.dw-task-list-frame', 'grid-template-columns')).toBe(
      'minmax(0, 1fr) fit-content(200px) max-content max-content',
    );
    for (const selector of [
      '.dw-task-list-head',
      '.dw-task-list-frame > [data-list]',
      '.dw-task-list-frame > [data-list] > .dw-task-list',
      '.dw-task-list-frame > [data-list] > .dw-task-list > li',
      '.dw-task-row',
    ]) {
      expect(declaration(desktop, selector, 'grid-template-columns')).toBe('subgrid');
      expect(declaration(desktop, selector, 'grid-column')).toBe('1 / -1');
    }
    expect(declaration(desktop, '.dw-task-list-head > span:nth-child(n + 2)', 'white-space')).toBe('nowrap');
    expect(declaration(desktop, '.dw-task-row > .dw-task-cell', 'white-space')).toBe('nowrap');
    const workgroup = ".dw-task-row > .dw-task-cell:first-of-type > [data-testid='tasks.row.wg']";
    expect(declaration(desktop, workgroup, 'display')).toBe('block');
    expect(declaration(desktop, workgroup, 'width')).toBe('100%');
    expect(declaration(desktop, workgroup, 'min-width')).toBe('0');
    expect(declaration(desktop, workgroup, 'overflow')).toBe('hidden');
    expect(declaration(desktop, workgroup, 'text-overflow')).toBe('ellipsis');
    expect(declaration(desktop, '.dw-task-title-cell', 'overflow')).toBe('hidden');
    const title = ".dw-task-link [data-testid='tasks.row.title']";
    expect(declaration(desktop, title, 'overflow')).toBe('hidden');
    expect(declaration(desktop, title, 'text-overflow')).toBe('ellipsis');
    expect(declaration(desktop, title, 'white-space')).toBe('nowrap');

    expect(css.indexOf('@layer utilities')).toBeGreaterThan(css.indexOf('@tailwind utilities'));
    expect(declaration(overrides, '.dw-task-list-frame > [data-list]', 'display')).toBe('grid');
    expect(declaration(overrides, '.dw-task-list-frame > [data-list] > .dw-task-list', 'display')).toBe('grid');
    expect(declaration(overrides, '.dw-task-list-frame > [data-list] > .dw-task-list > li', 'content-visibility')).toBe(
      'visible',
    );

    expect(declaration(medium, '.dw-task-list-frame', 'grid-template-columns')).toBe(
      'minmax(0, 1fr) max-content max-content',
    );
    expect(declaration(medium, '.dw-task-list-head > span:nth-child(2)', 'display')).toBe('none');
    expect(declaration(medium, '.dw-task-row > .dw-task-cell:first-of-type', 'display')).toBe('none');
  });

  it('composes each authoritative board list with compatible canonical hub filters', () => {
    expect(boardFilterKey(null, 'waiting')).toBe('board=waiting');
    expect(boardFilterKey('status=todo&urgency=high&assignee=u1&topic=t1&order=urgency', 'no-agent')).toBe(
      'status=todo&urgency=high&assignee=u1&topic=t1&board=no_agent&order=urgency',
    );
    expect(boardFilterKey('working', 'waiting')).toBe('state=working&board=waiting');
    expect(boardFilterKey('overview=answer', 'waiting')).toBe('overview=answer&board=waiting');
    expect(boardFilterKey('overview=answer', 'working')).toBeUndefined();
    expect(boardFilterKey('overview=answer', 'closed')).toBeUndefined();
    expect(boardFilterKey('board=waiting', 'waiting')).toBe('board=waiting');
    expect(boardFilterKey('board=waiting', 'working')).toBeUndefined();
    expect(boardFilterKey('board=waiting', 'closed')).toBeUndefined();
    expect(boardFilterKey('overview=unknown', 'no-agent')).toBeUndefined();
    expect(boardFilterKey('closed', 'closed')).toBe('closed');
    expect(boardFilterKey('closed', 'waiting')).toBeUndefined();
    expect(boardFilterKey('failed', 'closed')).toBeUndefined();
    expect(boardFilterKey('failed', 'no-agent')).toBe('state=failed&board=no_agent');
  });

  it('composes exact list situations with compatible canonical hub filters', () => {
    expect(listSituationFilterKey(null, 'answer')).toBe('overview=answer');
    expect(listSituationFilterKey('status=todo&order=urgency', 'result')).toBe(
      'status=todo&overview=result&order=urgency',
    );
    expect(listSituationFilterKey('overview=answer', 'answer')).toBe('overview=answer');
    expect(listSituationFilterKey('overview=answer', 'working')).toBeUndefined();
    expect(listSituationFilterKey('board=no_agent', 'result')).toBe('overview=result&board=no_agent');
    expect(listSituationFilterKey('board=waiting', 'result')).toBeUndefined();
    expect(listSituationFilterKey('closed', 'answer')).toBeUndefined();
    expect(listSituationFilterKey(null, 'closed')).toBe('closed');
  });

  it('merges the readable workgroups newest activity first and never requests the others', async () => {
    const { t, research, secret, old } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report', 'Invoice check']));
    expect(screen.getByTestId('tasks.overview.title')).toHaveTextContent('Tasks');
    expect(screen.getAllByTestId('tasks.row.wg').map((node) => node.textContent)).toEqual([
      'Default',
      'Research',
      'Default',
    ]);
    const owners: string[] = [];
    for (const title of ['Weekly report', 'Market report', 'Invoice check']) {
      const row = screen
        .getAllByTestId('tasks.row')
        .find((node) => within(node).getByTestId('tasks.row.title').textContent === title)!;
      expect(within(row).queryByTestId('tasks.row.owner')).toBeNull();
      fireEvent.click(within(row).getByTestId('tasks.row.preview'));
      owners.push(within(screen.getByTestId('tasks.preview')).getByTestId('tasks.row.owner').textContent ?? '');
    }
    expect(owners).toEqual(['Bob', 'Ada', 'Ada']);
    const requested = listed(t);
    for (const wg of [t.wg, research, old]) expect(requested).toContain(`/v1/workgroups/${wg}/tasks`);
    expect([...requested].some((target) => target.includes(secret))).toBe(false);
    const options = within(screen.getByTestId('tasks.filter.wg')).getAllByRole('option');
    expect(options.map((node) => node.textContent)).toEqual([
      'All workgroups',
      'Default',
      'Research',
      'Workgroup (archived)',
    ]);
  });

  it('shows resolved task labels and fallbacks in the List and Board presentations', async () => {
    const t = await taskWorld();
    const task = 'presentation-fallbacks';
    const topic = await idOf('presentation-topic');
    const nameEventId = `${t.wg}-2`;
    putEvents(t.store, t.org, [
      event(t, t.org, 1, { kind: 'topic.profile', ref: topic, author: t.me.id }, { name: 'Planning' }),
    ]);
    putEvents(t.store, t.wg, [
      event(t, t.wg, 1, { kind: 'task.meta', task, author: t.me.id }, { title: 'Plan the fallback states' }),
    ]);
    const row = taskRow(t, { task_id: task, name_event_id: nameEventId, number: 7, topic_id: topic });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      const params = new URL(target, 'https://hub.example').searchParams;
      const stage = params.get('state') === 'closed' ? 'closed' : params.get('overview');
      return { tasks: stage === null || stage === 'waiting' ? [row] : [], next_before: null };
    });
    for (const scope of [t.org, t.wg]) {
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));
    }

    mount(t);
    const listRow = await screen.findByTestId('tasks.row');
    expect(within(listRow).getByTestId('tasks.row.wg')).toHaveTextContent('Workgroup');
    expect(within(listRow).queryByTestId('tasks.row.topic')).toBeNull();
    expect(within(listRow).queryByTestId('tasks.row.agent.name')).toBeNull();
    const preview = () => screen.getByTestId('tasks.preview');
    expect(within(preview()).getByTestId('tasks.row.topic')).toHaveTextContent(/^Planning$/);
    expect(within(preview()).getByTestId('tasks.row.agent')).toHaveTextContent('#7');
    expect(within(preview()).queryByTestId('tasks.row.agent.name')).toBeNull();

    act(() => {
      putEvents(t.store, t.wg, [
        event(
          t,
          t.wg,
          2,
          { id: nameEventId, kind: 'task.agent_name', task, author: t.me.id },
          { name: 'Planning agent' },
        ),
      ]);
    });
    expect(within(preview()).getByTestId('tasks.row.agent')).toHaveTextContent('#7');
    expect(within(preview()).queryByTestId('tasks.row.agent.name')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Board' }));
    const card = await screen.findByTestId('tasks.board.card');
    expect(within(card).getByTestId('tasks.row.wg')).toHaveTextContent('Workgroup');
  });

  it('keeps merge and paused states aligned in List and Board without cached attention', async () => {
    const t = await taskWorld();
    const row = taskRow(t, {
      task_id: 'situation-hint',
      state: 'failed',
      main_session_id: 'session-situation-hint',
    });
    const stageOf = { merge: 'waiting', paused: 'no_agent' } as const;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      const params = new URL(target, 'https://hub.example').searchParams;
      const situation = params.get('situation');
      const stage = situation === 'merge' || situation === 'paused' ? stageOf[situation] : null;
      return {
        tasks: stage !== null && (params.get('overview') === null || params.get('overview') === stage) ? [row] : [],
        next_before: null,
      };
    });

    mount(t);
    for (const situation of ['merge', 'paused'] as const) {
      fireEvent.change(screen.getByTestId('tickets.filter.overview'), { target: { value: situation } });
      await waitFor(() => expect(screen.getByTestId('tasks.row.state')).toHaveAttribute('data-agent', situation));
      const listState = screen.getByTestId('tasks.row.state').getAttribute('data-agent');

      fireEvent.click(screen.getByTestId('tasks.view.board'));
      fireEvent.click(await screen.findByTestId('tasks.board.card.title'));
      expect(
        within(screen.getByTestId('tasks.preview.modal')).getByTestId('tasks.preview.state').getAttribute('data-agent'),
      ).toBe(listState);
      fireEvent.click(screen.getByTestId('tasks.preview.close'));
      fireEvent.click(screen.getByTestId('tasks.view.list'));
    }
  });

  it('keeps the handle when a List row deduplicates its automatic agent name against the task title', async () => {
    const t = await taskWorld();
    const task = 'automatic-name-handle';
    putEvents(t.store, t.wg, [
      event(t, t.wg, 1, { kind: 'task.meta', task, author: t.me.id }, { title: 'Review compact rows' }),
    ]);
    const row = taskRow(t, { task_id: task, number: 7 });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [row], next_before: null }));

    mount(t);
    const listRow = await screen.findByTestId('tasks.row');
    expect(within(listRow).queryByTestId('tasks.row.agent')).toBeNull();
    const preview = screen.getByTestId('tasks.preview');
    expect(within(preview).getByTestId('tasks.row.agent')).toHaveTextContent('#7');
    expect(within(preview).queryByTestId('tasks.row.agent.name')).toBeNull();
    expect(within(preview).getByTestId('tasks.row.agent.handle')).toHaveTextContent('#7');
  });

  it('shows the to-do status in a List row that already has a main session', async () => {
    const t = await taskWorld();
    const task = 'todo-with-session';
    putEvents(t.store, t.wg, [
      event(t, t.wg, 1, { kind: 'task.meta', task, author: t.me.id }, { title: 'Keep the ticket status visible' }),
    ]);
    const row = taskRow(t, { task_id: task, status: 'todo' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [row], next_before: null }));

    mount(t);
    const listRow = await screen.findByTestId('tasks.row');
    expect(within(listRow).queryByTestId('tasks.row.status')).toBeNull();
    expect(within(screen.getByTestId('tasks.preview')).getByTestId('tasks.row.status')).toHaveTextContent(/^To do$/);
  });

  it('shows normal urgency in every List row', async () => {
    const t = await taskWorld();
    const task = 'normal-urgency';
    putEvents(t.store, t.wg, [
      event(t, t.wg, 1, { kind: 'task.meta', task, author: t.me.id }, { title: 'Keep normal urgency visible' }),
    ]);
    const row = taskRow(t, { task_id: task, urgency: 'normal' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [row], next_before: null }));

    mount(t);
    const listRow = await screen.findByTestId('tasks.row');
    expect(within(listRow).queryByTestId('tasks.row.urgency')).toBeNull();
    expect(within(screen.getByTestId('tasks.preview')).getByTestId('tasks.row.urgency')).toHaveTextContent(/^Normal$/);
  });

  it('shows established situation words, stage fallbacks, activity and the preview facts', async () => {
    const t = await taskWorld();
    const now = Date.now();
    const iso = (ms: number) => new Date(ms).toISOString();
    const localAt = (daysAgo: number, hours: number, minutes: number) => {
      const date = new Date();
      date.setDate(date.getDate() - daysAgo);
      date.setHours(hours, minutes, 0, 0);
      return date.toISOString();
    };
    const topic = await idOf('stage-topic');
    const titleId = 'stage-unverifiable-title';
    const questionTask = 'stage-wait-mins';
    const operationId = '0190f000-0000-7000-8000-0000000000c1';
    const device = '0190f000-0000-7000-8000-0000000000d1';
    const question = 'Shall the agent file the notes?';
    putEvents(t.store, t.org, [
      event(t, t.org, 1, { kind: 'member.profile', ref: t.me.id, author: t.me.id }, { display_name: 'Ada' }),
      event(t, t.org, 2, { kind: 'topic.profile', ref: topic, author: t.me.id }, { name: 'Planning' }),
    ]);
    const titled = (task: string, title: string, seq: number) =>
      event(t, t.wg, seq, { kind: 'task.meta', task, author: t.me.id }, { title });
    putEvents(t.store, t.wg, [
      titled('stage-wait-secs', 'Fee line', 1),
      titled(questionTask, 'Release notes', 2),
      titled('stage-work-hours', 'Round the rate', 3),
      titled('stage-work-days', 'Summarize the api', 4),
      titled('stage-none-today', 'Invoice plan', 5),
      titled('stage-none-yesterday', 'Check subscriptions', 6),
      titled('stage-closed-today', 'Explain the repository', 7),
      titled('stage-closed-older', 'Split the template', 8),
      event(
        t,
        t.wg,
        9,
        { kind: 'operation.params', task: questionTask, ref: operationId, author: device },
        { operation_id: operationId, type: 'human.question', params: { question } },
      ),
      {
        org: t.org,
        scopeId: t.wg,
        scopeSeq: 10,
        receivedAt: null,
        event: { header: { id: titleId } },
        status: 'unverifiable',
        code: 'sig_invalid',
        header: null,
        body: null,
      },
    ]);
    putOperations(t.store, [
      {
        operation_id: operationId,
        org_id: t.org,
        wg_id: t.wg,
        task_id: questionTask,
        session_id: 'session-stage-wait-mins',
        device_id: device,
        actor_id: device,
        type: 'human.question',
        state: 'succeeded',
        error_code: null,
        retryable: false,
        duplicate_of: null,
        attempt: 1,
        params_event_id: null,
        result_event_id: null,
        created_at: iso(now),
        decided_at: null,
        started_at: null,
        finished_at: null,
      },
    ]);
    act(() => {
      setActiveOrg(t.store, t.org);
      queueAttention(t.store, attention('stage-wait-secs'));
      queueAttention(t.store, attention(questionTask, { ref_id: operationId }));
      flushAttention(t.store);
    });
    const mode = {
      mode: 'a38',
      version: 1,
      chosen_by: t.me.id,
      way: 'web' as const,
      origin_task: null,
      changed_at: iso(now),
    };
    const rows = [
      taskRow(t, { task_id: 'stage-wait-secs', state: 'working', last_activity_at: iso(now - 10_000) }),
      taskRow(t, {
        task_id: questionTask,
        state: 'working',
        main_session_id: 'session-stage-wait-mins',
        last_activity_at: iso(now - 6 * 60_000),
      }),
      taskRow(t, {
        task_id: 'stage-work-hours',
        state: 'working',
        last_activity_at: iso(now - (2 * 60 + 5) * 60_000),
        assignee_id: t.me.id,
        topic_id: topic,
        status: 'todo',
        urgency: 'high',
        number: 4,
        modes: [mode],
        analysis: { scope: 'wg', since: '2026-11-01T00:00:00.000Z', until: '2026-11-08T00:00:00.000Z' },
      }),
      taskRow(t, {
        task_id: 'stage-work-days',
        state: 'working',
        last_activity_at: iso(now - (3 * 24 + 1) * 60 * 60_000),
      }),
      taskRow(t, { task_id: 'stage-none-today', state: 'idle', main_session_id: null, last_activity_at: iso(now) }),
      taskRow(t, {
        task_id: 'stage-none-yesterday',
        state: 'idle',
        main_session_id: null,
        last_activity_at: localAt(1, 15, 40),
      }),
      taskRow(t, {
        task_id: 'stage-none-older',
        state: 'idle',
        main_session_id: null,
        last_activity_at: localAt(10, 9, 18),
      }),
      taskRow(t, { task_id: 'stage-closed-today', state: 'closed', last_activity_at: iso(now) }),
      taskRow(t, { task_id: 'stage-closed-older', state: 'closed', last_activity_at: localAt(10, 9, 12) }),
      taskRow(t, {
        task_id: 'stage-unverifiable',
        state: 'idle',
        main_session_id: null,
        title_event_id: titleId,
        last_activity_at: iso(now),
      }),
    ];
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: rows, next_before: null }));
    t.client.on('GET /v1/modes', () => ({ modes: [] }));
    for (const scope of [t.org, t.wg]) {
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    }

    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(10));

    const listedRow = (id: string) => {
      const found = screen.getAllByTestId('tasks.row').find((node) => node.getAttribute('data-task') === id);
      expect(found).toBeTruthy();
      return found!;
    };
    const openPreview = (id: string) => {
      const row = listedRow(id);
      fireEvent.click(within(row).getByTestId('tasks.row.preview'));
      return { row, preview: screen.getByTestId('tasks.preview') };
    };
    const expectStage = (id: string, stage: RegExp, activity: RegExp) => {
      const row = listedRow(id);
      expect(within(row).getByTestId('tasks.row.state')).toHaveTextContent(stage);
      const phrase = within(row).getByTestId('tasks.row.activity');
      expect(phrase).toHaveTextContent(activity);
      expect(phrase).not.toHaveTextContent(/\d{2}:\d{2}:\d{2}/);
      expect(within(row).queryByTestId('tasks.row.open')).toBeNull();
      expect(within(row).queryByTestId('tasks.row.agent')).toBeNull();
      expect(within(row).queryByTestId('tasks.row.status')).toBeNull();
    };

    expectStage('stage-wait-secs', /^Waiting for an answer$/, /^Waiting for a few sec$/);
    expectStage(questionTask, /^Waiting for an answer$/, /^Waiting for 6 min$/);
    expectStage('stage-work-hours', /^Running$/, /^Active 2 h ago$/);
    expectStage('stage-work-days', /^Running$/, /^Active 3 d ago$/);
    expectStage('stage-none-today', /^No agent started$/, /^Today \d{2}:\d{2}$/);
    expectStage('stage-none-yesterday', /^No agent started$/, /^Yesterday \d{2}:\d{2}$/);
    expectStage('stage-none-older', /^No agent started$/, /09:18$/);
    expectStage('stage-closed-today', /^Closed$/, /^Done at \d{2}:\d{2}$/);
    expectStage('stage-closed-older', /^Closed$/, /^Done on /);

    const pending = openPreview('stage-wait-secs');
    expect(within(pending.preview).queryByTestId('tasks.preview.question')).toBeNull();

    const asked = openPreview(questionTask);
    const aside = asked.preview.closest('aside')!;
    const heading = within(aside).getByRole('heading', { level: 2 });
    expect(aside.getAttribute('aria-labelledby')).toBe(heading.id);
    expect(heading).toHaveTextContent('Release notes');
    expect(within(asked.preview).getByTestId('tasks.row.owner')).toHaveTextContent('Ada');
    expect(within(asked.preview).getByTestId('tasks.preview.question-heading')).toHaveTextContent('Specific question');
    expect(within(asked.preview).getByTestId('tasks.preview.question')).toHaveTextContent(question);
    expect(within(asked.preview).getByTestId('tasks.preview.activity')).toHaveTextContent(/^Waiting for 6 min$/);
    expect(within(asked.row).queryByTestId('tasks.preview.question')).toBeNull();

    const rich = openPreview('stage-work-hours');
    expect(within(rich.preview).getByRole('heading', { level: 2 })).toHaveTextContent('Round the rate');
    expect(within(rich.preview).getByTestId('tasks.row.modes')).toHaveTextContent('a38');
    expect(within(rich.preview).getByTestId('tasks.row.person')).toHaveTextContent(/^Ada$/);
    expect(within(rich.preview).getByTestId('tasks.row.topic')).toHaveTextContent(/^Planning$/);
    expect(within(rich.preview).getByTestId('tasks.row.analysis')).toHaveTextContent('Analysis');
    expect(within(rich.preview).getByTestId('tasks.row.status')).toHaveTextContent(/^To do$/);
    expect(within(rich.preview).getByTestId('tasks.row.urgency')).toHaveTextContent(/^High$/);
    expect(within(rich.preview).getByTestId('tasks.row.agent.handle')).toHaveTextContent('#4');
    expect(within(rich.row).queryByTestId('tasks.row.modes')).toBeNull();
    expect(within(rich.row).queryByTestId('tasks.row.person')).toBeNull();
    expect(within(rich.row).queryByTestId('tasks.row.topic')).toBeNull();
    expect(within(rich.row).queryByTestId('tasks.row.analysis')).toBeNull();
    const created = within(rich.preview).getByTestId('tasks.preview.created');
    expect(created.textContent ?? '').not.toMatch(/\d{2}:\d{2}:\d{2}/);
    expect(created.getAttribute('title') ?? '').toMatch(/\d{2}:\d{2}:\d{2}/);
    expect(within(rich.preview).queryByTestId('tasks.preview.question')).toBeNull();
    expect(
      within(rich.preview)
        .getAllByRole('term')
        .map((node) => node.textContent),
    ).toEqual([
      'Workgroup',
      'Owner',
      'Activity',
      'Agent',
      'Modes',
      'Ticket status',
      'Urgency',
      'Person',
      'Topic',
      'Analysis',
      'Created',
    ]);

    const bare = openPreview('stage-none-older');
    expect(within(bare.preview).getByRole('heading', { level: 2 })).toHaveTextContent('Loading title …');
    expect(within(bare.preview).getByTestId('tasks.row.owner')).toHaveTextContent('Not assigned yet');
    expect(within(bare.preview).getByTestId('tasks.row.owner')).not.toHaveTextContent(/^Member$/);
    expect(
      within(bare.preview)
        .getAllByRole('term')
        .map((node) => node.textContent),
    ).toEqual(['Workgroup', 'Owner', 'Activity', 'Agent', 'Ticket status', 'Urgency', 'Created']);
    expect(createI18n('de').t('tasks.preview.unassigned')).toBe('Noch nicht zugewiesen');
    expect(createI18n('de').t('tasks.preview.unassigned')).not.toBe(createI18n('de').t('tasks.owner.unknown'));
    expect(within(bare.preview).queryByTestId('tasks.row.person')).toBeNull();
    expect(within(bare.preview).queryByTestId('tasks.row.topic')).toBeNull();
    expect(within(bare.preview).queryByTestId('tasks.row.modes')).toBeNull();
    expect(within(bare.preview).queryByTestId('tasks.row.analysis')).toBeNull();

    const broken = openPreview('stage-unverifiable');
    expect(within(broken.preview).getByRole('heading', { level: 2 })).toHaveTextContent(
      'Unverifiable title (sig_invalid)',
    );
  });

  it('names an unverifiable task in the phone sheet and keeps the aside off', async () => {
    const original = window.matchMedia;
    type MutableMedia = EventTarget & { matches: boolean; media: string };
    const makeMedia = (media: string, matches: boolean): MutableMedia => {
      const target = new EventTarget() as MutableMedia;
      target.matches = matches;
      target.media = media;
      return Object.assign(target, {
        onchange: null,
        addListener: (listener: EventListener) => target.addEventListener('change', listener),
        removeListener: (listener: EventListener) => target.removeEventListener('change', listener),
      });
    };
    window.matchMedia = vi.fn((query: string) =>
      makeMedia(query, query !== '(max-width: 767px)'),
    ) as unknown as typeof window.matchMedia;
    try {
      const t = await taskWorld();
      const titleId = 'sheet-unverifiable-title';
      putEvents(t.store, t.wg, [
        {
          org: t.org,
          scopeId: t.wg,
          scopeSeq: 1,
          receivedAt: null,
          event: { header: { id: titleId } },
          status: 'unverifiable',
          code: 'sig_invalid',
          header: null,
          body: null,
        },
      ]);
      const row = taskRow(t, {
        task_id: 'sheet-unverifiable',
        state: 'idle',
        main_session_id: null,
        title_event_id: titleId,
      });
      t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [row], next_before: null }));
      for (const scope of [t.org, t.wg]) {
        t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
      }
      mount(t);
      const listRow = await screen.findByTestId('tasks.row');
      expect(document.querySelector('aside.dw-task-preview')).toBeNull();
      fireEvent.click(within(listRow).getByTestId('tasks.row.preview'));
      const modal = screen.getByTestId('tasks.preview.modal');
      expect(within(modal).getByRole('heading', { level: 2 })).toHaveTextContent('Unverifiable title (sig_invalid)');
      expect(within(modal).queryByTestId('tasks.preview.title')).toBeNull();
      expect(document.querySelector('aside.dw-task-preview')).toBeNull();
    } finally {
      window.matchMedia = original;
    }
  });

  it('reloads the authoritative open board lists after a live attention change', async () => {
    const { t } = await world();
    mount(t, 'en', '?view=board');
    await waitFor(() => expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(3));
    const openCalls = () =>
      t.client.calls.filter((call) => /[?&]overview=(waiting|working|no_agent)(?:&|$)/.test(call.target)).length;
    const before = openCalls();
    act(() => {
      setActiveOrg(t.store, t.org);
      queueAttention(t.store, attention('d1'));
      flushAttention(t.store);
    });
    expect(openCalls() - before).toBe(9); // three overview lists across the three readable workgroups
  });

  it.each(['live attention change', 'reconnect round'] as const)(
    'drops an older-page card from its stale board stage after an authoritative %s',
    async (reload) => {
      const t = await taskWorld();
      const task = 'moved-past-first-page';
      const cursor = 'eyJzdGFnZSI6IndhaXRpbmciLCJwYWdlIjoyfQ';
      const firstPage = Array.from({ length: 50 }, (_, index) =>
        taskRow(t, { task_id: `waiting-${String(index).padStart(2, '0')}`, last_activity_at: at(9) }),
      );
      const older = taskRow(t, { task_id: task, last_activity_at: at(1) });
      let authoritativeStage: 'waiting' | 'working' = 'waiting';
      const route = `GET /v1/workgroups/${t.wg}/tasks`;
      t.client.on(route, (_body, target) => {
        const params = new URL(target, 'https://hub.example').searchParams;
        const stage = params.get('state') === 'closed' ? 'closed' : params.get('overview');
        const before = params.get('before');
        if (stage === 'waiting' && before === null) return { tasks: firstPage, next_before: cursor };
        if (stage === 'waiting' && before === cursor)
          return { tasks: authoritativeStage === 'waiting' ? [older] : [], next_before: null };
        if (stage === 'working') return { tasks: authoritativeStage === 'working' ? [older] : [], next_before: null };
        if (stage === 'no_agent' || stage === 'closed') return { tasks: [], next_before: null };
        throw new Error(`unexpected board request: ${target}`);
      });
      for (const scope of [t.org, t.wg])
        t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));

      const calls = (stage: string, before: string | null) =>
        t.client.of(route).filter((call) => {
          const params = new URL(call.target, 'https://hub.example').searchParams;
          return params.get('overview') === stage && params.get('before') === before;
        }).length;
      const cards = (stage: 'waiting' | 'working') =>
        within(screen.getByTestId(`tasks.board.stage.${stage}`)).queryAllByTestId('tasks.board.card');
      const taskCards = (stage: 'waiting' | 'working') =>
        cards(stage).filter((card) => card.getAttribute('data-task') === task);
      const visibleTaskCards = () =>
        screen.getAllByTestId('tasks.board.card').filter((card) => card.getAttribute('data-task') === task);

      mount(t, 'en', '?view=board');
      await waitFor(() => expect(cards('waiting')).toHaveLength(50));
      fireEvent.click(screen.getByTestId('tasks.board.waiting.load-more'));
      await waitFor(() => expect(calls('waiting', cursor)).toBe(1));
      await waitFor(() => expect(taskCards('waiting')).toHaveLength(1));

      const waitingReloads = calls('waiting', null);
      const workingReloads = calls('working', null);
      authoritativeStage = 'working';
      act(() => {
        setActiveOrg(t.store, t.org);
        if (reload === 'live attention change') {
          applyFrame(
            t.store,
            'attention',
            attention(task, { category: 'working', reason: 'working', seq: 2, since: at(9), updated_at: at(9) }),
            0,
          );
          flushAttention(t.store);
        } else {
          applyFrame(t.store, 'hello', { heads: {}, hub_time: '2026-11-22T12:00:00Z' }, 0, frameHandlers());
        }
      });

      await waitFor(() => expect(calls('waiting', null)).toBe(waitingReloads + 1));
      await waitFor(() => expect(calls('working', null)).toBe(workingReloads + 1));
      await waitFor(() => expect(taskCards('working')).toHaveLength(1));
      expect(taskCards('waiting')).toHaveLength(0);
      expect(visibleTaskCards()).toHaveLength(1);

      fireEvent.click(screen.getByTestId('tasks.board.waiting.load-more'));
      await waitFor(() => expect(calls('waiting', cursor)).toBe(2));
      expect(taskCards('waiting')).toHaveLength(0);
      expect(visibleTaskCards()).toHaveLength(1);
    },
  );

  it('drops an older-page Closed card after an authoritative reopen over reconnect', async () => {
    const t = await taskWorld();
    const task = 'reopened-past-first-closed-page';
    const closedCursor = 'eyJzdGF0ZSI6ImNsb3NlZCIsInBhZ2UiOjJ9';
    const workingCursor = 'eyJzdGF0ZSI6IndvcmtpbmciLCJwYWdlIjoyfQ';
    const closedFirstPage = Array.from({ length: 50 }, (_, index) =>
      taskRow(t, {
        task_id: `closed-${String(index).padStart(2, '0')}`,
        state: 'closed',
        last_activity_at: at(9),
      }),
    );
    const workingFirstPage = Array.from({ length: 50 }, (_, index) =>
      taskRow(t, {
        task_id: `working-${String(index).padStart(2, '0')}`,
        state: 'working',
        last_activity_at: at(11),
      }),
    );
    const closed = taskRow(t, { task_id: task, state: 'closed', last_activity_at: at(1) });
    const reopened = taskRow(t, { task_id: task, state: 'working', last_activity_at: at(10) });
    let isReopened = false;
    const route = `GET /v1/workgroups/${t.wg}/tasks`;
    t.client.on(route, (_body, target) => {
      const params = new URL(target, 'https://hub.example').searchParams;
      const stage = params.get('state') === 'closed' ? 'closed' : params.get('overview');
      const before = params.get('before');
      if (stage === 'closed' && before === null) return { tasks: closedFirstPage, next_before: closedCursor };
      if (stage === 'closed' && before === closedCursor)
        return { tasks: isReopened ? [] : [closed], next_before: null };
      if (stage === 'working' && before === null)
        return isReopened ? { tasks: workingFirstPage, next_before: workingCursor } : { tasks: [], next_before: null };
      if (stage === 'working' && before === workingCursor)
        return { tasks: isReopened ? [reopened] : [], next_before: null };
      if (stage === 'waiting' || stage === 'no_agent') return { tasks: [], next_before: null };
      throw new Error(`unexpected board request: ${target}`);
    });
    for (const scope of [t.org, t.wg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));

    const calls = (stage: 'closed' | 'working', before: string | null) =>
      t.client.of(route).filter((call) => {
        const params = new URL(call.target, 'https://hub.example').searchParams;
        const requested = params.get('state') === 'closed' ? 'closed' : params.get('overview');
        return requested === stage && params.get('before') === before;
      }).length;
    const taskCards = (stage: 'closed' | 'working') =>
      within(screen.getByTestId(`tasks.board.stage.${stage}`))
        .queryAllByTestId('tasks.board.card')
        .filter((card) => card.getAttribute('data-task') === task);
    const visibleTaskCards = () =>
      screen.getAllByTestId('tasks.board.card').filter((card) => card.getAttribute('data-task') === task);

    mount(t, 'en', '?view=board');
    await waitFor(() =>
      expect(within(screen.getByTestId('tasks.board.stage.closed')).queryAllByTestId('tasks.board.card')).toHaveLength(
        50,
      ),
    );
    fireEvent.click(screen.getByTestId('tasks.board.closed.load-more'));
    await waitFor(() => expect(calls('closed', closedCursor)).toBe(1));
    await waitFor(() => expect(taskCards('closed')).toHaveLength(1));

    const closedReloads = calls('closed', null);
    const workingReloads = calls('working', null);
    isReopened = true;
    act(() => {
      applyFrame(t.store, 'hello', { heads: {}, hub_time: '2026-11-22T12:00:00Z' }, 0, frameHandlers());
    });

    await waitFor(() => expect(calls('closed', null)).toBe(closedReloads + 1));
    await waitFor(() => expect(calls('working', null)).toBe(workingReloads + 1));
    await waitFor(() =>
      expect(within(screen.getByTestId('tasks.board.stage.working')).queryAllByTestId('tasks.board.card')).toHaveLength(
        50,
      ),
    );
    await waitFor(() => expect(taskCards('closed')).toHaveLength(0));
    expect(taskCards('working')).toHaveLength(0);
    expect(visibleTaskCards()).toHaveLength(0);

    fireEvent.click(screen.getByTestId('tasks.board.working.load-more'));
    await waitFor(() => expect(calls('working', workingCursor)).toBe(1));
    await waitFor(() => expect(taskCards('working')).toHaveLength(1));
    expect(taskCards('closed')).toHaveLength(0);
    expect(visibleTaskCards()).toHaveLength(1);
  });

  it('refreshes stale Board stages for non-live organizations without polling the active organization', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const t = await taskWorld();
      const other = new World(await idOf('overview fallback org'), await idOf('overview fallback wg'));
      other.add(t.me);
      await other.batch(t.me, [
        { type: 'genesis', subject: t.me.id, pub: t.me.identity.public(), default_wg: other.defaultWg, private: false },
      ]);
      ensureOrg(t.store, other.org);
      setLog(t.store, other.org, other.log!);
      t.store.update('me', (me) => ({
        ...me,
        profile: {
          orgs: [
            { org_id: t.org, role: 'admin', private: true, default_wg: t.wg },
            { org_id: other.org, role: 'admin', private: false, default_wg: other.defaultWg },
          ],
        },
      }));
      setActiveOrg(t.store, t.org);

      const task = 'other-org-moved-past-first-page';
      const cursor = 'eyJvcmdhbml6YXRpb24iOiJvdGhlciIsInBhZ2UiOjJ9';
      const firstPage = Array.from({ length: 50 }, (_, index) =>
        taskRow(t, {
          task_id: `other-waiting-${String(index).padStart(2, '0')}`,
          org_id: other.org,
          wg_id: other.defaultWg,
          last_activity_at: at(9),
        }),
      );
      const older = (state: 'waiting' | 'working' | 'closed') =>
        taskRow(t, {
          task_id: task,
          org_id: other.org,
          wg_id: other.defaultWg,
          state,
          state_at: state === 'waiting' ? at(1) : at(10),
          last_activity_at: state === 'waiting' ? at(1) : at(10),
        });
      let authoritativeStage: 'waiting' | 'working' | 'closed' = 'waiting';
      const activeRoute = `GET /v1/workgroups/${t.wg}/tasks`;
      const otherRoute = `GET /v1/workgroups/${other.defaultWg}/tasks`;
      t.client.on(activeRoute, () => ({ tasks: [], next_before: null }));
      t.client.on(otherRoute, (_body, target) => {
        const params = new URL(target, 'https://hub.example').searchParams;
        const stage = params.get('state') === 'closed' ? 'closed' : params.get('overview');
        const before = params.get('before');
        if (stage === 'waiting' && before === null) return { tasks: firstPage, next_before: cursor };
        if (stage === 'waiting' && before === cursor)
          return { tasks: authoritativeStage === 'waiting' ? [older('waiting')] : [], next_before: null };
        if (stage === 'working')
          return { tasks: authoritativeStage === 'working' ? [older('working')] : [], next_before: null };
        if (stage === 'closed')
          return { tasks: authoritativeStage === 'closed' ? [older('closed')] : [], next_before: null };
        if (stage === 'no_agent') return { tasks: [], next_before: null };
        throw new Error(`unexpected board request: ${target}`);
      });
      for (const scope of [t.org, t.wg, other.org, other.defaultWg])
        t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));

      const cards = (stage: 'waiting' | 'working' | 'closed') =>
        within(screen.getByTestId(`tasks.board.stage.${stage}`))
          .queryAllByTestId('tasks.board.card')
          .filter((card) => card.getAttribute('data-task') === task);
      const taskCards = () =>
        screen.queryAllByTestId('tasks.board.card').filter((card) => card.getAttribute('data-task') === task);
      const stageCalls = (route: string, stage: string) =>
        t.client.of(route).filter((call) => {
          const params = new URL(call.target, 'https://hub.example').searchParams;
          const requested = params.get('state') === 'closed' ? 'closed' : params.get('overview');
          return requested === stage && params.get('before') === null;
        }).length;
      const stages = ['waiting', 'working', 'no_agent', 'closed'] as const;
      const stageCounts = () => stages.map((stage) => stageCalls(otherRoute, stage));
      const expectOneRefresh = async (before: readonly number[]) => {
        await waitFor(() => expect(stageCounts()).toEqual(before.map((count) => count + 1)));
      };

      mount(t, 'en', '?view=board');
      await waitFor(() => expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(50));
      fireEvent.click(screen.getByTestId('tasks.board.waiting.load-more'));
      await waitFor(() => expect(cards('waiting')).toHaveLength(1));
      const activeRequests = t.client.of(activeRoute).length;
      const beforeClose = stageCounts();

      authoritativeStage = 'closed';
      act(() => vi.advanceTimersByTime(OTHER_ORGS_MS));

      await expectOneRefresh(beforeClose);
      await waitFor(() => expect(cards('closed')).toHaveLength(1));
      expect(cards('waiting')).toHaveLength(0);
      expect(taskCards()).toHaveLength(1);

      const beforeOpen = stageCounts();
      authoritativeStage = 'working';
      act(() => vi.advanceTimersByTime(OTHER_ORGS_MS));

      await expectOneRefresh(beforeOpen);
      await waitFor(() => expect(cards('working')).toHaveLength(1));
      expect(cards('closed')).toHaveLength(0);
      expect(taskCards()).toHaveLength(1);
      expect(t.client.of(activeRoute)).toHaveLength(activeRequests);
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not start a second fallback refresh while the previous Board refresh is pending', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const { t, other, otherRoute } = await fallbackBoardWorld('pending Board refresh');
      const empty = { tasks: [], next_before: null };
      let blocked = false;
      let release!: (value: typeof empty) => void;
      const pending = new Promise<typeof empty>((resolve) => {
        release = resolve;
      });
      t.client.on(otherRoute, () => (blocked ? pending : empty));

      mount(t, 'en', '?view=board');
      await waitFor(() => expect(t.client.of(otherRoute)).toHaveLength(4));
      await waitForBoardReady(t, other.defaultWg);
      blocked = true;
      act(() => vi.advanceTimersByTime(OTHER_ORGS_MS));
      await waitFor(() => expect(t.client.of(otherRoute)).toHaveLength(8));

      act(() => vi.advanceTimersByTime(OTHER_ORGS_MS));
      expect(t.client.of(otherRoute)).toHaveLength(8);

      blocked = false;
      await act(async () => {
        release(empty);
        await pending;
        await Promise.resolve();
      });
      await waitForBoardReady(t, other.defaultWg);
      act(() => vi.advanceTimersByTime(OTHER_ORGS_MS));
      await waitFor(() => expect(t.client.of(otherRoute)).toHaveLength(12));
    } finally {
      vi.useRealTimers();
    }
  });

  it('waits for a loading Board page before the next fallback refresh', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const { t, other, otherRoute } = await fallbackBoardWorld('loading Board page');
      t.client.on(otherRoute, () => ({ tasks: [], next_before: null }));
      mount(t, 'en', '?view=board');
      await waitFor(() => expect(t.client.of(otherRoute)).toHaveLength(4));
      await waitForBoardReady(t, other.defaultWg);

      const waiting = boardFilterKey(null, 'waiting')!;
      act(() => listLoading(t.store, other.defaultWg, waiting));
      act(() => vi.advanceTimersByTime(OTHER_ORGS_MS));
      expect(t.client.of(otherRoute)).toHaveLength(4);

      act(() =>
        listPage(t.store, {
          wg: other.defaultWg,
          state: waiting,
          rows: [],
          nextBefore: null,
          first: true,
        }),
      );
      act(() => vi.advanceTimersByTime(OTHER_ORGS_MS));
      await waitFor(() => expect(t.client.of(otherRoute)).toHaveLength(8));
    } finally {
      vi.useRealTimers();
    }
  });

  it(LIST_HISTORY, async () => {
    const { t } = await world();
    const router = mount(t);
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Market report', 'Invoice check']));
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(screen.getByTestId('tasks.view.list')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('tasks.preview.created')).toBeVisible();
    const previews = screen.getAllByTestId('tasks.row.preview');
    expect(previews[0]).toHaveAttribute('aria-current', 'true');
    expect(previews[1]).not.toHaveAttribute('aria-current');
    expect(previews[0]).not.toHaveAttribute('aria-expanded');
    const market = previews[1]!;
    const marketRow = market.closest('li')!;
    expect(within(marketRow).getByTestId('tasks.row.title')).toHaveTextContent('Market report');
    expect(within(marketRow).getByTestId('tasks.row.wg')).toHaveTextContent('Research');
    expect(within(marketRow).getByTestId('tasks.row.state')).toBeVisible();
    expect(within(marketRow).queryByTestId('tasks.row.owner')).toBeNull();
    expect(within(marketRow).getByTestId('tasks.row.activity').querySelector('time')).toHaveAttribute(
      'dateTime',
      at(3),
    );
    expect(within(marketRow).getByTestId('tasks.row.activity')).not.toHaveTextContent(/\d{2}:\d{2}:\d{2}/);
    fireEvent.click(market);
    expect(market).toHaveAttribute('aria-current', 'true');
    expect(previews[0]).not.toHaveAttribute('aria-current');
    const details = screen.getByTestId('tasks.preview');
    expect(within(details).getByTestId('tasks.preview.title')).toHaveTextContent('Market report');
    expect(within(details).getByText('Research', { exact: true })).toBeVisible();
    expect(within(details).getByTestId('tasks.row.owner')).toHaveTextContent('Ada');
    expect(within(details).getByTestId('tasks.preview.state')).toBeVisible();
    expect(within(details).getByTestId('tasks.preview.activity')).toBeVisible();
    expect(within(details).queryByTestId('tasks.row.wg')).toBeNull();
    expect(within(details).queryByTestId('tasks.row.state')).toBeNull();
    expect(within(details).queryByTestId('tasks.row.activity')).toBeNull();
    expect(within(details).getByTestId('tasks.preview.created')).toHaveAttribute(
      'dateTime',
      '2026-11-21T12:00:00.000Z',
    );
    expect(within(details).getByTestId('tasks.preview.open')).toHaveAttribute('href', `/o/${t.org}/t/r1?tab=details`);
    fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'REPORT' } });

    fireEvent.click(screen.getByTestId('tasks.view.board'));
    await waitFor(() => expect(router.state.location.search).toBe('?view=board'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(2));
    expect(screen.getByTestId('tasks.search')).toHaveValue('REPORT');
    expect(screen.queryByTestId('tasks.list')).toBeNull();
    expect(within(screen.getByTestId('tasks.board.stage.waiting')).getAllByTestId('tasks.board.card')).toHaveLength(1);
    expect(within(screen.getByTestId('tasks.board.stage.working')).getAllByTestId('tasks.board.card')).toHaveLength(1);
    const targets = t.client.calls.map((call) => call.target);
    for (const filter of ['overview=waiting', 'overview=working', 'overview=no_agent', 'state=closed'])
      expect(targets.some((target) => target.includes(filter))).toBe(true);
    const cardTitle = screen.getAllByTestId('tasks.board.card.title')[0]!;
    const card = cardTitle.closest<HTMLElement>('[data-testid="tasks.board.card"]')!;
    expect(within(card).getByTestId('tasks.row.wg')).toBeVisible();
    expect(within(card).getByTestId('tasks.row.owner')).toBeVisible();
    expect(within(card).getByTestId('tasks.row.activity')).toBeVisible();
    cardTitle.focus();
    fireEvent.click(cardTitle);
    const modal = screen.getByTestId('tasks.preview.modal');
    expect(modal).toHaveAttribute('role', 'dialog');
    expect(within(modal).getByTestId('tasks.preview.state')).toBeVisible();
    expect(within(modal).getByTestId('tasks.preview.created')).toBeVisible();
    expect(within(modal).queryByTestId('tasks.board.question')).toBeNull();
    expect(within(modal).queryByTestId('tasks.row.wg')).toBeNull();
    expect(within(modal).getByTestId('tasks.row.owner')).toBeVisible();
    expect(within(modal).getByTestId('tasks.preview.activity')).toBeVisible();
    expect(within(modal).queryByTestId('tasks.row.activity')).toBeNull();
    fireEvent.keyDown(modal, { key: 'Escape' });
    expect(screen.queryByTestId('tasks.preview.modal')).toBeNull();
    expect(cardTitle).toHaveFocus();

    fireEvent.click(screen.getByTestId('tasks.view.list'));
    await waitFor(() => expect(router.state.location.search).toBe(''));
    fireEvent.click(screen.getByTestId('tasks.view.board'));
    await waitFor(() => expect(router.state.location.search).toBe('?view=board'));
    await act(async () => router.navigate(-1));
    await waitFor(() => expect(router.state.location.search).toBe(''));
    expect(screen.getByTestId('tasks.list')).toBeInTheDocument();
    expect(screen.getByTestId('tasks.search')).toHaveValue('REPORT');
  });

  it('updates the phone presentation at runtime and uses the accessible modal on a tablet', async () => {
    const original = window.matchMedia;
    type MutableMedia = EventTarget & { matches: boolean; media: string };
    const makeMedia = (media: string, matches: boolean): MutableMedia => {
      const target = new EventTarget() as MutableMedia;
      target.matches = matches;
      target.media = media;
      return Object.assign(target, {
        onchange: null,
        addListener: (listener: EventListener) => target.addEventListener('change', listener),
        removeListener: (listener: EventListener) => target.removeEventListener('change', listener),
      });
    };
    // The list sheet and the phone board share `(max-width: 860px)`, so one query drives both.
    const narrow = makeMedia('(max-width: 860px)', true);
    window.matchMedia = vi.fn((query: string) => {
      const media = query === narrow.media ? narrow : makeMedia(query, false);
      return media as unknown as MediaQueryList;
    });
    try {
      const { t } = await world();
      mount(t);
      await waitFor(() => expect(titles()).toHaveLength(3));
      const title = screen.getAllByTestId('tasks.row.preview')[0]!;
      title.focus();
      fireEvent.click(title);
      expect(title).toHaveAttribute('aria-haspopup', 'dialog');
      expect(title).not.toHaveAttribute('aria-current');
      const modal = screen.getByTestId('tasks.preview.modal');
      expect(within(modal).getByTestId('tasks.preview.created')).toBeVisible();
      expect(within(modal).getByRole('heading', { level: 2 })).toHaveTextContent('Weekly report');
      expect(within(modal).getByTestId('tasks.preview.close')).toHaveAccessibleName('Close preview');
      fireEvent.click(within(modal).getByTestId('tasks.preview.close'));
      expect(screen.queryByTestId('tasks.preview.modal')).toBeNull();
      expect(title).toHaveFocus();
      fireEvent.click(title);
      fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'market' } });
      await waitFor(() => expect(screen.queryByTestId('tasks.preview.modal')).toBeNull());
      expect(document.activeElement).toBe(document.body);
      fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: '' } });
      await waitFor(() => expect(titles()).toHaveLength(3));
      expect(screen.queryByTestId('tasks.preview.modal')).toBeNull();
      fireEvent.click(screen.getAllByTestId('tasks.row.preview')[0]!);
      expect(screen.getByTestId('tasks.preview.modal')).toBeInTheDocument();

      act(() => {
        narrow.matches = false;
        narrow.dispatchEvent(new Event('change'));
      });
      expect(screen.queryByTestId('tasks.preview.modal')).toBeNull();
      act(() => {
        narrow.matches = true;
        narrow.dispatchEvent(new Event('change'));
      });
      expect(screen.queryByTestId('tasks.preview.modal')).toBeNull();
      act(() => {
        narrow.matches = false;
        narrow.dispatchEvent(new Event('change'));
      });
      fireEvent.click(screen.getByTestId('tasks.view.board'));
      await screen.findByTestId('tasks.board');
      expect(screen.queryByTestId('tasks.board.stage-select')).toBeNull();
      expect(screen.queryByTestId('tasks.filter')).toBeNull();
      act(() => {
        narrow.matches = true;
        narrow.dispatchEvent(new Event('change'));
      });
      expect(screen.getByText('Column')).toBeInTheDocument();
      expect(screen.getByTestId('tasks.board.stage-select')).toHaveValue('waiting');
      fireEvent.change(screen.getByTestId('tasks.board.stage-select'), { target: { value: 'closed' } });
      expect(screen.getByTestId('tasks.board.stage.closed')).toHaveTextContent('No tasks in this column.');
      expect(screen.getByTestId('tasks.board.stage-select')).toHaveValue('closed');
      fireEvent.click(screen.getByText('More filters and counts'));
      fireEvent.change(screen.getByTestId('tasks.filter.state'), { target: { value: 'working' } });
      await waitFor(() =>
        expect(within(screen.getByTestId('tasks.board.stage-select')).getAllByRole('option')).toHaveLength(4),
      );
      await waitFor(() => expect(screen.getByTestId('tasks.board.stage-select')).toHaveValue('working'));
      expect(screen.getByTestId('tasks.board.stage.working')).toBeVisible();
      fireEvent.change(screen.getByTestId('tasks.board.stage-select'), { target: { value: 'working' } });
      fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'weekly' } });
      await waitFor(() => expect(screen.getByTestId('tasks.board.stage-select')).toHaveValue('working'));
      fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'nothing' } });
      await waitFor(() => expect(screen.getByTestId('tasks.board.stage-select')).toHaveValue('working'));
      expect(screen.getByTestId('tasks.board.stage.working')).toHaveTextContent('No tasks in this column.');
    } finally {
      if (original === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
      else window.matchMedia = original;
    }
  });

  it('waits for every authoritative first page before choosing the first populated phone board stage', async () => {
    const original = window.matchMedia;
    window.matchMedia = vi.fn(
      (query: string) =>
        ({
          matches: query === '(max-width: 860px)',
          media: query,
          onchange: null,
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          addListener: vi.fn(),
          removeListener: vi.fn(),
          dispatchEvent: vi.fn(),
        }) as unknown as MediaQueryList,
    );
    try {
      const t = await taskWorld();
      let answerWaiting: (value: unknown) => void = () => undefined;
      let answerWorking: (value: unknown) => void = () => undefined;
      const waiting = new Promise((resolve) => (answerWaiting = resolve));
      const working = new Promise((resolve) => (answerWorking = resolve));
      t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
        const params = new URL(target, 'https://hub.example').searchParams;
        const stage = params.get('state') === 'closed' ? 'closed' : params.get('overview');
        if (stage === 'waiting') return waiting;
        if (stage === 'working') return working;
        if (stage === 'no_agent' || stage === 'closed') return { tasks: [], next_before: null };
        throw new Error(`unexpected board request: ${target}`);
      });
      for (const scope of [t.org, t.wg])
        t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));

      mount(t, 'en', '?view=board');
      expect(await screen.findByTestId('tasks.board.stage-select')).toHaveValue('waiting');
      await act(async () => answerWorking({ tasks: [taskRow(t, { task_id: 'working-first' })], next_before: null }));
      await waitFor(() =>
        expect(
          within(screen.getByTestId('tasks.board.stage-select')).getByRole('option', { name: 'Running (1)' }),
        ).toBeInTheDocument(),
      );
      expect(screen.getByTestId('tasks.board.stage-select')).toHaveValue('waiting');

      await act(async () => answerWaiting({ tasks: [taskRow(t, { task_id: 'waiting-later' })], next_before: null }));
      await waitFor(() => expect(screen.getByTestId('tasks.board.stage-select')).toHaveValue('waiting'));
      expect(within(screen.getByTestId('tasks.board.stage.waiting')).getByTestId('tasks.board.card')).toHaveAttribute(
        'data-task',
        'waiting-later',
      );
    } finally {
      if (original === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
      else window.matchMedia = original;
    }
  });

  it('defaults the phone board column to the first stage that has tasks', async () => {
    const original = window.matchMedia;
    window.matchMedia = vi.fn(
      (query: string) =>
        ({
          matches: query === '(max-width: 860px)',
          media: query,
          onchange: null,
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          addListener: vi.fn(),
          removeListener: vi.fn(),
          dispatchEvent: vi.fn(),
        }) as unknown as MediaQueryList,
    );
    try {
      const t = await taskWorld();
      t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
        const params = new URL(target, 'https://hub.example').searchParams;
        const stage = params.get('state') === 'closed' ? 'closed' : params.get('overview');
        if (stage === 'working')
          return { tasks: [taskRow(t, { task_id: 'only-working', state: 'working' })], next_before: null };
        if (stage === 'waiting' || stage === 'no_agent' || stage === 'closed') return { tasks: [], next_before: null };
        throw new Error(`unexpected board request: ${target}`);
      });
      for (const scope of [t.org, t.wg])
        t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
      mount(t, 'en', '?view=board');
      await waitFor(() => expect(screen.getByTestId('tasks.board.stage-select')).toHaveValue('working'));
      expect(screen.getByTestId('tasks.board.stage.working')).toBeVisible();
      expect(screen.queryByTestId('tasks.board.stage.waiting')).toBeNull();
    } finally {
      if (original === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
      else window.matchMedia = original;
    }
  });

  it('filters by workgroup, owner, title and state, and clears the filters', async () => {
    const { t, research } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'REPORT' } });
    expect(titles()).toEqual(['Weekly report', 'Market report']);
    fireEvent.click(screen.getByTestId('tasks.filter.mine'));
    expect(titles()).toEqual(['Weekly report']);
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: research } });
    expect(screen.getByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.');
    expect(screen.getByTestId('tasks.list.frame').contains(screen.getByTestId('tasks.empty'))).toBe(true);
    expect(document.querySelector('.dw-task-list-layout')).toHaveClass('is-empty');
    expect(document.querySelector('aside.dw-task-preview')).toBeNull();
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue('');
    expect(screen.getByTestId('tasks.search')).toHaveValue('');
    expect(screen.getByTestId('tasks.filter.mine')).not.toBeChecked();
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: research } });
    await waitFor(() => expect(titles()).toEqual(['Market report']));
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: '' } });
    fireEvent.click(screen.getByText('More filters and counts'));
    fireEvent.change(screen.getByTestId('tasks.filter.state'), { target: { value: 'working' } });
    await waitFor(() =>
      expect(t.client.calls.some((call) => call.target.includes(`${t.wg}/tasks?state=working`))).toBe(true),
    );
  });

  it('orders the further filters and shows clear only while a filter or a non-default sort is set', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    const controlIds = () =>
      [...screen.getByTestId('tasks.more.grid').querySelectorAll('select, input')].map((node) =>
        node.getAttribute('data-testid'),
      );
    expect(controlIds()).toEqual([
      'tasks.filter.state',
      'tasks.filter.situation',
      'tasks.order',
      'tickets.filter.overview',
      'tickets.filter.status',
      'tickets.filter.urgency',
      'tickets.filter.assignee',
      'tickets.filter.topic',
      'tickets.filter.github-org',
      'tickets.filter.github-repo',
    ]);
    expect(screen.queryByTestId('tasks.filter.org')).toBeNull();
    expect(
      screen.getByTestId('tasks.filter.state').parentElement!.querySelector('[aria-hidden="true"]'),
    ).toHaveTextContent('Status');
    expect(
      screen.getByTestId('tasks.filter.situation').parentElement!.querySelector('[aria-hidden="true"]'),
    ).toHaveTextContent('Status');
    expect(screen.getByLabelText('Agent status')).toBe(screen.getByTestId('tasks.filter.state'));
    expect(screen.getByLabelText('Situation status')).toBe(screen.getByTestId('tasks.filter.situation'));
    expect(screen.getByLabelText('Status')).toBe(screen.getByTestId('tasks.filter'));
    fireEvent.click(screen.getByTestId('dashboard.count.status.todo'));
    expect(screen.getByTestId('dashboard.count.status.todo')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('todo');
    fireEvent.click(screen.getByTestId('dashboard.count.status.todo'));
    expect(screen.getByTestId('dashboard.count.status.todo')).toHaveAttribute('aria-pressed', 'false');
    fireEvent.change(screen.getByTestId('tasks.order'), { target: { value: 'created' } });
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    expect(screen.getByTestId('tasks.order')).toHaveValue('activity');
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
  });

  it('counts the agent-state selection in the active further-filter total', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    const more = screen.getByTestId('tasks.filters.more');
    expect(more).toHaveTextContent(/^More filters and counts/);
    fireEvent.click(within(more).getByText('More filters and counts'));
    fireEvent.change(screen.getByTestId('tasks.filter.state'), { target: { value: 'working' } });
    expect(more).toHaveTextContent('More filters and counts (1 active)');
    fireEvent.change(screen.getByTestId('tasks.filter.state'), { target: { value: '' } });
    expect(more).not.toHaveTextContent('(1 active)');
  });

  const stageOptionText = () =>
    within(screen.getByTestId('tasks.filter'))
      .getAllByRole('option')
      .map((node) => node.textContent);

  const listCalls = (t: TaskWorld) =>
    t.client.calls.filter((call) => call.target.includes('/workgroups/') && call.target.includes('/tasks'));

  const countsBody = {
    total: 9,
    by_status: { todo: 1, inProgress: 2, completed: 6 },
    by_urgency: { low: 0, normal: 9, high: 0, urgent: 0 },
    by_situation: {
      answer: 2,
      person: 0,
      merge: 0,
      decision: 1,
      stuck: 0,
      paused: 0,
      result: 1,
      todo: 1,
      working: 3,
    },
  };

  it('narrows the list by exact situation and makes no request when it cannot meet the other filters', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.getByLabelText('Search titles')).toBe(screen.getByTestId('tasks.search'));
    expect(screen.getByPlaceholderText('Words from the title')).toBe(screen.getByTestId('tasks.search'));
    expect(screen.getByLabelText('Status')).toBe(screen.getByTestId('tasks.filter'));
    expect(stageOptionText()).toEqual([
      'All tasks',
      'Waiting for an answer',
      'With a person',
      'Waiting for the merge',
      'Needs a decision',
      'Running',
      'Stuck',
      'Paused',
      'Result ready',
      'No agent started',
      'Closed',
    ]);
    expect([...screen.getByTestId('tasks.filter').querySelectorAll('optgroup')].map((group) => group.label)).toEqual([
      'Needs a decision',
      'Running',
      'No agent',
      'Closed',
    ]);

    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: 'answer' } });
    await waitFor(() => expect(titles()).toEqual(['Market report', 'Invoice check']));
    expect(t.client.calls.some((call) => call.target.includes('situation=answer'))).toBe(true);
    fireEvent.click(screen.getByTestId('tasks.view.board'));
    expect(screen.queryByTestId('tasks.filter')).toBeNull();
    fireEvent.click(screen.getByTestId('tasks.view.list'));
    expect(screen.getByTestId('tasks.filter')).toHaveValue('');

    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: 'working' } });
    await waitFor(() => expect(titles()).toEqual(['Weekly report']));
    expect(t.client.calls.some((call) => call.target.includes('situation=working'))).toBe(true);

    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: 'stuck' } });
    await waitFor(() => expect(screen.getByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.'));
    expect(t.client.calls.some((call) => call.target.includes('situation=stuck'))).toBe(true);

    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: 'closed' } });
    await waitFor(() =>
      expect(t.client.calls.some((call) => call.target.includes(`${t.wg}/tasks?state=closed`))).toBe(true),
    );
    expect(screen.getByTestId('tasks.empty')).toBeInTheDocument();

    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: '' } });
    await waitFor(() => expect(titles()).toHaveLength(3));

    fireEvent.click(screen.getByText('More filters and counts'));
    fireEvent.change(screen.getByTestId('tasks.filter.state'), { target: { value: 'closed' } });
    await waitFor(() => expect(screen.getByTestId('tasks.empty')).toBeInTheDocument());
    const before = listCalls(t).length;
    const waitingBefore = t.client.calls.filter((call) => call.target.includes('situation=answer')).length;
    fireEvent.change(screen.getByTestId('tasks.filter'), { target: { value: 'answer' } });
    await waitFor(() => expect(screen.getByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.'));
    expect(titles()).toEqual([]);
    expect(listCalls(t)).toHaveLength(before);
    expect(t.client.calls.filter((call) => call.target.includes('situation=answer'))).toHaveLength(waitingBefore);
  });

  it('shows stage counts only after the counters load, and drops them when a later load fails', async () => {
    const { t, research } = await world();
    let fail = false;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return countsBody;
    });
    mount(t);
    await waitFor(() =>
      expect(stageOptionText()).toEqual([
        'All tasks (9)',
        'Waiting for an answer (2)',
        'With a person (0)',
        'Waiting for the merge (0)',
        'Needs a decision (1)',
        'Running (3)',
        'Stuck (0)',
        'Paused (0)',
        'Result ready (1)',
        'No agent started (1)',
        'Closed',
      ]),
    );

    fail = true;
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: research } });
    await waitFor(() =>
      expect(stageOptionText()).toEqual([
        'All tasks',
        'Waiting for an answer',
        'With a person',
        'Waiting for the merge',
        'Needs a decision',
        'Running',
        'Stuck',
        'Paused',
        'Result ready',
        'No agent started',
        'Closed',
      ]),
    );
  });

  it('shows the stage words without numbers while the counters are still loading', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => new Promise(() => undefined));
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(stageOptionText()).toEqual([
      'All tasks',
      'Waiting for an answer',
      'With a person',
      'Waiting for the merge',
      'Needs a decision',
      'Running',
      'Stuck',
      'Paused',
      'Result ready',
      'No agent started',
      'Closed',
    ]);
  });

  it('uses the German stage words on the filter, the columns and the phone select', async () => {
    const original = window.matchMedia;
    try {
      const { t } = await world();
      mount(t, 'de');
      await waitFor(() => expect(titles()).toHaveLength(3));
      expect(screen.getByLabelText('Titel durchsuchen')).toBe(screen.getByTestId('tasks.search'));
      expect(screen.getByPlaceholderText('Wörter aus dem Titel')).toBe(screen.getByTestId('tasks.search'));
      expect(stageOptionText()).toEqual([
        'Alle Tasks',
        'Wartet auf Antwort',
        'Bei einer Person',
        'Wartet auf Merge',
        'Braucht eine Entscheidung',
        'Läuft',
        'Steckt fest',
        'Pausiert',
        'Ergebnis liegt vor',
        'Kein Agent gestartet',
        'Geschlossen',
      ]);
      expect(within(screen.getByTestId('tasks.filter.wg')).getAllByRole('option')[0]).toHaveTextContent(
        'Alle Workgroups',
      );
      expect(screen.getByLabelText('Status des Agenten')).toBe(screen.getByTestId('tasks.filter.state'));
      expect(screen.getByLabelText('Status der Lage')).toBe(screen.getByTestId('tasks.filter.situation'));
      expect(
        screen.getByTestId('tasks.filter.state').parentElement!.querySelector('[aria-hidden="true"]'),
      ).toHaveTextContent('Status');
      expect(
        screen.getByTestId('tasks.filter.situation').parentElement!.querySelector('[aria-hidden="true"]'),
      ).toHaveTextContent('Status');
      fireEvent.click(screen.getByTestId('tasks.view.board'));
      await screen.findByTestId('tasks.board');
      expect(screen.queryByTestId('tasks.filter')).toBeNull();
      expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
      expect(screen.getAllByRole('heading', { level: 2 }).map((node) => node.textContent)).toEqual([
        'Braucht eine Entscheidung',
        'Läuft',
        'Kein Agent',
        'Geschlossen',
      ]);
      expect(screen.getAllByText('Keine Tasks in dieser Spalte.')).toHaveLength(2);

      window.matchMedia = vi.fn(
        (query: string) =>
          ({
            matches: query === '(max-width: 860px)',
            media: query,
            onchange: null,
            addEventListener: vi.fn(),
            removeEventListener: vi.fn(),
            addListener: vi.fn(),
            removeListener: vi.fn(),
            dispatchEvent: vi.fn(),
          }) as unknown as MediaQueryList,
      );
      cleanup();
      mount(t, 'de', '?view=board');
      expect(await screen.findByText('Spalte')).toBeInTheDocument();
      await waitFor(() =>
        expect(
          within(screen.getByTestId('tasks.board.stage-select'))
            .getAllByRole('option')
            .map((node) => node.textContent),
        ).toEqual(['Braucht eine Entscheidung (2)', 'Läuft (1)', 'Kein Agent (0)', 'Geschlossen (0)']),
      );
    } finally {
      if (original === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
      else window.matchMedia = original;
    }
  });

  it('reloads server-filtered membership when live task frames change assignee and topic independently', async () => {
    const t = await taskWorld({ member: true });
    const task = 'live-filter-membership';
    const wantedTopic = await idOf('wanted-topic');
    const otherTopic = await idOf('other-topic');
    putEvents(t.store, t.org, [
      event(t, t.org, 1, { kind: 'member.profile', ref: t.me.id, author: t.me.id }, { display_name: 'Bob' }),
      event(t, t.org, 2, { kind: 'member.profile', ref: t.ada.id, author: t.ada.id }, { display_name: 'Ada' }),
      event(t, t.org, 3, { kind: 'topic.profile', ref: wantedTopic, author: t.ada.id }, { name: 'Wanted' }),
      event(t, t.org, 4, { kind: 'topic.profile', ref: otherTopic, author: t.ada.id }, { name: 'Other' }),
    ]);
    putEvents(t.store, t.wg, [
      event(t, t.wg, 1, { kind: 'task.meta', task, author: t.ada.id }, { title: 'Live filter task' }),
    ]);
    let authoritative = taskRow(t, {
      task_id: task,
      state: 'working',
      assignee_id: t.ada.id,
      topic_id: otherTopic,
      state_at: at(1),
      last_activity_at: at(1),
    }) as TaskRow;
    const route = `GET /v1/workgroups/${t.wg}/tasks`;
    t.client.on(route, (_body, target) => {
      const params = new URL(target, 'https://hub.example').searchParams;
      const stage = params.get('state') === 'closed' ? 'closed' : params.get('overview');
      if (stage === 'waiting' || stage === 'no_agent' || stage === 'closed') return { tasks: [], next_before: null };
      if (stage !== 'working') throw new Error(`unexpected board request: ${target}`);
      const assignee = params.get('assignee');
      const topic = params.get('topic');
      const matchesAssignee = assignee === null || authoritative.assignee_id === assignee;
      const matchesTopic = topic === null || authoritative.topic_id === topic;
      return { tasks: matchesAssignee && matchesTopic ? [authoritative] : [], next_before: null };
    });
    for (const scope of [t.org, t.wg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));

    const filteredWorkingCalls = (assignee: string | null, topic: string | null) =>
      t.client.of(route).filter((call) => {
        const params = new URL(call.target, 'https://hub.example').searchParams;
        return (
          params.get('overview') === 'working' && params.get('assignee') === assignee && params.get('topic') === topic
        );
      }).length;
    const cards = () =>
      within(screen.getByTestId('tasks.board.stage.working'))
        .queryAllByTestId('tasks.board.card')
        .filter((card) => card.getAttribute('data-task') === task);

    mount(t, 'en', '?view=board');
    await waitFor(() => expect(cards()).toHaveLength(1));
    fireEvent.change(screen.getByTestId('tickets.filter.assignee'), { target: { value: t.me.id } });
    await waitFor(() => expect(cards()).toHaveLength(0));
    const assigneeReloads = filteredWorkingCalls(t.me.id, null);
    expect(assigneeReloads).toBeGreaterThan(0);

    authoritative = taskRow(t, {
      task_id: task,
      state: 'working',
      assignee_id: t.me.id,
      topic_id: otherTopic,
      state_at: at(2),
      last_activity_at: at(2),
    }) as TaskRow;
    act(() => applyFrame(t.store, 'task', authoritative, 0));
    await waitFor(() => expect(filteredWorkingCalls(t.me.id, null)).toBe(assigneeReloads + 1));
    await waitFor(() => expect(cards()).toHaveLength(1));

    fireEvent.change(screen.getByTestId('tickets.filter.assignee'), { target: { value: '' } });
    fireEvent.change(screen.getByTestId('tickets.filter.topic'), { target: { value: wantedTopic } });
    await waitFor(() => expect(cards()).toHaveLength(0));
    const topicReloads = filteredWorkingCalls(null, wantedTopic);
    expect(topicReloads).toBeGreaterThan(0);

    authoritative = taskRow(t, {
      task_id: task,
      state: 'working',
      assignee_id: t.me.id,
      topic_id: wantedTopic,
      state_at: at(3),
      last_activity_at: at(3),
    }) as TaskRow;
    act(() => applyFrame(t.store, 'task', authoritative, 0));
    await waitFor(() => expect(filteredWorkingCalls(null, wantedTopic)).toBe(topicReloads + 1));
    await waitFor(() => expect(cards()).toHaveLength(1));
  });

  it('falls back to all workgroups when the chosen one is no longer readable', async () => {
    const { t, research, before } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: research } });
    await waitFor(() => expect(titles()).toEqual(['Market report']));
    act(() => setLog(t.store, t.org, before));
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Invoice check']));
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue('');
  });

  it('explains how to create a task when there is none, in German too', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
    const router = mount(t, 'de');
    const empty = await screen.findByTestId('tasks.empty');
    expect(empty).toHaveTextContent('Es gibt noch keine Tasks.');
    expect(empty).toHaveTextContent('Öffne „Start“');
    expect(screen.getAllByTestId('tasks.filter.wg')[0]!.querySelectorAll('option')[1]).toHaveTextContent(
      'Arbeitsgruppe',
    );
    fireEvent.click(screen.getByTestId('tasks.overview.create'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}`));
  });

  it('waits for the verified log and the user, reports a failed list with a retry and loads more', async () => {
    const t = await taskWorld();
    const log = t.world.log!;
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      if (fail) throw new HubError('unavailable', 503);
      const params = new URL(target, 'https://hub.example').searchParams;
      if ((params.has('overview') && params.get('overview') !== 'working') || params.get('state') === 'closed')
        return { tasks: [], next_before: null };
      return target.includes('before=')
        ? { tasks: [taskRow(t, { task_id: 'old', last_activity_at: at(0) })], next_before: null }
        : { tasks: [taskRow(t, { task_id: 'new', last_activity_at: at(9) })], next_before: 'next' };
    });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t);
    expect(screen.getByTestId('tasks.loading')).toBeInTheDocument();
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    act(() => setLog(t.store, t.org, log));
    expect(screen.getByTestId('tasks.loading')).toBeInTheDocument();
    act(() => t.store.update('me', (me) => ({ ...me, userId: t.me.id })));
    expect(await screen.findByTestId('tasks.error')).toHaveTextContent(createI18n('en').error('unavailable').title);
    expect(screen.queryByTestId('tasks.empty')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByText('Try again'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(1));
    expect(screen.getByTestId('tasks.row.wg')).toHaveTextContent('Workgroup');
    fireEvent.click(screen.getByTestId('tasks.view.board'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('tasks.board.working.load-more'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.board.card')).toHaveLength(2));
    expect(screen.queryByTestId('tasks.board.working.load-more')).toBeNull();
  });

  it('loads older pages on its own (bounded) while the title search or "only mine" finds too few rows', async () => {
    const t = await taskWorld();
    const pages: string[] = [];
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      pages.push(target);
      return target.includes('before=')
        ? { tasks: [taskRow(t, { task_id: 'old', last_activity_at: at(0) })], next_before: null }
        : { tasks: [taskRow(t, { task_id: 'new', last_activity_at: at(9) })], next_before: 'next' };
    });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    putEvents(t.store, t.wg, [
      event(t, t.wg, 1, { kind: 'task.meta', task: 'new', author: t.me.id }, { title: 'Weekly report' }),
      event(t, t.wg, 2, { kind: 'task.meta', task: 'old', author: t.me.id }, { title: 'Hidden invoice' }),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toEqual(['Weekly report']));
    expect(pages).toHaveLength(1);
    fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'invoice' } });
    // no "Load more" click: the match on the next page appears, and the end of the lists ends the loading
    await waitFor(() => expect(titles()).toEqual(['Hidden invoice']));
    expect(pages).toHaveLength(2);
    expect(screen.queryByTestId('tasks.more')).toBeNull();
    fireEvent.change(screen.getByTestId('tasks.search'), { target: { value: 'nothing' } });
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.');
    expect(screen.queryByTestId('tasks.list-loading')).toBeNull();
  });

  it('shows the tasks of a counter of the situation view, chosen by the address or the filter', async () => {
    const { t } = await world();
    const asked: URLSearchParams[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/attention`, (_body, target) => {
      const params = new URLSearchParams(target.split('?')[1]);
      asked.push(params);
      return params.get('category') === 'needs_decision'
        ? { items: [{ task: taskRow(t, { task_id: 'd1' }), attention: attention('d1') }], next_before: null }
        : { items: [], next_before: null };
    });
    const router = mount(t, 'en', '?situation=mine');
    await waitFor(() => expect(screen.getAllByTestId('attention.item')).toHaveLength(1));
    expect(screen.getByTestId('attention.group.needs_decision')).toHaveTextContent('Waiting for me');
    expect(within(screen.getByTestId('attention.item')).getByTestId('tasks.row.title')).toHaveTextContent(
      'Weekly report',
    );
    // "Waiting for me" asks for the decisions of the user's own tasks; the other filters give way to the situation
    expect(asked[0]!.get('mine')).toBe('1');
    expect(asked[0]!.get('since')).toBeNull();
    expect(screen.getByTestId('tasks.filter.situation')).toHaveValue('mine');
    expect(screen.queryByTestId('tasks.search')).toBeNull();
    expect(screen.queryByTestId('tasks.table')).toBeNull();
    // "Finished today": the tasks closed since local midnight (HOT-53), with its own empty text
    fireEvent.change(screen.getByTestId('tasks.filter.situation'), { target: { value: 'done' } });
    expect(await screen.findByTestId('attention.empty')).toHaveTextContent('Nothing finished today.');
    expect(router.state.location.search).toBe('?situation=done');
    const done = asked.at(-1)!;
    expect([done.get('situation'), done.get('mine')]).toEqual(['closed', null]);
    expect(new Date(done.get('since')!).getHours()).toBe(0);
    fireEvent.change(screen.getByTestId('tasks.filter.situation'), { target: { value: 'blocked' } });
    expect(await screen.findByTestId('attention.group.blocked')).toHaveTextContent('Stuck');
    expect(asked.at(-1)!.get('category')).toBe('blocked');
    // "All tasks" returns to the full list
    fireEvent.change(screen.getByTestId('tasks.filter.situation'), { target: { value: '' } });
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(router.state.location.search).toBe('');
    fireEvent.change(screen.getByTestId('tasks.filter.situation'), { target: { value: 'working' } });
    expect(await screen.findByTestId('attention.group.working')).toHaveTextContent('Running');
    expect(router.state.location.search).toBe('?situation=working');
  });

  it('ignores an unknown situation in the address, in German too', async () => {
    const { t } = await world();
    mount(t, 'de', '?situation=later');
    await waitFor(() => expect(titles()).toHaveLength(3));
    const select = screen.getByTestId('tasks.filter.situation');
    expect(select).toHaveValue('');
    expect(
      within(select)
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['Alle Tasks', 'Wartet auf mich', 'Steckt fest', 'Läuft', 'Heute fertig']);
    expect(t.client.calls.some((call) => call.target.includes('/attention'))).toBe(false);
  });

  it('shows "Loading…" until every first page answered', async () => {
    const t = await taskWorld();
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => new Promise((resolve) => (answer = resolve)));
    mount(t);
    expect(await screen.findByTestId('tasks.list-loading')).toBeInTheDocument();
    expect(screen.getByTestId('tasks.table')).toHaveAttribute('aria-busy', 'true');
    await act(async () => answer({ tasks: [], next_before: null }));
    await waitFor(() => expect(screen.queryByTestId('tasks.list-loading')).toBeNull());
  });
});

describe('board question adornment', () => {
  const device = '0190f000-0000-7000-8000-0000000000d1';
  const session = (task: string) => `session-${task}`;
  const row = (t: TaskWorld, task: string, state = 'working') =>
    taskRow(t, { task_id: task, state, main_session_id: session(task) });
  const operation = (t: TaskWorld, task: string, operationId: string) => ({
    operation_id: operationId,
    org_id: t.org,
    wg_id: t.wg,
    task_id: task,
    session_id: session(task),
    device_id: device,
    actor_id: device,
    type: 'human.question',
    state: 'succeeded',
    error_code: null,
    retryable: false,
    duplicate_of: null,
    attempt: 1,
    params_event_id: null,
    result_event_id: null,
    created_at: at(0),
    decided_at: null,
    started_at: null,
    finished_at: null,
  });
  const questionEvent = (t: TaskWorld, task: string, operationId: string, seq: number): EventEntry =>
    event(
      t,
      t.wg,
      seq,
      { kind: 'operation.params', task, ref: operationId, author: device },
      { operation_id: operationId, type: 'human.question', params: { question: `Question for ${task}?` } },
    );

  it('shows a cached waiting question only in the authoritative Waiting stage', async () => {
    const t = await taskWorld();
    const waitingTask = 'waiting-question';
    const waitingWithoutAttention = 'waiting-without-attention';
    const waitingWithWorkingAttention = 'waiting-with-working-attention';
    const workingTask = 'working-with-stale-question';
    const noAgentTask = 'no-agent-with-stale-question';
    const waitingOperation = '0190f000-0000-7000-8000-0000000000b1';
    const workingOperation = '0190f000-0000-7000-8000-0000000000b2';

    putEvents(t.store, t.wg, [
      questionEvent(t, waitingTask, waitingOperation, 1),
      questionEvent(t, workingTask, workingOperation, 2),
    ]);
    putOperations(t.store, [operation(t, waitingTask, waitingOperation), operation(t, workingTask, workingOperation)]);
    act(() => {
      setActiveOrg(t.store, t.org);
      queueAttention(t.store, attention(waitingTask, { ref_id: waitingOperation }));
      queueAttention(t.store, attention(waitingWithWorkingAttention, { category: 'working', reason: 'working' }));
      queueAttention(t.store, attention(workingTask, { ref_id: workingOperation }));
      queueAttention(t.store, attention(noAgentTask));
      flushAttention(t.store);
      putSession(
        t.store,
        sessionRow(t, { session_id: session(workingTask), task_id: workingTask, state: 'idle' }) as never,
        [],
        0,
      );
    });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      const params = new URL(target, 'https://hub.example').searchParams;
      const stage = params.get('state') === 'closed' ? 'closed' : params.get('overview');
      if (stage === 'waiting')
        return {
          tasks: [row(t, waitingTask), row(t, waitingWithoutAttention), row(t, waitingWithWorkingAttention)],
          next_before: null,
        };
      if (stage === 'working') return { tasks: [row(t, workingTask)], next_before: null };
      if (stage === 'no_agent') return { tasks: [row(t, noAgentTask, 'failed')], next_before: null };
      return { tasks: [], next_before: null };
    });

    mount(t, 'en', '?view=board');

    const waitingStage = await screen.findByTestId('tasks.board.stage.waiting');
    const workingStage = await screen.findByTestId('tasks.board.stage.working');
    const noAgentStage = await screen.findByTestId('tasks.board.stage.no-agent');
    await waitFor(() => expect(within(waitingStage).getAllByTestId('tasks.board.card')).toHaveLength(3));
    await waitFor(() => expect(within(workingStage).getAllByTestId('tasks.board.card')).toHaveLength(1));
    await waitFor(() => expect(within(noAgentStage).getAllByTestId('tasks.board.card')).toHaveLength(1));
    expect(screen.queryByTestId('tasks.filter')).toBeNull();
    expect(screen.getAllByRole('heading', { level: 2 }).map((node) => node.textContent)).toEqual([
      'Needs a decision',
      'Running',
      'No agent',
      'Closed',
    ]);
    expect(
      [...document.querySelector('.dw-task-board')!.children].every((node) => node.matches('.dw-board-stage')),
    ).toBe(true);
    expect(within(waitingStage).getByTestId('tasks.board.question')).toHaveTextContent(`Question for ${waitingTask}?`);
    expect(within(workingStage).queryByTestId('tasks.board.question')).toBeNull();

    const waitingCard = within(waitingStage)
      .getAllByTestId('tasks.board.card')
      .find((card) => card.getAttribute('data-task') === waitingTask)!;
    expect(within(waitingCard).queryByTestId('tasks.row.owner')).toBeNull();
    expect(within(waitingCard).getByTestId('tasks.row.activity').textContent ?? '').not.toMatch(/\d{2}:\d{2}[.,]\d{3}/);
    const workingCard = within(workingStage).getByTestId('tasks.board.card');
    expect(within(workingCard).getByTestId('tasks.row.owner')).toBeVisible();
    expect(within(workingCard).getByTestId('tasks.row.activity').textContent ?? '').not.toMatch(/\d{2}:\d{2}[.,]\d{3}/);
    fireEvent.click(within(waitingCard).getByTestId('tasks.board.card.title'));
    expect(within(screen.getByTestId('tasks.preview.modal')).getByTestId('tasks.preview.state')).toHaveTextContent(
      /^Waiting for an answer$/,
    );
    fireEvent.click(screen.getByTestId('tasks.preview.close'));

    fireEvent.click(within(workingStage).getByTestId('tasks.board.card.title'));
    expect(within(screen.getByTestId('tasks.preview.modal')).getByTestId('tasks.preview.state')).toHaveTextContent(
      /^Running$/,
    );
    fireEvent.click(screen.getByTestId('tasks.preview.close'));

    fireEvent.click(within(noAgentStage).getByTestId('tasks.board.card.title'));
    expect(within(screen.getByTestId('tasks.preview.modal')).getByTestId('tasks.preview.state')).toHaveTextContent(
      /^Stuck$/,
    );
    fireEvent.click(screen.getByTestId('tasks.preview.close'));

    const bare = within(waitingStage)
      .getAllByTestId('tasks.board.card')
      .find((card) => card.getAttribute('data-task') === waitingWithoutAttention)!;
    fireEvent.click(within(bare).getByTestId('tasks.board.card.title'));
    expect(within(screen.getByTestId('tasks.preview.modal')).getByRole('heading', { level: 2 })).toHaveTextContent(
      'Loading title …',
    );
    expect(within(screen.getByTestId('tasks.preview.modal')).getByTestId('tasks.preview.state')).toHaveTextContent(
      /^Needs a decision$/,
    );
    expect(within(screen.getByTestId('tasks.preview.modal')).getByTestId('tasks.preview.state')).not.toHaveAttribute(
      'data-situation',
    );
  });

  it('shows a cached waiting question with the answer situation filter', async () => {
    const t = await taskWorld();
    const task = 'answer-filtered-question';
    const operationId = '0190f000-0000-7000-8000-0000000000b3';
    putEvents(t.store, t.wg, [questionEvent(t, task, operationId, 1)]);
    putOperations(t.store, [operation(t, task, operationId)]);
    act(() => {
      setActiveOrg(t.store, t.org);
      queueAttention(t.store, attention(task, { ref_id: operationId }));
      flushAttention(t.store);
    });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      const params = new URL(target, 'https://hub.example').searchParams;
      return {
        tasks: params.get('situation') === 'answer' && params.get('overview') === 'waiting' ? [row(t, task)] : [],
        next_before: null,
      };
    });

    mount(t, 'en', '?view=board');
    fireEvent.change(screen.getByTestId('tickets.filter.overview'), { target: { value: 'answer' } });

    const waitingStage = await screen.findByTestId('tasks.board.stage.waiting');
    await waitFor(() => expect(within(waitingStage).getAllByTestId('tasks.board.card')).toHaveLength(1));
    expect(within(waitingStage).getByTestId('tasks.board.question')).toHaveTextContent(`Question for ${task}?`);
  });
});
