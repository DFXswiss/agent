// The world of the milestone pages in jsdom (ADR-1049 section 9): the core task world with the hub's feature
// `milestones` on, the routes of the pages and the hub's answers of `tests/core/milestones/fixtures.ts`.
import type { PlatformConfig } from '../../src/core/config/check';
import { setConfig } from '../../src/core/store/slices/config';
import { routes } from '../../src/ui/screens/milestones/routes';
import older from '../../../contracts/fixtures/api/config.response/valid/basic.json';
import { taskWorld, type TaskWorld, type WorldOptions } from '../core/tasks/world';
import { mount } from './chat-world';

export const config = (on: boolean): PlatformConfig => ({ ...older, features: { milestones: on } }) as PlatformConfig;

/** The pages of milestones and a stand-in of the task page. */
export const SCREENS = [
  ...routes.map((route) => ({ path: route.path!, element: route.element })),
  { path: '/o/:org/t/:task', element: <p data-testid="task-page">task</p> },
  { path: '/o/:org/pulls', element: <p data-testid="pulls-page">pulls</p> },
];

/** A task world with milestones on and every pull of events answered empty. */
export async function milestoneWorld(options: WorldOptions = {}): Promise<TaskWorld> {
  const t = await taskWorld(options);
  setConfig(t.store, config(true));
  const empty = () => ({ events: [], next_after: null, head: 0 });
  t.client.on(`GET /v1/scopes/${t.org}/events`, empty);
  t.client.on(`GET /v1/scopes/${t.wg}/events`, empty);
  return t;
}

/** Mounts the pages at `path`. */
export const open = (t: TaskWorld, path: string) => mount(t, SCREENS, path);

export const listPath = (t: TaskWorld) => `/v1/orgs/${t.org}/milestones`;
export const onePath = (t: TaskWorld, id: string) => `${listPath(t)}/${id}`;
