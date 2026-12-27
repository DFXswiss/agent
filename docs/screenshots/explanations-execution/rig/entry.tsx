// The scenes of the pictures: each mounts screens of the client on the world of their UI tests (README.md).
import '@web/index.css';
import { act } from '@testing-library/react';
import { preloadScreens } from '@web/ui/lazy/screen';
import { LOCALES, loadErrorTexts } from '@web/core/i18n';
import { setConfig } from '@web/core/store/slices/config';
import { setProfile } from '@web/core/store/slices/me';
import { putEvents } from '@web/core/store/slices/events';
import { putOperations } from '@web/core/store/slices/operations';
import { putSession, putTasks } from '@web/core/store/slices/tasks';
import { Composer } from '@web/ui/composer/Composer';
import { HomeScreen } from '@web/ui/screens/home/HomeScreen';
import { OverviewScreen } from '@web/ui/screens/tasks/OverviewScreen';
import { SessionScreen } from '@web/ui/screens/session/SessionScreen';
import { TaskScreen } from '@web/ui/screens/task/TaskScreen';
import { TaskListScreen } from '@web/ui/screens/tasks/TaskListScreen';
import { TaskHandlingScreen } from '@web/ui/screens/task-handling/TaskHandlingScreen';
import { PullDeepLinkScreen } from '@web/ui/screens/github-pull/PullDeepLinkScreen';
import { routes as pullsRoutes } from '@web/ui/screens/pulls/routes';
import { routes as wgSettingsRoutes } from '@web/ui/screens/wg-settings/routes';
import { ModelSection } from '@web/ui/settings/sections/model';
import { OrgSwitcher } from '@web/ui/shell/header/org-switcher';
import { sessionRow, taskRow, taskWorld, type TaskWorld } from '@tests/core/tasks/world';
import { sealedRow } from '@tests/core/pulls/rows';
import { MODELS } from '@tests/core/tasks/models-fixtures';
import { servedHold } from '@tests/core/urgency/served';
import { mixedChecks, pointsWith, treeAnswer } from '@tests/core/merges/tree-answers';
import { company, COMPANY, own, OWN, sealed, world as identityWorld } from '@tests/core/github/identity-hub';
import { approvalAuthenticator } from '@tests/core/deploy/world';
import { keysAnswer } from '@tests/core/release/key-pages';
import { consumptionBody } from '@tests/core/consumption/world';
import * as rec from '@tests/core/records/fixtures';
import { MAIN, mount, TASK, verified } from '@tests/ui/chat-world';
import { mount as orgMount, names } from '@tests/ui/org-world';

const scene = new URLSearchParams(location.search).get('scene')!;
if (new URLSearchParams(location.search).get('theme') === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
const fx = async (load: () => Promise<any>) => (await load()).fixtures;
const on = (t: any, features: Record<string, boolean>) => setConfig(t.store, { features } as never);

/** Names of the organization, the workgroup and the person, and a task's title. */
function named(t: TaskWorld) {
  let seq = 9000;
  const put = (scope: string, header: object, body: object) =>
    putEvents(t.store, scope, [{ org: t.org, scopeId: scope, scopeSeq: seq++, receivedAt: null, event: {}, status: 'verified', code: null, header: { id: `n${seq}`, author: t.me.id, ts: '2026-11-21T12:00:00.000Z', ...header }, body } as never]);
  put(t.org, { kind: 'org.profile' }, { name: 'Beispiel AG' });
  put(t.org, { kind: 'wg.profile', wg: t.wg }, { name: 'Entwicklung' });
  put(t.org, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' });
  put(t.wg, { kind: 'task.meta', task: TASK }, { title: 'Preisliste prüfen' });
  for (const scope of [t.org, t.wg]) t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
}
const mode = (name: string, title: string, summary: string) => ({ name, version: 1, title: { de: title, en: title }, summary: { de: summary, en: summary }, brief: '', operations: [], drivers: [], settings: { type: 'object', properties: {}, additionalProperties: false }, needs: { modes: [], prerequisites: [] }, accesses: [], passes_on: false, test: false, needs_all: [] });
const MODES = { modes: [mode('coordinator', 'Koordinator', 'Die Plattform führt den Pull Request durch Reviews, Prüfungen und Konflikte.'), mode('auto_merge', 'Automatisch mergen', 'Die Plattform mergt den Pull Request, sobald alle Bedingungen erfüllt sind.')] };
const PROGRAM = (program: string, family: string, access: string, held: string | null) => ({ agent_program: program, provider_family: family, access_kind: access, runtime_feature: null, relayed: false, held });
const AGENTS = { devices: [{}], agent_default: { agent_program: 'claude-code', provider_family: 'claude', access_kind: 'subscription', model_id: null, set_by: '0193002d-0000-7000-8000-000000000001', set_at: '2026-12-12T10:00:00.000Z' }, agent_combinations: [PROGRAM('claude-code', 'claude', 'subscription', null), PROGRAM('codex-app-server', 'openai', 'api_key', 'owner_decision')] };

/** A task page: `task` replaces fields of the row, `answer` adds to the hub's answer. */
async function taskPage(task: object, answer: object = {}, tab = 'details', before?: (t: TaskWorld) => void) {
  const t = await taskWorld();
  named(t);
  on(t, { task_handling: true, multi_agent: true, task_todos: true, urgency_quota_pause: true });
  t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
  t.client.on(`GET /v1/workgroups/${t.wg}`, () => AGENTS);
  t.client.on('GET /v1/modes', () => MODES);
  const row = taskRow(t, { state: 'suspended', handling: 'session', urgency: 'normal', ...task });
  rec.putTodoText(t, rec.TODO1, 'Den Test der leeren Eingabe ergänzen');
  t.client.on(`GET /v1/tasks/${TASK}/todos`, () => rec.todosAnswer([rec.todoRow(rec.TODO1, 1)], 1));
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [sessionRow(t, { state: 'suspended', first_working_at: '2026-11-21T12:00:05.000Z' })], ...answer }));
  before?.(t);
  mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=${tab}`, 'de', undefined, undefined, { userId: t.me.id, client: t.client as never });
  return t;
}
/** The page of a session with its running work VM. */
async function sessionPage(search: string) {
  const f = await fx(() => import('@tests/ui/workvm.test'));
  const t = await taskWorld();
  named(t);
  const row = taskRow(t, { state: 'working' });
  const session = sessionRow(t, { state: 'working', first_working_at: '2026-11-21T12:00:05.000Z' });
  act(() => { putTasks(t.store, [row] as never); putSession(t.store, session as never, [], Date.now()); });
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [session] }));
  t.client.on(`GET /v1/sessions/${MAIN}`, () => ({ session, transitions: [] }));
  t.client.on(`GET /v1/tasks/${TASK}/operations`, () => ({ operations: [], next_before: null }));
  act(() => { putEvents(t.store, t.wg, [verified(t, 'workvm.state', f.vm({ cpus: 1, memory_mib: 2048, disk_gib: 15, started_at: new Date(Date.now() - 90_000).toISOString() }), { session: MAIN })]); putOperations(t.store, [f.request(t, { state: 'succeeded' })] as never); });
  mount(t, [{ path: '/o/:org/s/:session', element: <SessionScreen /> }], `/o/${t.org}/s/${MAIN}${search}`, 'de', undefined, undefined, { userId: t.me.id, client: t.client as never });
  return t;
}
async function deploy(keys: number, sub = '') {
  const f = await fx(() => import('@tests/ui/deploy-approval.test'));
  const made = await f.setup({ keys });
  const id = await made.propose();
  made.open(`/deploy/${made.target.id}/${id}${sub}`);
  return made.t;
}

/** The release card of a person whose sign-in passkey can approve. */
async function releaseWithKey() {
  const t = await SCENES.release!();
  const auth = await approvalAuthenticator('agent.dfx.swiss', 'https://agent.dfx.swiss');
  const key = await auth.add(new Uint8Array([1, 7]));
  const signIn = [{ credential_id: key.id, public_key: key.point, created_at: '2026-11-19T08:00:00.000Z' }];
  t.client.on('GET /v1/me/approval-passkeys', (_: unknown, target: string) => keysAnswer({ rpId: 'agent.dfx.swiss', signIn, dedicated: [] }, target));
  return t;
}

/** A session's page with the measured figures of its work VM (ADR-3022), or with none measured. */
async function measuredSession(measured: boolean) {
  const t = await taskWorld();
  named(t);
  const row = taskRow(t, { state: 'working' });
  const session = sessionRow(t, { state: 'working', first_working_at: '2026-11-21T12:00:05.000Z' });
  act(() => { putTasks(t.store, [row] as never); putSession(t.store, session as never, [], Date.now()); });
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [session] }));
  t.client.on(`GET /v1/sessions/${MAIN}`, () => ({ session, transitions: [] }));
  t.client.on(`GET /v1/tasks/${TASK}/operations`, () => ({ operations: [], next_before: null }));
  const body = consumptionBody(TASK) as any;
  const vm = { ...body.workvms[0], session_id: MAIN, measured_ms: 1_260_000, last_at: new Date(Date.now() - 120_000).toISOString(), cpu: { core_seconds: 640, mean_cores: 0.5, peak_cores: 1, measured_seconds: 1260 }, memory: { mean_bytes: 700e6, peak_bytes: 1_610_612_736, gib_hours: 0.25, measured_seconds: 1260 } };
  t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => (measured ? { ...body, workvms: [vm] } : { ...body, workvms: [], total: { ...body.total, workvms: 0, workvm_measured_ms: 0 } }));
  mount(t, [{ path: '/o/:org/s/:session', element: <SessionScreen /> }], `/o/${t.org}/s/${MAIN}`, 'de', undefined, undefined, { userId: t.me.id, client: t.client as never });
  return t;
}
const RUN = '0190f000-0000-7000-8000-00000000e001';
/** The platform's own checks of one head: every kind of row the tab shows. */
function ciRun(t: TaskWorld) {
  const check = (name: string, state: string, extra: object = {}) => {
    const e = verified(t, 'ci.check', { repo: 'example-org/example-repo', number: 7, sha: 'a'.repeat(40), check: name, state, reason: null, check_id: null, job_id: null, queued_at: '2026-11-21T12:00:00.000Z', started_at: null, ended_at: null, duration_ms: null, exit_code: null, summary: null, log: null, ...extra }) as any;
    e.header.ref = RUN;
    return e;
  };
  const ran = { started_at: '2026-11-21T12:00:20.000Z', ended_at: '2026-11-21T12:02:25.000Z', duration_ms: 125_000 };
  const events = [
    check('lint', 'passed', { ...ran, exit_code: 0, check_id: 'ck-0123456789aa', job_id: 'j-0123456789aa' }),
    check('unit', 'failed', { ...ran, exit_code: 1, summary: { passed: 12, failed: 3, skipped: null, errors: null }, check_id: 'ck-0123456789ab', job_id: 'j-0123456789ab', tail: 'FAILED tests/test_example.py::test_empty_input\n3 failed, 12 passed' }),
    check('build', 'error', { ...ran, reason: 'vm_lost' }),
    check('types', 'running', { started_at: '2026-11-21T12:00:20.000Z' }),
    check('integration', 'held'),
  ];
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, next_before: null, head: 0 }));
  putEvents(t.store, t.wg, events);
}

const SCENES: Record<string, () => Promise<any>> = {
  async 'pull-list'() {
    const f = await fx(() => import('@tests/ui/task-glance.test'));
    const { t } = await f.glancePage({ all: true, locale: 'de', glance: (w: any, row: any) => f.base(w, row, { pulls: f.PULLS, pulls_total: f.PULLS.length }) });
    return t;
  },
  'task-ci': () => taskPage({}, {}, 'ci', ciRun),
  async capture() {
    const f = await fx(() => import('@tests/ui/analysis.test'));
    const h = await fx(() => import('@tests/ui/task-handling.test'));
    const t = await f.world();
    named(t);
    on(t, { task_handling: true });
    t.client.on(`GET /v1/orgs/${t.org}/task-handling`, () => h.setting());
    t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
    mount(t, [{ path: '/o/:org/tasks', element: <OverviewScreen /> }], `/o/${t.org}/tasks?capture=1`, 'de', undefined, undefined, { userId: t.me.id, client: t.client as never });
    return t;
  },
  async home() {
    const f = await fx(() => import('@tests/ui/analysis.test'));
    const h = await fx(() => import('@tests/ui/task-handling.test'));
    const t = await f.world();
    named(t);
    on(t, { task_handling: true, multi_agent: true });
    t.client.on('GET /v1/modes', () => MODES);
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
    t.client.on(`GET /v1/orgs/${t.org}/task-handling`, () => h.setting());
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => AGENTS);
    mount(t, [{ path: '/o/:org', element: <HomeScreen /> }], `/o/${t.org}?new=1`, 'de', undefined, undefined, { userId: t.me.id, client: t.client as never });
    return t;
  },
  'release-keys': () => SCENES.release!(),
  'release-keys-ready': () => releaseWithKey(),
  'release-keys-further': () => releaseWithKey(),
  'deploy-no-key': () => deploy(0),
  'session-measured': () => measuredSession(true),
  'session-none': () => measuredSession(false),
  async tasks() {
    const f = await fx(() => import('@tests/ui/analysis.test'));
    const t = await f.world({ member: true });
    named(t);
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => ({ by_status: { todo: 0, inProgress: 0, completed: 0 }, by_urgency: { low: 0, normal: 0, high: 0, urgent: 0 }, by_overview: { working: 0, waiting: 0, no_agent: 0 }, total: 0 }));
    mount(t, [{ path: '/o/:org/w/:wg', element: <TaskListScreen /> }], `/o/${t.org}/w/${t.wg}`, 'de');
    return t;
  },
  async query() {
    const f = await fx(() => import('@tests/ui/query-overview.test'));
    const t = await f.world();
    f.mount(t);
    return t;
  },
  async 'new-task'() {
    const t = await taskWorld();
    named(t);
    on(t, { task_handling: true, multi_agent: true });
    const h = await fx(() => import('@tests/ui/task-handling.test'));
    t.client.on('GET /v1/modes', () => MODES);
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
    t.client.on(`GET /v1/orgs/${t.org}/task-handling`, () => h.setting());
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => AGENTS);
    mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/', 'de');
    return t;
  },
  task: () => taskPage({}, { urgency_hold: servedHold() }),
  'analysis-task': () => taskPage({ analysis: { scope: 'wg', since: '2026-11-19T12:00:00.000Z', until: '2026-11-26T12:00:00.000Z' }, agent_profile: { name: 'analysis', operations: [], reads: 'all' } }),
  async 'task-company'() {
    const { t, hub } = await identityWorld();
    named(t as never);
    own(hub, OWN, await sealed(t), { primary: true });
    company(hub, COMPANY);
    const task = taskRow(t as never, { state: 'suspended', github_identity: COMPANY });
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
    mount(t as never, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=details`, 'de', undefined, undefined, { userId: t.me.id, client: t.client as never });
    return t;
  },
  session: () => sessionPage(''),
  browser: () => sessionPage('?tab=browser'),
  async pull() {
    const f = await fx(() => import('@tests/ui/github-pull.test'));
    const m = await fx(() => import('@tests/ui/merge-requests.test'));
    const t = await taskWorld();
    named(t);
    f.profile(t);
    f.base(t, [t.wg]);
    named(t);
    on(t, { merge_requests: true, ci_start_action: true, pull_records: true, task_todos: true });
    const link = await f.linkIn(t, t.wg, TASK, { repo: rec.REPO, number: rec.NUMBER });
    t.client.on('GET /v1/me/pr-involvement', () => ({ places: [{ wg_id: t.wg, org_id: t.org, epoch: 1, tag: link.tag, answer: { link, involved: [], truncated: false, tasks: [taskRow(t, { assignee_id: t.me.id, opened: [] })] } }], tasks: [taskRow(t, { assignee_id: t.me.id, opened: [] })], unread: [] }));
    rec.putVerdict(t, 'Ein Fund hält den Merge auf');
    rec.putTodoText(t, rec.TODO1, 'Den Test der leeren Eingabe ergänzen');
    t.client.on(`GET /v1/tasks/${TASK}/todos`, () => rec.todosAnswer([rec.todoRow(rec.TODO1, 1)], 1));
    t.client.on(`GET /v1/orgs/${t.org}/pulls/DFXswiss/agent/${rec.NUMBER}`, () => ({ ...m.row({ number: rec.NUMBER }), ...rec.pullAnswer({ head_records: [rec.reviewRecord(rec.R1, 1, { merge_blocker: 1, task_todo: 1, hint: 1 })], counts: rec.counts(1, 1), decision: rec.decision('wait', ['merge_blockers', 'draft']) }) }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pulls/DFXswiss/agent/${rec.NUMBER}/merge-conditions`, () => treeAnswer(pointsWith(mixedChecks()), { number: rec.NUMBER }));
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-requests`, () => ({ requests: [], cut: false }));
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [] }));
    t.client.on(`GET /v1/workgroups/${t.wg}/ci-starts`, () => ({ starts: [], cut: false }));
    mount(t, [{ path: '/github/:owner/:repo/pull/:number', element: <PullDeepLinkScreen /> }], `/github/DFXswiss/agent/pull/${rec.NUMBER}`, 'de', undefined, undefined, { userId: t.me.id });
    return t;
  },
  async release() {
    const t = await taskWorld();
    named(t);
    on(t, { merge_requests: true });
    putTasks(t.store, [taskRow(t)] as never);
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
    t.client.on(`GET /v1/workgroups/${t.wg}/merge-grants`, () => ({ grants: [{ id: '0193002d-0000-7000-8000-0000000000b1', person_id: t.me.id, repo: 'dfxswiss/agent', base: 'main', release: true, until: null, set_by: t.me.id, set_at: '2026-11-19T10:00:00.000Z', revoked_by: null, revoked_at: null }], cut: false, can_manage: false }));
    t.client.on('GET /v1/me/approval-passkeys', (_: unknown, target: string) => keysAnswer({ rpId: 'agent.dfx.swiss', signIn: [], dedicated: [] }, target));
    const link = { ...(await sealedRow(t, { task: TASK, ref: { repo: 'example-org/agent', number: 42 } })), stale: false, person_id: t.me.id };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_: unknown, target: string) => (target.includes('state=obligation') ? { items: [], next_cursor: null } : { items: [link], next_cursor: null, counts: { open: 1, conflict: 0, untold: 0, waiting: 1, stale: 0 }, stale_people: [], open_people: [{ person_id: t.me.id, count: 1 }] }));
    mount(t, pullsRoutes as never, `/o/${t.org}/w/${t.wg}/pulls`, 'de', undefined, undefined, { userId: t.me.id, client: t.client as never });
    return t;
  },
  deploy: () => deploy(2),
  'deploy-all-keys': () => deploy(12, '/keys'),
  async workgroups() {
    const f = await fx(() => import('@tests/ui/workgroups.test'));
    const { w, one } = await f.wgWorld();
    for (const wg of [w.world.defaultWg, one]) w.client.on(`GET /v1/workgroups/${wg}`, () => ({ devices: [], placement: null, session_vm_cpus: 1 }));
    names(w, {}, { [w.world.defaultWg]: 'Allgemein', [one]: 'Entwicklung' });
    orgMount(w, f.at, `/o/${w.org}/workgroups`, {}, 'de');
    return w;
  },
  async 'new-organization'() {
    const f = await fx(() => import('@tests/ui/workgroups.test'));
    const w = await f.switcherWorld();
    names(w, { [w.me.id]: 'Ada' });
    orgMount(w, [{ path: '*', element: <OrgSwitcher /> }], '/', {}, 'de');
    return w;
  },
  async 'wg-settings'() {
    const t = await taskWorld();
    named(t);
    on(t, { multi_agent: true });
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => AGENTS);
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
    const p = await fx(() => import('@tests/ui/profiles.test'));
    t.client.on(`GET /v1/workgroups/${t.wg}/agent-profiles`, () => p.PROFILES);
    t.client.on(`GET /v1/workgroups/${t.wg}/auto-merge`, () => ({ enabled: true, identity_id: null, set_by: null, set_at: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}/logs`, () => ({ released: false, set_by: null, set_at: null, configured: true, queries: [], next_before: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}/deploy-targets`, () => ({ targets: [], more: false }));
    t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
    mount(t, wgSettingsRoutes as never, `/o/${t.org}/w/${t.wg}/settings`, 'de', undefined, undefined, { userId: t.me.id });
    return t;
  },
  async 'task-handling'() {
    const h = await fx(() => import('@tests/ui/task-handling.test'));
    const t = await taskWorld();
    named(t);
    setConfig(t.store, h.ON);
    t.client.on(`GET /v1/orgs/${t.org}/task-handling`, () => h.setting());
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
    mount(t, [{ path: '/o/:org/settings/task-handling', element: <TaskHandlingScreen /> }], `/o/${t.org}/settings/task-handling`, 'de');
    return t;
  },
  async 'settings-model'() {
    const t = await taskWorld();
    setConfig(t.store, { models: { platform: ['deepseek/deepseek-v4.1-flash-1017'], api_key: ['claude-sonnet-5-5', 'claude-opus-5-5'], subscription: ['claude-opus-5-5'] }, defaults: { platform: 'deepseek/deepseek-v4.1-flash-1017' } } as never);
    setProfile(t.store, { settings: { model_access: 'auto', model_id: null, locale: 'de', fallback: { own_to_dfx: false, operator_to_platform: true } } } as never);
    mount(t, [{ path: '/settings', element: <ModelSection /> }], '/settings', 'de');
    return t;
  },
  async 'settings-confirmations'() {
    const f = await fx(() => import('@tests/ui/confirmations.test'));
    f.mountSection({ 'GET /v1/me/step-confirmations': { confirmations: [], cut: false } });
    return null;
  },
  async offers() {
    const f = await fx(() => import('@tests/ui/offers.test'));
    await f.openOffers(['de']);
    return null;
  },
  async conversation() {
    const f = await fx(() => import('@tests/ui/messages.test'));
    const w = await f.setup();
    w.client.on('GET /v1/direct-messages', () => ({ org: w.org, with: w.bob.id, messages: [], next_before: null, read_id: null, unread: 0, total: 0 }));
    f.conversations(w, []);
    orgMount({ ...w, me: w.ada } as never, f.ROUTES, `/o/${w.org}/messages/${w.bob.id}`, {}, 'de');
    return w;
  },
  async community() {
    const f = await fx(() => import('@tests/ui/community.test'));
    const w = f.world();
    f.ready(w.store, { messages: [f.message(1, { text: 'Guten Morgen zusammen' }), f.message(2, { text: 'Die neue Liste ist da.' })] });
    f.mount(w, 'de');
    return null;
  },
};

await Promise.all([preloadScreens(), ...LOCALES.map((locale) => loadErrorTexts(locale))]);
const world = await SCENES[scene]!();
if (scene !== 'offers') for (const div of document.querySelectorAll('body > div')) div.className = 'mx-auto max-w-screen-xl p-4 md:p-6';
(window as any).calls = world?.client?.calls;
document.documentElement.dataset.ready = 'true';
