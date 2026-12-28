// The pages of the AI value overview over a fake hub (ADR-1164): a store with the member names of the contract's
// fixtures (verified `member.profile` events), optionally the signed-in person as an admin of the organization, a client
// whose answers the test gives per method and request target, and a memory router with the six pages. Every request is
// recorded.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { render } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { putEvents } from '../../../src/core/store/slices/events';
import { orgEntry } from '../../../src/core/store/slices/orgs';
import { I18nProvider } from '../../../src/ui/i18n';
import { ValueAssumptionsScreen } from '../../../src/ui/screens/costs/value/ValueAssumptionsScreen';
import { ValueModelsScreen, ValuePeopleScreen, ValueTasksScreen } from '../../../src/ui/screens/costs/value/ValueLists';
import { ValueScreen } from '../../../src/ui/screens/costs/value/ValueScreen';
import { ValueSubscriptionsScreen } from '../../../src/ui/screens/costs/value/ValueSubscriptionsScreen';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { answered, ORG } from '../../core/costs/fixtures';
import { appStandIn } from '../app-stand-in';

export { ORG };

const CONTRACTS = join(import.meta.dirname, '../../../../contracts/fixtures/api');
const fixture = (path: string): Record<string, unknown> =>
  JSON.parse(readFileSync(join(CONTRACTS, path), 'utf8')) as Record<string, unknown>;

/** The responsible people of the contract's fixtures. */
export const ADA = '01930000-0000-7000-8000-000000000005';
export const BOB = '01930000-0000-7000-8000-000000000006';

/** The admin's answer of the contract (`valid/admin.json`), changed by `patch`. */
export const answerOf = (patch: Record<string, unknown> = {}): Record<string, unknown> => ({
  ...fixture('org-costs-value.response/valid/admin.json'),
  ...patch,
});

/** Another valid answer of the contract by its file name. */
export const fixtureOf = (name: string): Record<string, unknown> => fixture(`org-costs-value.response/valid/${name}`);

/** The settings answer of the contract with the rows written. */
export const writtenOf = (prices: number, assignments: number): Record<string, unknown> => ({
  ...fixture('org-costs-value-settings-put.response/valid/basic.json'),
  written: { prices, assignments },
});

/** The hub's answer to a request: a body, or a thrown refusal. */
export type Answer = (target: string, method: string, body: unknown) => unknown;

/** The stored settings of the contract (`valid/basic.json`), changed by `patch`. */
export const settingsOf = (patch: Record<string, unknown> = {}): Record<string, unknown> => ({
  ...fixture('org-costs-value-settings.response/valid/basic.json'),
  ...patch,
});

/** Another valid answer of the stored settings by its file name. */
export const settingsFixture = (name: string): Record<string, unknown> =>
  fixture(`org-costs-value-settings.response/valid/${name}`);

const SETTINGS = `/v1/orgs/${ORG}/costs/value/settings`;

/** The value requests' answers: the answer of a period (`get`), the save (`put`) and the stored settings (`stored`);
 *  every other request refused. */
export const hub =
  (
    get: (target: string) => unknown,
    put: (body: unknown) => unknown = () => writtenOf(1, 0),
    stored: () => unknown = () => settingsOf(),
  ): Answer =>
  (target, method, body) => {
    if (!target.startsWith(`/v1/orgs/${ORG}/costs/value`)) throw new HubError('not_found', 404);
    if (method === 'PUT') return put(body);
    return target === SETTINGS ? stored() : get(target);
  };

export const PAGES = [
  { path: '/o/:org/costs/value', element: <ValueScreen /> },
  { path: '/o/:org/costs/value/tasks', element: <ValueTasksScreen /> },
  { path: '/o/:org/costs/value/people', element: <ValuePeopleScreen /> },
  { path: '/o/:org/costs/value/models', element: <ValueModelsScreen /> },
  { path: '/o/:org/costs/value/assumptions', element: <ValueAssumptionsScreen /> },
  { path: '/o/:org/costs/value/subscriptions', element: <ValueSubscriptionsScreen /> },
  { path: '/o/:org/t/:task', element: <p data-testid="task-page">task</p> },
];

export interface Options {
  /** The signed-in person: an admin of the organization, a member (`colleague`), a person whose organization's log is
   *  not read yet (`member`, the default), or one the store does not name yet. */
  readonly role?: 'admin' | 'colleague' | 'member' | 'anonymous';
  readonly locale?: 'en' | 'de';
  /** The organization's verified name (`org.profile`); not known without it. */
  readonly orgName?: string;
}

/** Names the signed-in person as an admin of `org` in the organization's log (`useOrgView`). */
export function makeAdmin(store: ReturnType<typeof createStore>, org: string): void {
  const state = { isAdmin: (id: string) => id === ADA, principals: new Map(), invites: new Map(), epoch: () => 1 };
  store.update('orgs', (orgs) => ({
    ...orgs,
    byId: { ...orgs.byId, [org]: { ...orgEntry(orgs, org), log: { state } as never } },
  }));
}

/** Opens `path` with the fake hub `answer`; returns the router and the recorded requests. */
export function open(path: string, answer: Answer, options: Options = {}) {
  const store = createStore();
  const named = (options.orgName === undefined ? [] : [{ name: options.orgName }]).map((body) => ({
    header: { kind: 'org.profile', ref: '', author: ADA, wg: '' },
    body,
  }));
  const people = [
    [ADA, 'Ada Lovelace'],
    [BOB, 'Bob Builder'],
  ].map(([id, name]) => ({
    header: { kind: 'member.profile', ref: id!, author: id!, wg: '' },
    body: { display_name: name },
  }));
  putEvents(
    store,
    ORG,
    [...people, ...named].map(({ header, body }, index) => ({
      org: ORG,
      scopeId: ORG,
      scopeSeq: index + 1,
      receivedAt: null,
      event: {},
      status: 'verified' as const,
      code: null,
      header: { ...header, id: `e${index}` },
      body,
    })),
  );
  const role = options.role ?? 'member';
  if (role !== 'member') {
    makeAdmin(store, ORG);
    if (role === 'admin') store.update('me', (me) => ({ ...me, userId: ADA }));
    if (role === 'colleague') store.update('me', (me) => ({ ...me, userId: BOB }));
  }
  const request = vi.fn(async (method: string, target: string, init?: { body?: unknown }) =>
    answered(target, await answer(target, method, init?.body)),
  );
  // as the session's `tasks` (`core/account/session.ts`): a getter that builds a new object on every access
  const app = {
    store,
    get tasks() {
      return { store, client: { request }, now: () => Date.now() };
    },
  };
  const router = createMemoryRouter(PAGES, { initialEntries: [path] });
  const view = render(
    <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(options.locale ?? 'en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  /** The value requests: method and target. */
  const calls = () =>
    request.mock.calls
      .filter((call) => call[1].startsWith(`/v1/orgs/${ORG}/costs/value`))
      .map((call) => ({ method: call[0], target: call[1], body: call[2]?.body }));
  /** The reads of a period (not of the stored settings). */
  const gets = () => calls().filter((call) => call.method === 'GET' && call.target !== SETTINGS);
  /** The reads of the stored settings. */
  const settingsGets = () => calls().filter((call) => call.method === 'GET' && call.target === SETTINGS);
  const address = () => `${router.state.location.pathname}${router.state.location.search}`;
  return { router, request, calls, gets, settingsGets, address, view, store };
}

/** Switches the hub's feature `cost_monitoring` on in the store's configuration (`GET /v1/config`). */
export function costMonitoring(store: ReturnType<typeof createStore>): void {
  store.update('config', (config) => ({
    ...config,
    config: { ...config.config, features: { cost_monitoring: true } } as never,
  }));
}

/** The parameters of a recorded request target. */
export const paramsOf = (target: string): Record<string, string> =>
  Object.fromEntries(new URL(target, 'https://hub.example').searchParams);
