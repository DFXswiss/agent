// Playwright fixtures for every web spec (and for SCN-00):
// - V8 coverage of every page, added to the monocart cache with the build's source maps;
// - a CSP listener: every `securitypolicyviolation` of any page fails the test (06-web.md section 10.2);
// - the lane of the worker's project (`lane`): the helpers call that lane's device double;
// - "Stay signed in" (rule E-40) off unless a spec asks for the default (`staySignedIn`);
// - the start page of net free (ADR-1189) off unless a spec asks for it (`startNetFree`), in every context the spec's
//   browser opens: the default `context`, the `newContext` fixture and `browser.newContext` / `browser.newPage` of
//   the `browser` fixture, also in a helper the spec hands its `browser` to (`switchedBrowser` of `switch.ts`); the
//   platform E2E suite (`e2e/platform/fixtures/test.ts`) extends these fixtures and so has the same switch; the same
//   route reads the chosen default `coordinator` off (`COORDINATOR_DEFAULT` of `switch.ts`, ADR-1417), so no task a
//   spec creates gets the mode by the timing of the hub's catalogue.
// The first two apply to the default `context` and to every context created with the `newContext` fixture; specs that
// need more contexts (other locales, several users) use `newContext` instead of `browser.newContext`.
import { test as base, expect, type BrowserContext, type BrowserContextOptions, type Page } from '@playwright/test';
import { CoverageReport } from 'monocart-coverage-reports';
import { e2eCoverage } from './coverage-options.ts';
import { startNetFreeSwitch, switchedBrowser } from './switch.ts';

export { startNetFreeSwitch, switchedBrowser };
import { withSourceMaps } from './coverage.ts';
import { existsSync, readFileSync } from 'node:fs';
import { laneError } from '../volume/completeness.ts';
import { directorOrigin, LANE_VARIABLE, laneOf, laneOrigin, WEB_DIR } from './env.ts';

export interface CspViolation {
  readonly page: string;
  readonly directive: string;
  readonly blocked: string;
  readonly sample: string;
}

export const CSP_BINDING = '__agentCspViolation';

const listener = `document.addEventListener('securitypolicyviolation', (e) => {
  window['${CSP_BINDING}']({ page: location.href, directive: e.effectiveDirective, blocked: e.blockedURI, sample: e.sample });
});`;

/** Adds the CSP listener and page coverage to `context`; the returned function stores the coverage. */
async function instrument(context: BrowserContext, violations: CspViolation[]): Promise<() => Promise<void>> {
  await context.exposeBinding(CSP_BINDING, (_source, violation: CspViolation) => {
    violations.push(violation);
  });
  await context.addInitScript({ content: listener });
  const started: Promise<Page>[] = [];
  const track = (page: Page) =>
    started.push(page.coverage.startJSCoverage({ resetOnNavigation: false }).then(() => page));
  context.pages().forEach(track);
  context.on('page', track);
  return async () => {
    const report = new CoverageReport(e2eCoverage);
    for (const page of await Promise.all(started)) {
      if (!page.isClosed()) await report.add(withSourceMaps(await page.coverage.stopJSCoverage()));
    }
  };
}

interface Fixtures {
  cspViolations: CspViolation[];
  newContext: (options?: BrowserContextOptions) => Promise<BrowserContext>;
  /**
   * "Stay signed in" (rule E-40) as the product's default (on). Off for every spec unless it sets
   * `test.use({ staySignedIn: true })`: the specs written before E-40 rely on a reload asking for the passkey, so their
   * browsers carry the user's choice "off" (the same `localStorage` entry the sign-in page writes).
   */
  staySignedIn: boolean;
  /**
   * The start page of net free (ADR-1189). Off for every spec unless it sets `test.use({ startNetFree: true })`: the
   * specs written before it read the start page of before – the situation view and its composer, where many of them
   * send their first prompt (`helpers/tasks.ts`, `e2e/platform/fixtures/platform.ts`) –, so their browsers read the
   * hub's configuration with the switch off (`startNetFreeSwitch`), as `staySignedIn` keeps the choice of before.
   */
  startNetFree: boolean;
  /** Hands the test's `startNetFree` to the worker's `browser` (`switchedBrowser`) while the test runs (automatic). */
  startNetFreeOfTest: void;
}

interface WorkerFixtures {
  lane: string;
  /** The switch the contexts of the worker's `browser` read: the running test's `startNetFree`, else off. */
  startNetFreeNow: { on: boolean };
}

/** The browser's choice "Stay signed in: off" (`core/account/prefs.ts`, no switch on the page), set before the app starts. */
const STAY_OFF = `try { localStorage.setItem('agent-platform.stay-signed-in', 'off'); } catch {}`;

/** "Stay signed in" off in a context a spec opens itself (`browser.newContext`), as the fixtures do for theirs. */
export async function stayOff(context: BrowserContext): Promise<void> {
  await context.addInitScript({ content: STAY_OFF });
}

/**
 * Waits until the lane's device double answers (`fetchHealth`, default: `GET /health`): the global setup starts a
 * volume lane in the background, because it may wait for the other volume lane's seed (decisions/HOT-21.md); a lane
 * that failed to start is reported at once (`laneError`); after `timeoutMs` the wait fails.
 */
export async function laneReady(
  lane: string,
  options: { timeoutMs?: number; intervalMs?: number; fetchHealth?: () => Promise<boolean> } = {},
): Promise<void> {
  const failure = laneError(WEB_DIR, lane);
  // Both the device double and the lane's hub: a volume lane restores its data set before its hub starts, so the double
  // can answer while the hub still refuses connections (a test without a signed-in user went there first).
  const answers = (url: string) =>
    fetch(url).then(
      (response) => response.ok,
      () => false,
    );
  const health =
    options.fetchHealth ??
    (async () => (await answers(`${directorOrigin()}/health`)) && (await answers(`${laneOrigin(lane)}/v1/health`)));
  const deadline = Date.now() + (options.timeoutMs ?? 25 * 60_000);
  for (;;) {
    if (existsSync(failure)) throw new Error(`lane ${lane} did not start: ${readFileSync(failure, 'utf8')}`);
    if (await health()) return;
    if (Date.now() > deadline) throw new Error(`lane ${lane} did not answer in time`);
    await new Promise((resolve) => setTimeout(resolve, options.intervalMs ?? 1000));
  }
}

/** Enters the lane of the worker's project (`fixtures/env.ts`, read by `directorOrigin()` in every helper) and waits
 *  until the lane answers - for every project of a lane, whatever fixtures its tests use (`lane`, automatic). */
export async function enterLane(project: string): Promise<string> {
  const lane = laneOf(project);
  process.env[LANE_VARIABLE] = lane;
  await laneReady(lane);
  return lane;
}

export const test = base.extend<Fixtures, WorkerFixtures>({
  // entered before any test or `beforeAll` of the worker (`browserName` only gives the required destructuring pattern)
  lane: [
    async ({ browserName: _browserName }, use, info) => {
      // a platform E2E run (e2e/platform, `E2E_CONTROL_URL`) brings one hub of its own and no lanes of this suite
      await use(process.env.E2E_CONTROL_URL ? 'platform' : await enterLane(info.project.name));
    },
    { scope: 'worker', auto: true, timeout: 26 * 60_000 },
  ],
  // Playwright needs a destructuring pattern; `baseURL` is an unused built-in fixture.
  cspViolations: async ({ baseURL: _baseURL }, use) => {
    const violations: CspViolation[] = [];
    await use(violations);
    expect(violations, 'Content-Security-Policy violations').toEqual([]);
  },
  staySignedIn: [false, { option: true }],
  startNetFree: [false, { option: true }],
  // `browserName` only gives the required destructuring pattern
  startNetFreeNow: [async ({ browserName: _browserName }, use) => use({ on: false }), { scope: 'worker' }],
  // every context of the worker's browser reads the switch of the running test, off outside a test (`beforeAll`)
  browser: [
    async ({ browser, startNetFreeNow }, use) => use(switchedBrowser(browser, () => startNetFreeNow.on)),
    { scope: 'worker' },
  ],
  startNetFreeOfTest: [
    async ({ startNetFree, startNetFreeNow }, use) => {
      startNetFreeNow.on = startNetFree;
      await use();
      startNetFreeNow.on = false;
    },
    { auto: true },
  ],
  context: async ({ context, cspViolations, staySignedIn, startNetFree }, use) => {
    const finish = await instrument(context, cspViolations);
    if (!staySignedIn) await stayOff(context);
    // the default context comes from the switched `browser`; set here too for Playwright's reused context
    // (`reuseContext`), which does not
    await startNetFreeSwitch(context, () => startNetFree);
    await use(context);
    await finish();
  },
  newContext: async ({ browser, cspViolations, staySignedIn }, use) => {
    const opened: [BrowserContext, () => Promise<void>][] = [];
    await use(async (options) => {
      // the switched `browser`: the context reads the test's `startNetFree`
      const context = await browser.newContext(options);
      opened.push([context, await instrument(context, cspViolations)]);
      if (!staySignedIn) await stayOff(context);
      return context;
    });
    for (const [context, finish] of opened) {
      await finish();
      await context.close();
    }
  },
});

export { expect };
