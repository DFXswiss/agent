import '@web/index.css';
import { act } from '@testing-library/react';
import { putTasks } from '@web/core/store/slices/tasks';
import { routes as entryRoutes } from '@web/ui/screens/open-pulls/routes';
import { routes as wgRoutes } from '@web/ui/screens/pulls/routes';
import { taskRow, taskWorld } from '@tests/core/tasks/world';
import { sealedRow } from '@tests/core/pulls/rows';
import { mount } from '@tests/ui/chat-world';

const q = new URLSearchParams(location.search);
const scene = q.get('scene') ?? 'one';
if (q.get('theme') === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
const TASK = '0190f000-0000-7000-8000-000000000001';
const now = Date.now();
const iso = (hours: number) => new Date(now - hours * 3600_000).toISOString();
const t = await taskWorld();
const one = scene === 'one';
t.store.update('config', (c: any) => ({ ...c, config: { ...c.config, features: { pulls_one_page: one, pulls_stale_by_person: true, pulls_age_filter: one } } }));
const row = taskRow(t, { task_id: TASK }) as any;
putTasks(t.store, [row]);
const on = (route: string, f: any) => t.client.on(route, f);
on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
on('GET /v1/me/devices', () => ({ devices: [] }));
for (const s of [t.org, t.wg]) on(`GET /v1/scopes/${s}/events`, () => ({ events: [], next_after: null, head: 0 }));
const names = ['agent', 'api', 'app', 'services', 'docs'];
const repos = names.map((n, i) => ({ repo: `example-org/${n}`, open: [7, 4, 2, 1, 0][i] }));
on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({ repos, total: 14, uncounted: 0 }));
on(`GET /v1/orgs/${t.org}/pulls/open-history`, () => {
  const start = Math.floor(now / 1800_000) * 1800_000 - 335 * 1800_000;
  const points = Array.from({ length: 336 }, (_, i) => ({ at: new Date(start + i * 1800_000).toISOString(), open: 10 + Math.round(4 * Math.sin(i / 30)), state: 'complete' }));
  return { slot_seconds: 1800, days: 30, person: null, first_at: points[0].at, latest_at: points.at(-1)!.at, points };
});
const pull = (n: number, v: object) => ({ id: `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`, repo: 'example-org/agent', number: n, title: `Pull Request ${n}`, author: 'someone', draft: false, base: 'develop', release: false, created_at: iso(n), updated_at: iso(2), changed_at: iso(1), state: 'review', blockers: ['review1_missing'], task: null, task_hidden: false, person_id: t.me.id, next: 'author', ...v });
on(`GET /v1/orgs/${t.org}/pulls/open-all`, (_: unknown, target: string) => target.includes('kind=release')
  ? { total: 1, uncounted: 0, pulls: [pull(90, { release: true, base: 'staging', state: 'ready', blockers: ['release'], next: 'release', title: 'Release: develop -> staging' })], more: false, next: null }
  : { total: 3, uncounted: 0, pulls: [pull(42, {}), pull(43, { state: 'ready', blockers: [], next: 'merge' }), pull(44, { state: 'draft', draft: true })], more: false, next: null });
const merge = { setting: 'inherit', conditions: null, effective: true, state: 'waiting', reason: 'checks', refusals: 0, updated_at: iso(3) };
const link = async (n: number, v: object = {}) => ({ ...(await sealedRow(t, { task: TASK, ref: { repo: 'example-org/agent', number: n } })), stale: false, person_id: t.me.id, auto_merge: merge, ...v });
const open = [await link(42), await link(43)];
const owed = [await link(31, { outcome: 'merged', outcome_at: iso(30), obligation: { state: 'review', opened_at: iso(30), fix: null } }), await link(32, { outcome: 'merged', outcome_at: iso(40), obligation: { state: 'fix', opened_at: iso(40), fix: null } })];
on(`GET /v1/workgroups/${t.wg}/pr-links`, (_: unknown, target: string) => target.includes('state=obligation')
  ? { items: owed, next_cursor: null }
  : { items: open, next_cursor: null, counts: { open: 2, conflict: 0, untold: 0, waiting: 2, stale: 0 }, stale_people: [], open_people: [{ person_id: t.me.id, count: 2 }] });
const path = { one: `/o/${t.org}/pulls`, landing: `/o/${t.org}/pulls`, obligations: `/o/${t.org}/w/${t.wg}/pulls/obligations` }[scene]!;
act(() => { mount(t, [...entryRoutes, ...wgRoutes] as any, path, (q.get('lang') ?? 'de') as any); });
document.body.firstElementChild; document.querySelector('body > div')!.className = 'mx-auto max-w-screen-xl p-4 md:p-6';
(window as any).calls = t.client.calls;
