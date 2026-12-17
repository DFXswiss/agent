// Shared set-up of the tests of the shared parts of work management (WM-06): the task world of the core tests (an org
// with a verified log, the signed-in member, a scriptable hub client), the switch of the hub's configuration, and a part
// mounted in the app's environment, the i18n of a locale and a route of the organization (`/o/:org/...`), whose address
// the test reads.
import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import type { AppSession } from '../../../src/core/account/session';
import { createI18n, type Locale } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { setSwitch } from '../../core/work/fixtures';
import { taskWorld, type TaskWorld } from '../../core/tasks/world';
import { appStandIn } from '../app-stand-in';

export type WorkWorld = TaskWorld & { readonly app: AppSession };

/** The task world with work management on (`on` true), off (false) or a hub from before the switch (null). */
export async function workWorld(on: boolean | null = true): Promise<WorkWorld> {
  const t = await taskWorld();
  setSwitch(t.store, on);
  const app = appStandIn({ store: t.store, tasks: t.context });
  return { ...t, app };
}

function Address() {
  const location = useLocation();
  return (
    <output hidden data-testid="work.address">
      {location.pathname}
    </output>
  );
}

/** The path the router is at. */
export const pathname = (): string => screen.getByTestId('work.address').textContent;

/** The environment of `mountWork` as the wrapper of a hook. */
export function wrapperOf(t: WorkWorld) {
  return function Wrapper({ children }: { readonly children: ReactNode }) {
    return (
      <I18nProvider value={createI18n('en')}>
        <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
          <MemoryRouter initialEntries={[`/o/${t.org}/page`]}>{children}</MemoryRouter>
        </AppEnvProvider>
      </I18nProvider>
    );
  };
}

/** Mounts `node` in the app's environment at `/o/<org>/page` (`at` another address). */
export function mountWork(t: WorkWorld, node: ReactNode, options: { locale?: Locale; at?: string } = {}) {
  const frame = (child: ReactNode) => (
    <I18nProvider value={createI18n(options.locale ?? 'en')}>
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <MemoryRouter initialEntries={[options.at ?? `/o/${t.org}/page`]}>
          <Address />
          <Routes>
            <Route path="/o/:org/*" element={child} />
            <Route path="*" element={child} />
          </Routes>
        </MemoryRouter>
      </AppEnvProvider>
    </I18nProvider>
  );
  const view = render(frame(node));
  return { ...view, update: (next: ReactNode) => view.rerender(frame(next)) };
}
