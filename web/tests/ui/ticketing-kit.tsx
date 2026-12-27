// Shared test world of the ADR-455 task page parts (custom fields, labels, links, history, capture) in jsdom: the core
// task world with a second workgroup, names, two topics, routes that answer empty, and helpers for verified entries.
import { render } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { createI18n } from '../../src/core/i18n';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { setLog } from '../../src/core/store/slices/orgs';
import type { FieldDef } from '../../src/core/tasks/fields';
import { I18nProvider } from '../../src/ui/i18n';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { idOf } from '../core/log/world';
import { type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

export const TASK = '0190f000-0000-7000-8000-000000000001';
export const OTHER = '0190f000-0000-7000-8000-000000000002';
export const THIRD = '0190f000-0000-7000-8000-000000000003';
export const TOPIC = '0190f000-0000-7000-8000-0000000000c1';
export const TOPIC2 = '0190f000-0000-7000-8000-0000000000c2';
/** An organization the store holds no log of. */
export const STRANGER = '0190f000-0000-7000-8000-0000000000ff';

/** A verified entry of `scope` (seq) with the header fields given. */
export function entry(
  t: TaskWorld,
  scope: string,
  seq: number,
  header: Record<string, unknown>,
  body: unknown,
  org: string = t.org,
): EventEntry {
  return {
    org,
    scopeId: scope,
    scopeSeq: seq,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: { id: `${scope}-${seq}`, ts: '2026-11-21T12:00:00.000Z', author: t.me.id, ...header },
    body,
  };
}

/** The field definitions of `topic` as a verified `topic.fields`. */
export function defs(t: TaskWorld, seq: number, topic: string, fields: readonly FieldDef[], org = t.org): void {
  putEvents(t.store, org, [entry(t, org, seq, { kind: 'topic.fields', ref: topic }, { fields }, org)]);
}

/** A label as a verified `label.profile`. */
export function label(t: TaskWorld, seq: number, id: string, body: Record<string, unknown>): void {
  putEvents(t.store, t.org, [entry(t, t.org, seq, { kind: 'label.profile', ref: id }, body)]);
}

/** The values and labels of `task` as a verified `task.fields`. */
export function fieldSet(
  t: TaskWorld,
  seq: number,
  task: string,
  values: Record<string, unknown>,
  labels: readonly string[] = [],
  wg: string = t.wg,
): void {
  putEvents(t.store, wg, [entry(t, wg, seq, { kind: 'task.fields', task }, { values, labels })]);
}

/** A verified `task.meta` of `task` (its title). */
export function meta(t: TaskWorld, seq: number, task: string, body: Record<string, unknown>, wg: string = t.wg): void {
  putEvents(t.store, wg, [entry(t, wg, seq, { kind: 'task.meta', task }, body)]);
}

/** Ada's org with names, two topics, a workgroup "Research" and routes that answer empty lists. */
export async function ticketWorld(): Promise<{ t: TaskWorld; research: string }> {
  const t = await taskWorld();
  const research = await idOf('research');
  await t.world.batch(t.ada, [{ type: 'wg_create', wg: research, epoch: 1 }]);
  setLog(t.store, t.org, t.world.log!);
  putEvents(t.store, t.org, [
    entry(t, t.org, 1, { kind: 'wg.profile', wg: t.wg }, { name: 'Default' }),
    entry(t, t.org, 2, { kind: 'wg.profile', wg: research }, { name: 'Research' }),
    entry(t, t.org, 3, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' }),
    entry(t, t.org, 4, { kind: 'topic.profile', ref: TOPIC }, { name: 'Billing' }),
    entry(t, t.org, 5, { kind: 'topic.profile', ref: TOPIC2 }, { name: 'Payroll' }),
  ]);
  for (const wg of [t.wg, research]) {
    t.client.on(`GET /v1/workgroups/${wg}/tasks`, () => ({ tasks: [], next_before: null }));
  }
  for (const scope of [t.org, t.wg, research]) {
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));
  }
  t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
  return { t, research };
}

/** Mounts `element` at `/x` (a task link goes to `/o/:org/t/:task`); returns the router. */
export const mount = (t: TaskWorld, element: ReactNode, locale: 'en' | 'de' = 'en') =>
  mountPath(t, '/x', element, '/x', locale);

/** Mounts `element` as the page of `path` at the address `at`. */
export function mountPath(t: TaskWorld, path: string, element: ReactNode, at: string, locale: 'en' | 'de' = 'en') {
  const router = createMemoryRouter(
    [
      { path, element },
      { path: '/o/:org/t/:task', element: <p data-testid="task.page" /> },
    ],
    { initialEntries: [at] },
  );
  const app = appStandIn({ store: t.store, tasks: t.context });
  const view = render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return { router, view };
}

/** The answer of `POST /v1/events` for `scope` (counting scope_seq up from `from`). */
export function accept(scope: string, from = 100) {
  let seq = from;
  return () => {
    seq += 1;
    return { results: [{ id: `e${seq}`, scope_id: scope, scope_seq: seq }] };
  };
}
