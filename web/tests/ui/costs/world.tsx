// The pages of the cost monitoring over a fake hub (ADR-1010): a store with the organization's member names (verified
// `member.profile` events), a client whose answers the test gives per request target, and a memory router with the
// pages. A test answers a request for one page of a list (`?part=`) with the whole answer it stands in (`answered`).
// Every request is recorded.
import { render } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { createStore } from '../../../src/core/store';
import { putEvents } from '../../../src/core/store/slices/events';
import { I18nProvider } from '../../../src/ui/i18n';
import { CostsModelsScreen } from '../../../src/ui/screens/costs/CostsModelsScreen';
import { CostsPeopleScreen } from '../../../src/ui/screens/costs/CostsPeopleScreen';
import { CostsPersonModelsScreen } from '../../../src/ui/screens/costs/CostsPersonModelsScreen';
import { CostsPersonScreen } from '../../../src/ui/screens/costs/CostsPersonScreen';
import { CostsPersonTasksScreen } from '../../../src/ui/screens/costs/CostsPersonTasksScreen';
import { CostsScreen } from '../../../src/ui/screens/costs/CostsScreen';
import { CostsTasksScreen } from '../../../src/ui/screens/costs/CostsTasksScreen';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { ADA, answered, BOB, ORG } from '../../core/costs/fixtures';
import { appStandIn } from '../app-stand-in';

/** The hub's answer to a request target: a body, or a thrown refusal. */
export type Answer = (target: string) => unknown;

export const PAGES = [
  { path: '/o/:org/costs', element: <CostsScreen /> },
  { path: '/o/:org/costs/people', element: <CostsPeopleScreen /> },
  { path: '/o/:org/costs/people/:user', element: <CostsPersonScreen /> },
  { path: '/o/:org/costs/people/:user/tasks', element: <CostsPersonTasksScreen /> },
  { path: '/o/:org/costs/tasks', element: <CostsTasksScreen /> },
  { path: '/o/:org/costs/models', element: <CostsModelsScreen /> },
  { path: '/o/:org/costs/people/:user/models', element: <CostsPersonModelsScreen /> },
  { path: '/o/:org/t/:task', element: <p data-testid="task-page">task</p> },
  { path: '/subscriptions/usage', element: <p data-testid="usage-page">usage</p> },
];

/** Opens `path` with the fake hub `answer`; returns the router and the recorded request targets. */
export function open(path: string, answer: Answer, locale: 'en' | 'de' = 'en') {
  const store = createStore();
  putEvents(
    store,
    ORG,
    [
      [ADA, 'Ada Lovelace'],
      [BOB, 'Bob Builder'],
    ].map(([id, name], index) => ({
      org: ORG,
      scopeId: ORG,
      scopeSeq: index + 1,
      receivedAt: null,
      event: {},
      status: 'verified' as const,
      code: null,
      header: { kind: 'member.profile', ref: id!, author: id!, wg: '', id: `e${index}` },
      body: { display_name: name },
    })),
  );
  const request = vi.fn(async (_method: string, target: string) => answered(target, await answer(target)));
  // as the session's `tasks` (`core/account/session.ts`): a getter that builds a new object on every access, so a page
  // that starts its reads anew whenever its context changes would render without end here as in the app
  const app = {
    store,
    get tasks() {
      return { store, client: { request }, now: () => Date.now() };
    },
  };
  const router = createMemoryRouter(PAGES, { initialEntries: [path] });
  const view = render(
    <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  const targets = () => request.mock.calls.map((call) => call[1]);
  const address = () => `${router.state.location.pathname}${router.state.location.search}`;
  return { router, request, targets, address, view, store };
}

/** Sets what `document.visibilityState` answers and tells the page (`visibilitychange`). */
export function showPage(state: 'visible' | 'hidden'): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

/** A reconnect of the live channel: the store counts a new `connection.round`. */
export function reconnect(store: ReturnType<typeof createStore>): void {
  store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 }));
}

/** The parameters of a recorded request target. */
export const paramsOf = (target: string): Record<string, string> =>
  Object.fromEntries(new URL(target, 'https://hub.example').searchParams);
