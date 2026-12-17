// Shared setup of the chat, sessions and Claude Code screen tests: the core task world (verified org, keys, scriptable
// client) mounted in a memory router with the app environment, and builders for verified `events` entries.
import { render } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { createI18n } from '../../src/core/i18n';
import type { EventEntry } from '../../src/core/store/slices/events';
import { Prefs } from '../../src/core/account/prefs';
import type { BrowserContext } from '../../src/core/browser/watch';
import { I18nProvider } from '../../src/ui/i18n';
import { AppEnvProvider } from '../../src/ui/shell/context';
import type { TaskWorld } from '../core/tasks/world';
import { type AppParts, appStandIn } from './app-stand-in';

export const TASK = '0190f000-0000-7000-8000-000000000001';
export const MAIN = '0190f000-0000-7000-8000-0000000000a1';

export interface Mounted {
  readonly router: ReturnType<typeof createMemoryRouter>;
  readonly browser: BrowserContext;
  readonly prefs: Prefs;
}

/** The Browser tab's context: an empty record, a watch that does nothing and an opener that refuses. */
export function emptyBrowser(t: TaskWorld): BrowserContext {
  return {
    store: t.store,
    client: { request: async () => ({ events: [], next_after: null, head: 0 }) },
    read: async () => [],
    watches: () => ({ watch: () => ({ setKbps: () => undefined, release: () => undefined }) }),
    opener: () => () => Promise.reject(new Error('no frames here')),
  };
}

export function mount(
  t: TaskWorld,
  routes: { path: string; element: ReactNode }[],
  path: string,
  locale: 'en' | 'de' = 'en',
  browser: BrowserContext = emptyBrowser(t),
  prefs: Prefs = new Prefs(null),
  extra: AppParts = {},
): Mounted {
  const router = createMemoryRouter([...routes, { path: '*', element: <p data-testid="elsewhere">elsewhere</p> }], {
    initialEntries: [path],
  });
  // `extra`: further members of the app a screen calls (such as `activate`), as test doubles; without a signed-in user
  // of the app (the session pages compare it with a session's owner) and with a hub that switches no feature on
  const app = appStandIn({ store: t.store, tasks: t.context, browser, prefs, userId: null, config: {}, ...extra });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return { router, browser, prefs };
}

let next = 100;

/** A verified event of the task in the world's workgroup. */
export function verified(
  t: TaskWorld,
  kind: string,
  body: unknown,
  options: { session?: string; author?: string; ts?: string; seq?: number } = {},
): EventEntry {
  const seq = options.seq ?? next++;
  const header = {
    id: `id-${seq}`,
    kind,
    task: TASK,
    session: options.session ?? '',
    author: options.author ?? t.me.id,
    ts: options.ts ?? '2026-11-21T12:00:05.000Z',
  };
  return {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: seq,
    receivedAt: null,
    event: { header },
    status: 'verified',
    code: null,
    header,
    body,
  };
}
