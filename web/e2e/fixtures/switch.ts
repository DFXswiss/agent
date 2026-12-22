// The switch of the start page of net free (ADR-1189) in the browsers of both Playwright suites: the web specs
// (`fixtures/test.ts`, `volume/fixtures.ts`, the global setup's keeper) and the platform E2E suite
// (`e2e/platform/fixtures/test.ts`, which extends the web fixtures). The hubs of both suites have every feature on
// (`scripts/hub_test_server.py`, `e2e/platform/orchestrator/services.py`); a spec sets this switch itself, never by
// the shipped value. Plain functions, so the global setup and the unit tests use them without the fixtures.
import type { Browser, BrowserContext, BrowserContextOptions, Page } from '@playwright/test';

/**
 * The hub's switch of the start page of net free: the value of `START_NET_FREE` of `src/core/work/features.ts`, which
 * this suite cannot import (its project, `tsconfig.node.json`, does not hold the store slices that module's types
 * need); `tests/build/e2e-fixtures.test.ts` checks that both are the same.
 */
export const START_NET_FREE = 'start_net_free';
/**
 * The hub's switch of the chosen default `coordinator` (ADR-1417, addendum "The chosen default"): the value of
 * `COORDINATOR_DEFAULT` of `src/core/work/features.ts`, checked the same way. The suites' hubs have it on with every
 * feature, but the field "Working modes" ticks it only once the hub's catalogue has answered, so a task of a spec would
 * get the mode or not by timing; every browser of both suites reads it off, and every task the specs create is an
 * ordinary one. The default itself is tested in `tests/ui/modes.test.tsx`.
 */
export const COORDINATOR_DEFAULT = 'coordinator_default';

/** What Playwright says of a routed request whose test ended or whose page, context or browser closed meanwhile (a
 *  page load of the app that the test's end cut off; seen on a loaded machine in `connect.spec.ts`): the reason of
 *  Playwright's own `context` fixture at the test's end ("Test ended."), a context closed without a reason - the
 *  fixtures' `newContext`, the volume user's context, a page of `switchedBrowser` - ("Request context disposed."), and
 *  a page, context or browser closed under the read ("… has been closed"). */
const ENDED = ['Test ended', 'Request context disposed', 'has been closed'];

/**
 * Answers `GET /v1/config` of `context` with the hub's own answer and the switch `start_net_free` (`START_NET_FREE`
 * of `src/core/work/features.ts`) set to `on()` at the time of each read (the app reads the configuration with every
 * page load), and the switch `coordinator_default` off (`COORDINATOR_DEFAULT`). A later call on the same context wins (Playwright runs the newest route first). A read still on its way
 * when the test ends or its context closes has nobody left to answer (`ENDED`): it is dropped, never reported as the
 * test's error; every other failure of the read is.
 */
export async function startNetFreeSwitch(context: BrowserContext, on: () => boolean): Promise<void> {
  await context.route('**/v1/config', async (route) => {
    const response = await route.fetch().catch((error: unknown) => {
      if (error instanceof Error && ENDED.some((said) => error.message.includes(said))) return null;
      throw error;
    });
    if (response === null) return;
    // an answer that is no configuration (a refusal, an error page) passes as it is
    const body = (await response.json().catch(() => null)) as { features?: Record<string, boolean> } | null;
    if (!response.ok() || body === null || typeof body !== 'object') return route.fulfill({ response });
    const features = { ...body.features, [START_NET_FREE]: on(), [COORDINATOR_DEFAULT]: false };
    await route.fulfill({ response, json: { ...body, features } });
  });
}

/**
 * `browser` whose every new context reads the switch of the start page of net free as `on()` says
 * (`startNetFreeSwitch`): `newContext` and `newPage` (whose context closes with its page), so a context a spec or a
 * helper opens itself gets the switch as the fixtures' contexts do. Everything else is the browser's own.
 */
export function switchedBrowser(browser: Browser, on: () => boolean): Browser {
  const newContext = async (options?: BrowserContextOptions): Promise<BrowserContext> => {
    const context = await browser.newContext(options);
    await startNetFreeSwitch(context, on);
    return context;
  };
  const newPage = async (options?: BrowserContextOptions): Promise<Page> => {
    const context = await newContext(options);
    const page = await context.newPage();
    page.once('close', () => void context.close().catch(() => undefined));
    return page;
  };
  return new Proxy(browser, {
    get(target, property) {
      if (property === 'newContext') return newContext;
      if (property === 'newPage') return newPage;
      const value: unknown = Reflect.get(target, property, target);
      return typeof value === 'function' ? (value as (...args: unknown[]) => unknown).bind(target) : value;
    },
  });
}
