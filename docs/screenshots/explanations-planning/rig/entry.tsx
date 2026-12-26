// One scene per page of the area "planning": the client's own screen on the world of its UI test (README.md).
// @ts-nocheck
import '@web/index.css';
import { LOCALES, loadErrorTexts } from '@web/core/i18n';
import { preloadScreens } from '@web/ui/lazy/screen';

const q = new URLSearchParams(location.search);
if (q.get('theme') === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
await preloadScreens();
await Promise.all(LOCALES.map((locale) => loadErrorTexts(locale)));

const DE = 'de';
const FULL = { kinds: () => import('@web/core/work/names') };

const SCENES: Record<string, () => Promise<any>> = {
  // the topics
  async topics() {
    const { fx } = await import('@tests/ui/work/navigation.test');
    const { t } = await fx.world(true, 4);
    await fx.mount(t, `/o/${t.org}/topics`, DE);
    return t;
  },
  // the organization's settings
  async types() {
    const { fx } = await import('@tests/ui/work/config.test');
    const { TYPE_KIND } = await FULL.kinds();
    const t = await fx.world();
    t.client.on(`GET /v1/orgs/${t.org}/issue-types`, () => ({
      built_in: fx.BUILT_IN,
      types: [fx.ownType(fx.id(1)), fx.ownType(fx.id(2), { level: 'epic', icon: 'epic', color: 'green' })],
      icons: [],
      colors: [],
    }));
    fx.name(t, TYPE_KIND, [
      [fx.id(1), 'Wunsch'],
      [fx.id(2), 'Vorhaben'],
    ]);
    await fx.mount(t, `/o/${t.org}/settings/issue-types`, DE);
    return t;
  },
  async resolutions() {
    const { fx } = await import('@tests/ui/work/config.test');
    const { RESOLUTION_KIND } = await FULL.kinds();
    const t = await fx.world();
    t.client.on(`GET /v1/orgs/${t.org}/resolutions`, () => ({
      resolutions: [0, 1, 2].map((n) => fx.resolution(fx.id(n), n)),
    }));
    fx.name(t, RESOLUTION_KIND, [
      [fx.id(0), 'Behoben'],
      [fx.id(1), 'Doppelt'],
      [fx.id(2), 'Wird nicht gemacht'],
    ]);
    await fx.mount(t, `/o/${t.org}/settings/resolutions`, DE);
    return t;
  },
  automation: () => automation((fx, t) => fx.org(t)),
  'topic-automation': () => automation((fx, t) => `/o/${t.org}/topics/${fx.TOPIC}/automation`),
  rule: () => automation((fx, t) => fx.rulePage(t)),
  // a topic
  async 'topic-settings'() {
    const { fx } = await import('@tests/ui/work/topic-settings.test');
    const { TOPIC_KEY_KIND, WORKFLOW_KIND } = await FULL.kinds();
    const t = await fx.world();
    fx.hub(t, { workflow: fx.FLOW, keys: { started_by: fx.USER, started_at: fx.AT, adopted: 0 }, types: [] });
    fx.name(t, WORKFLOW_KIND, [[fx.FLOW, { name: 'Entwicklung', statuses: {}, transitions: {} }]]);
    fx.name(t, TOPIC_KEY_KIND, [[fx.TOPIC, { key: 'PAY', former_keys: [] }]], 200);
    const boards = await import('@tests/ui/work/topic-boards.test');
    boards.fx.boards(t, [boards.fx.computed()], 0);
    fx.mount(t, fx.settings(t), DE);
    return t;
  },
  'topic-boards': () => boards({}),
  'topic-scrum': () => boards({ mode: 'scrum' }),
  async backlog() {
    const { fx } = await import('@tests/ui/work/backlog.test');
    const w = await fx.backlogWorld();
    w.sprints = [{ id: fx.S2, number: 2, state: 'planned' }];
    w.parts[fx.S2] = { ids: [fx.A] };
    fx.mount(w.t, '/backlog', DE);
    return w.t;
  },
  async 'backlog-kanban'() {
    const { fx } = await import('@tests/ui/work/backlog.test');
    const w = await fx.backlogWorld();
    w.mode = 'kanban';
    fx.mount(w.t, '/backlog', DE);
    return w.t;
  },
  async timeline() {
    const kit = await import('@tests/ui/work/timeline-kit');
    const w = await kit.timelineWorld();
    w.pages[''] = [];
    kit.mountTimeline(w.t, kit.timelinePath(w.t), DE);
    return w.t;
  },
  // the tasks
  async tasks() {
    const { fx } = await import('@tests/ui/start-net-free-nav.test');
    const t = await fx.world(true);
    fx.mount(t, `/o/${t.org}/tasks/all`, DE);
    return t;
  },
  async 'tasks-people'() {
    const { fx } = await import('@tests/ui/tasks-by-person.test');
    const t = await fx.world();
    fx.mount(t, '?group=person');
    return t;
  },
  async capture() {
    const { fx } = await import('@tests/ui/work/header.test');
    const { t } = await fx.world();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${fx.TOPIC}/boards`, () => ({ boards: [], live: 0, archived: 0 }));
    fx.mount(t, `/o/${t.org}/topics/${fx.TOPIC}`);
    return t;
  },
  async fields() {
    const { fx } = await import('@tests/ui/ticketing-fields.test');
    const kit = await import('@tests/ui/ticketing-kit');
    const { FieldsDialog } = await import('@web/ui/screens/tasks/FieldsDialog');
    const { t } = await kit.ticketWorld();
    kit.defs(t, 20, kit.TOPIC, [fx.POINTS, fx.PRIO]);
    kit.mount(t, <FieldsDialog org={t.org} topic={kit.TOPIC} topicName="Billing" onClose={() => undefined} />, DE);
    return t;
  },
  // the parts of a task's page
  async 'task-start'() {
    const { fx } = await import('@tests/ui/tickets.test');
    const { taskRow } = await import('@tests/core/tasks/world');
    const { putTasks } = await import('@web/core/store/slices/tasks');
    const { putEvents } = await import('@web/core/store/slices/events');
    const { TaskFields } = await import('@web/ui/screens/task/TaskFields');
    const { EMPTY_DIRECTORY } = await directory();
    const { t } = await fx.world();
    const row = taskRow(t, { state: 'idle', main_session_id: null, status: 'todo' });
    putEvents(t.store, t.wg, [
      fx.event(t, t.wg, 2, { kind: 'task.meta', task: fx.TASK }, { title: 'Anmeldung reparieren', description: 'Der Knopf reagiert nicht.' }),
    ]);
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    t.client.on(`GET /v1/tasks/${fx.TASK}`, () => ({ task: row, sessions: [] }));
    putTasks(t.store, [row]);
    const Panel = () => <TaskFields row={t.store.getState().tasks.tasks[row.task_id]} writer directory={EMPTY_DIRECTORY} />;
    fx.mount(t, '/x', [{ path: '/x', element: <Panel /> }], DE);
    return t;
  },
  async 'task-automation'() {
    const { fx } = await import('@tests/ui/task-page/automation.test');
    const { t, row } = await fx.world();
    fx.hub(t, { offer: fx.offer(), runs: [fx.run(0), fx.run(1)] });
    fx.mount(t, row);
    return t;
  },
  async 'task-sprint'() {
    const { fx } = await import('@tests/ui/task-page/sprint.test');
    const { mountWork } = await import('@tests/ui/work/world');
    const { SprintSection } = await import('@web/ui/screens/task/work/SprintField');
    const { EMPTY_DIRECTORY } = await directory();
    const { t, row } = await fx.world('scrum', ['planned']);
    mountWork(t, <SprintSection row={row} writer directory={EMPTY_DIRECTORY} />, { locale: DE });
    return t;
  },
  async 'task-time'() {
    const { fx } = await import('@tests/ui/task-page/watchers-time-more.test');
    const { mountWork } = await import('@tests/ui/work/world');
    const { TASK } = await import('@tests/ui/task-page/kit');
    const { TimeSection } = await import('@web/ui/screens/task/work/TimeField');
    const { selectDirectory } = await directory();
    const { t, row } = await fx.world({ time: fx.time });
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [fx.log(t, 1)], next_before: null, time: fx.time }));
    mountWork(t, <TimeSection row={row} writer directory={selectDirectory(t.org)(t.store.getState())} />, { locale: DE });
    return t;
  },
  async 'task-children'() {
    const { fx } = await import('@tests/ui/task-page/children.test');
    const { mountWork } = await import('@tests/ui/work/world');
    const { TaskChildren } = await import('@web/ui/screens/task/work/TaskChildren');
    const { EMPTY_DIRECTORY } = await directory();
    const { t, row } = await fx.world(0);
    mountWork(t, <TaskChildren row={row} writer directory={EMPTY_DIRECTORY} />, { locale: DE });
    return t;
  },
  // the workgroups
  async workgroups() {
    const { fx } = await import('@tests/ui/workgroups.test');
    const org = await import('@tests/ui/org-world');
    const { w, one } = await fx.wgWorld();
    const since = '2026-12-25T10:00:00.000Z';
    const s1 = '01930000-0000-7000-8000-0000000000a1';
    const upgrade = { golden_version: 'g2', golden_built_at: since, state: 'waiting', holds: [], sessions: [s1], status: 'moves', without_state: [] };
    const vms = [{ vm_id: 'vm-bbbbbbbb', state: 'stopped', sessions: 0, upgrade }];
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({
      devices: [{ device_id: w.others.dev1.id, online: true, vms }],
      placement: null,
      vm_per_task: false,
    }));
    org.names(w, {}, { [w.world.defaultWg]: 'Default', [one]: 'Entwicklung' });
    org.mount(w, fx.at, `/o/${w.org}/workgroups`, {}, DE);
    return w;
  },
  // a workgroup whose VM two sessions hold that cannot be saved
  async 'workgroups-held'() {
    const { fx } = await import('@tests/ui/workgroups.test');
    const org = await import('@tests/ui/org-world');
    const { w, one } = await fx.wgWorld();
    const since = '2026-12-25T10:00:00.000Z';
    const hold = (session: string) => ({ reason: 'checkpoint_impossible', session_id: session, since });
    const [s1, s2] = ['01930000-0000-7000-8000-0000000000a1', '01930000-0000-7000-8000-0000000000b2'];
    const upgrade = {
      golden_version: 'g2', golden_built_at: since, state: 'waiting', status: 'held', sessions: [s1, s2],
      holds: [{ ...hold(s1), checkpoint_at: '2026-12-24T08:00:00.000Z' }, hold(s2)],
      without_state: [{ session_id: s1, checkpoint_at: '2026-12-24T08:00:00.000Z' }, { session_id: s2, checkpoint_at: null }],
    };
    const vms = [{ vm_id: 'vm-ffffffff', state: 'stopped', sessions: 0, upgrade }];
    w.client.on(`GET /v1/workgroups/${w.world.defaultWg}`, () => ({ devices: [], placement: null }));
    w.client.on(`GET /v1/workgroups/${one}`, () => ({ devices: [{ device_id: w.others.dev1.id, online: true, vms }], placement: null }));
    org.names(w, {}, { [w.world.defaultWg]: 'Default', [one]: 'Entwicklung' });
    org.mount(w, fx.at, `/o/${w.org}/workgroups`, {}, DE);
    return w;
  },
  // the members and the settings of the notifications
  async members() {
    const { fx } = await import('@tests/ui/names.test');
    const org = await import('@tests/ui/org-world');
    const w = await fx.namesWorld('ada');
    const { ada, bob, cy } = w.others;
    org.names(w, { [ada.id]: 'Ada', [bob.id]: 'Bob' });
    fx.given(w, [{ ref: cy.id, by: ada.id, name: 'Cyrus' }]);
    org.mount(w, fx.screens, `/o/${w.org}/members`, {}, DE);
    return w;
  },
  async notifications() {
    const { mountWork, workWorld } = await import('@tests/ui/work/world');
    const { setProfile } = await import('@web/core/store/slices/me');
    const { WorkNotificationsSection } = await import('@web/ui/settings/sections/work-notifications');
    const t = await workWorld();
    const kinds = { assigned: true, mentioned: true, status: true, changed: true, due: true, sprint: true };
    setProfile(t.store, { ...t.store.getState().me.profile, settings: { model_access: 'auto', model_id: null, locale: 'de', work_notifications: kinds } });
    mountWork(t, <WorkNotificationsSection />, { locale: DE });
    return t;
  },
  // the milestones
  async 'milestone-new'() {
    const kit = await import('@tests/ui/milestones-kit');
    const t = await kit.milestoneWorld();
    kit.open(t, `/o/${t.org}/milestones/new`, DE);
    return t;
  },
  async milestone() {
    const { fx } = await import('@tests/ui/milestone-detail.test');
    const kit = await import('@tests/ui/milestones-kit');
    const { M1, showAnswer } = await import('@tests/core/milestones/fixtures');
    const t = await kit.milestoneWorld();
    const answer = await showAnswer(t);
    t.client.on(`GET ${kit.onePath(t, M1)}`, () => answer);
    kit.open(t, `/o/${t.org}/milestones/${M1}`, DE);
    return t;
  },
};

/** The names of a workgroup's people, as the task page gives them to its parts. */
const directory = () => import('@web/core/tasks/directory');

async function automation(path: (fx: any, t: any) => string) {
  const { fx } = await import('@tests/ui/work/automation.test');
  const { RULE_KIND } = await import('@web/core/work/automation');
  const t = await fx.world();
  const one = fx.rule(t, fx.RULE);
  const second = fx.rule(t, fx.id(2), { state: 'disabled', topic_id: fx.TOPIC });
  fx.hub(t, { live: [one, second], one, runs: [0, 1, 2].map((n) => fx.run(n)), runsTotal: 3, figures: { enabled: 1, disabled: 1, archived: 0 }, full: false });
  fx.names(t, [
    [RULE_KIND, fx.RULE, { name: 'Eltern abschliessen', description: 'Sind alle Unteraufgaben fertig, ist es die Aufgabe auch.' }],
    [RULE_KIND, fx.id(2), { name: 'Agent anbieten' }],
    ['topic.profile', fx.TOPIC, { name: 'Payments' }],
  ]);
  fx.mount(t, path(fx, t), DE);
  return t;
}

async function boards(extra: Record<string, unknown>) {
  const { fx } = await import('@tests/ui/work/topic-boards.test');
  const { BOARD_KIND } = await FULL.kinds();
  const { putSealed, sealed } = await import('@tests/core/work/fixtures');
  const t = await fx.world();
  const state = fx.boards(t, [fx.board(extra)]);
  fx.puts(t, state, fx.BOARD);
  putSealed(t.store, t.org, [sealed(t.org, 100, BOARD_KIND, fx.BOARD, fx.PROFILE)]);
  fx.mount(t, DE);
  return t;
}

const world = await SCENES[q.get('scene') ?? 'topics']!();
document.querySelector('body > div')!.className = 'mx-auto max-w-screen-xl p-4 md:p-6';
(window as any).calls = world.client.calls;
(window as any).ready = true;
