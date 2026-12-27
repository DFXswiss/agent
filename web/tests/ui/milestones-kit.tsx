// The world of the milestone pages in jsdom (ADR-1049 section 9): the core task world with the hub's feature
// `milestones` on, the routes of the pages and the hub's answers of `tests/core/milestones/fixtures.ts`.
import { fireEvent, screen, within } from '@testing-library/react';
import { expect } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { setConfig } from '../../src/core/store/slices/config';
import { routes } from '../../src/ui/screens/milestones/routes';
import older from '../../../contracts/fixtures/api/config.response/valid/basic.json';
import type { showAnswer } from '../core/milestones/fixtures';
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
export const open = (t: TaskWorld, path: string, locale: 'en' | 'de' = 'en') => mount(t, SCREENS, path, locale);

/** The read failures that show the neutral "not available" page (06-web.md section 12.6). */
export const HIDDEN_FAILURES = [
  ['not_found', 404],
  ['forbidden', 403],
] as const;

/** The page `testId` is the shared "not available" page: no code, no retry (it never reveals whether it exists). */
export async function expectNotAvailable(testId: string): Promise<void> {
  const page = await screen.findByTestId(testId);
  expect(within(page).getByTestId('not-available.title')).toBeInTheDocument();
  expect(within(page).queryByTestId('load-error.code')).toBeNull();
  expect(within(page).queryByTestId('load-error.retry')).toBeNull();
}

/** The page `testId` is the shared load error with `code`; "Try again" is pressed. */
export async function retryLoadError(testId: string, code: string): Promise<void> {
  const page = await screen.findByTestId(testId);
  expect(within(page).getByTestId('load-error.code')).toHaveTextContent(code);
  fireEvent.click(within(page).getByTestId('load-error.retry'));
}

export const listPath = (t: TaskWorld) => `/v1/orgs/${t.org}/milestones`;
export const onePath = (t: TaskWorld, id: string) => `${listPath(t)}/${id}`;

/** An answer of `showAnswer`, also with other rows, texts or profiles. */
export type ShowAnswer = Pick<Awaited<ReturnType<typeof showAnswer>>, 'milestone'> & {
  readonly prs: readonly { readonly state: string }[];
  readonly tasks: readonly unknown[];
  readonly items: readonly { readonly done: boolean }[];
  readonly item_texts?: unknown;
};

/** The hub serves the milestone `id` with `answer`, and the whole lists of its pull requests, tasks and items. */
export function serve(t: TaskWorld, id: string, answer: ShowAnswer) {
  t.client.on(`GET ${onePath(t, id)}`, () => answer);
  const { prs, tasks, items, item_texts } = answer;
  const missing = (target: string) => target.includes('missing=true');
  t.client.on(`GET ${onePath(t, id)}/prs`, (_body, target) => {
    const rows = missing(target) ? prs.filter((row) => row.state !== 'merged') : prs;
    return { prs: rows, next_cursor: null, total: rows.length };
  });
  t.client.on(`GET ${onePath(t, id)}/tasks`, () => ({ tasks, next_cursor: null, total: tasks.length }));
  t.client.on(`GET ${onePath(t, id)}/items`, (_body, target) => {
    const rows = missing(target) ? items.filter((row) => !row.done) : items;
    return { items: rows, next_cursor: null, total: rows.length, item_texts };
  });
}
