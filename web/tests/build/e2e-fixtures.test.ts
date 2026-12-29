// The Playwright fixtures that are plain functions: port selection, source path mapping, source maps, the hub test
// server's routing rules and the list of sources the merged coverage gate expects.
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { dirname, join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  isAppSource,
  isBrowserGated,
  isUnitBranched,
  sourcePath,
  uiUnitCoverage,
} from '../../e2e/fixtures/coverage-options.ts';
import { appSources, gateBranches, withSourceMaps } from '../../e2e/fixtures/coverage.ts';
import {
  directorOrigin,
  e2ePort,
  hubPython,
  LANE_VARIABLE,
  laneDirectorPort,
  laneOf,
  laneOrigin,
  lanePort,
  LANES,
  isAfterSuite,
  lanesOf,
  PORT,
  PROJECT_LANES,
  RELEASE_TRUST_VARIABLE,
  releaseTrustDir,
  VOLUME_LANES,
  volumeCache,
} from '../../e2e/fixtures/env.ts';
import { CACHE_ASSETS, CACHE_INDEX, SECURITY_HEADERS } from '../../e2e/fixtures/headers.ts';
import { spawn } from 'node:child_process';
import { handler, startHub, testConfig, waitForHealth } from '../../e2e/fixtures/server.ts';
import { START_NET_FREE as SUITE_SWITCH, startNetFreeSwitch, switchedBrowser } from '../../e2e/fixtures/switch.ts';
import { laneReady } from '../../e2e/fixtures/test.ts';
import { START_NET_FREE } from '../../src/core/work/features';
import { laneError } from '../../e2e/volume/completeness.ts';
import { WEB_DIR } from '../helpers';

const ORIGIN = 'http://localhost:8790';
/** Under a name without `test` in front: `vitest list` takes a call of such a function with a name for a test. */
const servedConfig = testConfig;

function dirs() {
  const base = join(WEB_DIR, 'node_modules', '.tmp');
  mkdirSync(base, { recursive: true });
  const root = mkdtempSync(join(base, 'server-'));
  const staticDir = join(root, 'static');
  const probeDir = join(root, 'probe');
  mkdirSync(join(staticDir, 'assets'), { recursive: true });
  mkdirSync(probeDir);
  writeFileSync(join(staticDir, 'index.html'), '<p>app</p>');
  writeFileSync(join(staticDir, 'assets', 'a.js'), 'js');
  writeFileSync(join(staticDir, 'assets', 'a.js.map'), '{"version":3}');
  writeFileSync(join(probeDir, 'index.html'), '<p>probe</p>');
  return { staticDir, probeDir };
}

function get(path: string) {
  const { staticDir, probeDir } = dirs();
  const serve = handler({ port: 8790, origin: ORIGIN, staticDir, probeDir, rootKey: 'K' });
  const result = { status: 0, headers: {} as Record<string, string>, body: '' };
  const res = {
    writeHead(status: number, headers: Record<string, string>) {
      result.status = status;
      result.headers = headers;
    },
    end(body: string | Buffer) {
      result.body = String(body);
    },
  } as unknown as ServerResponse;
  serve({ url: path } as IncomingMessage, res);
  return result;
}

/** The titles of the tests and groups of a Playwright file, in whatever form and quotes its calls spell them. */
function titlesOf(source: string): string[] {
  return [...source.matchAll(/^ *test(?:\.\w+)*\(\s*(['"`])(.+?)\1/gm)].map(([, , title]) => title!);
}

describe('e2e environment', () => {
  it('uses WP_PORT_BASE+2, else WEB_E2E_PORT, else 8790', () => {
    expect(e2ePort({ WP_PORT_BASE: '20260' })).toBe(20262);
    expect(e2ePort({ WEB_E2E_PORT: '9000' })).toBe(9000);
    expect(e2ePort({})).toBe(8790);
  });

  it('gives every lane its own hub and device double above the performance servers', () => {
    expect(LANES[0]).toBe('main');
    expect(lanePort('main', 100)).toBe(100);
    expect(laneDirectorPort('main', 100)).toBe(102);
    const ports = LANES.slice(1).flatMap((lane) => [lanePort(lane, 100), laneDirectorPort(lane, 100)]);
    expect(ports[0]).toBe(106);
    expect(new Set(ports).size).toBe(ports.length);
    // the work package range ends at WP_PORT_BASE+19 = PORT+17
    expect(Math.max(...ports)).toBeLessThanOrEqual(117);
    expect(() => lanePort('nowhere')).toThrow(/unknown lane/);
    expect(laneOrigin('volume')).toBe(`http://localhost:${lanePort('volume')}`);
    expect(laneOf('volume-mobile')).toBe('volume-mobile');
    expect(laneOf('desktop')).toBe('main');
    expect(directorOrigin({})).toBe(`http://127.0.0.1:${PORT + 2}`);
    expect(directorOrigin({ [LANE_VARIABLE]: 'volume' })).toBe(`http://127.0.0.1:${lanePort('volume') + 1}`);
  });

  it("finds a lane's own temporary trust directory of the release gate, and none for another lane", () => {
    const env = { [RELEASE_TRUST_VARIABLE]: JSON.stringify({ main: '/tmp/release-trust-main-x' }) };
    expect(releaseTrustDir('main', env)).toBe('/tmp/release-trust-main-x');
    expect(() => releaseTrustDir('devices', env)).toThrow(/no release trust directory for the lane devices/);
    expect(() => releaseTrustDir('main', {})).toThrow(/no release trust directory/);
  });

  it('keeps the volume data set in WEB_E2E_VOLUME_CACHE, else below node_modules', () => {
    expect(volumeCache({ WEB_E2E_VOLUME_CACHE: '/cache' })).toBe('/cache');
    expect(volumeCache({})).toBe(join(WEB_DIR, 'node_modules', '.cache', 'volume-data'));
    expect(VOLUME_LANES.every((lane) => LANES.includes(lane))).toBe(true);
  });

  it('names only projects of the Playwright configuration as lanes', async () => {
    const { default: config } = await import('../../playwright.config.ts');
    const names = (config.projects ?? []).map((project) => project.name);
    for (const project of Object.keys(PROJECT_LANES)) expect(names).toContain(project);
    // every project with the device double that is not in the main lane runs one test at a time
    for (const project of config.projects ?? [])
      if (laneOf(project.name!) !== 'main') expect(project.workers, project.name).toBe(1);
  });

  it('waits for a lane until it answers, reports a lane that failed to start, gives up in time', async () => {
    const answers = [false, false, true];
    await laneReady('vitest-lane', { intervalMs: 1, fetchHealth: async () => answers.shift() ?? false });
    expect(answers).toEqual([]);
    await expect(
      laneReady('vitest-lane', { timeoutMs: 5, intervalMs: 1, fetchHealth: async () => false }),
    ).rejects.toThrow(/did not answer in time/);
    const failure = laneError(WEB_DIR, 'vitest-lane');
    mkdirSync(dirname(failure), { recursive: true });
    writeFileSync(failure, 'exited with 1');
    try {
      await expect(laneReady('vitest-lane', { fetchHealth: async () => true })).rejects.toThrow(
        'lane vitest-lane did not start: exited with 1',
      );
    } finally {
      rmSync(failure);
    }
  });

  it('gives every spec of a lane the automatic lane fixture', () => {
    // a spec must take `test` from the suite's fixtures (they wait for the lane), never from Playwright itself
    for (const dir of ['devices', 'volume']) {
      for (const name of readdirSync(join(WEB_DIR, 'e2e', dir)).filter((file) => file.endsWith('.spec.ts'))) {
        const source = readFileSync(join(WEB_DIR, 'e2e', dir, name), 'utf8');
        expect(source, name).toMatch(/import \{[^}]*\btest\b[^}]*\} from '\.\.?\/(fixtures\/test|fixtures)\.ts'/);
      }
    }
  });

  it('starts the lanes of the selected projects only', () => {
    expect(lanesOf([])).toEqual(LANES);
    expect(lanesOf(['test', '--project', 'desktop'])).toEqual(['main']);
    expect(lanesOf(['--project', 'volume*'])).toEqual(LANES);
    expect(lanesOf(['--project=volume', '--project', 'volume-mobile', '--project'])).toEqual([
      'volume',
      'volume-mobile',
    ]);
    expect(lanesOf(['--project', 'Volume', 'devices', '--workers', '2', 'e2e/x.spec.ts'])).toEqual([
      'volume',
      'devices',
    ]);
    expect(lanesOf(['--project=devices', '--project=desktop'])).toEqual(['main', 'devices']);
    // the time to interactive depends on every other project: named alone it brings the whole suite, with
    // `--no-deps` only itself
    expect(lanesOf(['--project=performance-mobile'])).toEqual(LANES);
    expect(lanesOf(['--project', 'Performance', '--no-deps'])).toEqual(['main']);
    expect(lanesOf(['--project', 'performances'])).toEqual(['main']);
  });

  it('starts only the lanes whose projects hold a named spec file', async () => {
    const { default: config } = await import('../../playwright.config.ts');
    // the projects of the kind "playwright devices" (tests/platform/heavy-suites.json)
    const DEVICES = ['devices', 'attention-volume', 'mobile-devices', 'mobile-iphone-devices'];
    const lanes = (names: string[], ...rest: string[]) =>
      lanesOf(['node', 'playwright', 'test', ...names.map((name) => `--project=${name}`), ...rest], config.projects);
    // a file of the desktop alone, one that the phones run too, and the one with a lane of its own
    expect(lanes(DEVICES, 'e2e/devices/github.spec.ts')).toEqual(['devices']);
    expect(lanes(DEVICES, 'e2e/devices/github.spec.ts', 'e2e/devices/pulls.spec.ts:12')).toEqual([
      'mobile-devices',
      'mobile-iphone-devices',
      'devices',
    ]);
    expect(lanes(DEVICES, 'e2e/devices/attention-volume.spec.ts')).toEqual(['attention-volume']);
    // every other device file together: three hubs, which stay below the 100 connections of a default PostgreSQL
    const files = readdirSync(join(WEB_DIR, 'e2e', 'devices'))
      .filter((name) => name.endsWith('.spec.ts') && name !== 'attention-volume.spec.ts')
      .map((name) => `e2e/devices/${name}`);
    expect(lanes(DEVICES, ...files)).toHaveLength(3);
    // without a named project every project counts; the configuration Playwright hands over names the default pattern
    expect(lanes([], 'e2e/landing.spec.ts')).toEqual(['main']);
    expect(lanes([], 'e2e/volume/live.spec.ts')).toEqual(['volume']);
    const filled = [{ name: 'desktop', testMatch: '*.spec.ts', testIgnore: [/volume/] }];
    expect(lanesOf(['test', 'e2e/landing.spec.ts'], filled)).toEqual(['main']);
    expect(lanesOf(['test', 'e2e/volume/live.spec.ts'], filled)).toEqual([]);
    // a value that is no spec file leaves the files open: the lanes of the named projects
    expect(lanes(['devices', 'volume'], '--workers', '2', 'e2e/devices/github.spec.ts')).toEqual(['volume', 'devices']);
    expect(lanes([], 'e2e/devices')).toEqual(LANES);
    // ... and so does the value of an option, also one that looks like a spec file
    expect(lanes([], '-G', 'performance.spec.ts')).toEqual(LANES);
    expect(lanes([], '--grep-invert', 'landing.spec.ts')).toEqual(LANES);
    expect(lanes(['devices'], '-G', 'attention-volume.spec.ts')).toEqual(['devices']);
    expect(lanes(['volume-mobile'], '-G', 'volume/live.spec.ts')).toEqual(['volume-mobile']);
    expect(lanes([], '--headed', '--retries=1', 'e2e/landing.spec.ts')).toEqual(['main']);
    // a project without a name has the hub of the main lane
    expect(lanesOf(['test', 'e2e/landing.spec.ts'], [{}])).toEqual(['main']);
    // the projects before the time to interactive run whole, whatever file is named
    expect(lanes(['performance'], 'e2e/performance.spec.ts')).toEqual(LANES);
    expect(lanes([], 'e2e/performance.spec.ts')).toEqual(LANES);
    expect(lanes(['perf*'], 'e2e/performance.spec.ts')).toEqual(LANES);
    expect(lanes(['performance'], '--no-deps', 'e2e/performance.spec.ts')).toEqual(['main']);
    expect(lanes([], '--no-deps', 'e2e/performance.spec.ts')).toEqual(['main']);
  });

  it('names exactly the projects that depend on others as running after the suite', async () => {
    const { default: config } = await import('../../playwright.config.ts');
    for (const project of config.projects ?? [])
      expect(isAfterSuite(project.name!), project.name).toBe((project.dependencies ?? []).length > 0);
  });

  it('leaves exactly the scaling checks of the volume specs to the desktop', async () => {
    const { default: config } = await import('../../playwright.config.ts');
    const inverted = (name: string) => (config.projects ?? []).find((project) => project.name === name)!.grepInvert;
    expect(inverted('volume')).toBeUndefined();
    const phone = inverted('volume-mobile') as RegExp;
    const left = readdirSync(join(WEB_DIR, 'e2e', 'volume'))
      .filter((file) => file.endsWith('.spec.ts'))
      .flatMap((file) =>
        titlesOf(readFileSync(join(WEB_DIR, 'e2e', 'volume', file), 'utf8'))
          // Playwright matches the project, the file and the title, joined by spaces
          .filter((title) => phone.test(`volume-mobile volume/${file} ${title}`)),
      );
    expect(left).toEqual(['scale:chat.1000', 'scale:chat']);
  });

  it('reads the titles of the volume specs in every form of a test', () => {
    const calls = ["('scale:a', f)", '("scale:b", f)', '(`scale:c`, f)', ".only('scale:d', f)", '.fixme("scale:e", f)'];
    const groups = [".describe('scale:f', f)", '.describe.serial(\n  "scale:g", f)', ".skip(phone, 'no title')"];
    const source = [...calls, ...groups].map((call) => `  test${call};\n`).join('');
    expect(titlesOf(source)).toEqual(['a', 'b', 'c', 'd', 'e', 'f', 'g'].map((name) => `scale:${name}`));
  });

  it('picks the Python of the hub', () => {
    expect(hubPython({ WEB_E2E_PYTHON: '/opt/py' })).toBe('/opt/py');
    expect(hubPython({}, join(WEB_DIR, 'package.json'))).toBe(join(WEB_DIR, 'package.json'));
    expect(hubPython({}, join(WEB_DIR, 'missing'))).toBe('python3');
  });

  it('stops waiting when the hub process exits or never answers', async () => {
    const quick = spawn(process.execPath, ['-e', 'process.exit(3)']);
    await new Promise((resolve) => quick.once('exit', resolve));
    await expect(waitForHealth('http://127.0.0.1:9/v1/health', quick)).rejects.toThrow('exited with 3');
    const slow = spawn(process.execPath, ['-e', 'setTimeout(() => {}, 5000)']);
    await expect(waitForHealth('http://127.0.0.1:9/v1/health', slow, 300)).rejects.toThrow('not healthy');
    slow.kill();
    await expect(
      startHub({ python: process.execPath, script: '-e', port: 9, rootKey: 'process.exit(4)' }),
    ).rejects.toThrow();
  });

  it('hands a volume lane its start deadline, so it stops waiting for the other lane in time', async () => {
    const base = join(WEB_DIR, 'node_modules', '.tmp');
    mkdirSync(base, { recursive: true });
    const dir = mkdtempSync(join(base, 'hub-args-'));
    try {
      const script = join(dir, 'hub.cjs');
      const seen = join(dir, 'argv.json');
      writeFileSync(
        script,
        `require('node:fs').writeFileSync(${JSON.stringify(seen)}, JSON.stringify(process.argv.slice(2))); process.exit(5);`,
      );
      const run = (options: { volumeCache?: string; readyTimeoutMs?: number; releaseTrustFixtureDir?: string }) =>
        startHub({ python: process.execPath, script, port: 9, rootKey: 'k', ...options });
      // a lane's own temporary trust directory of the release gate goes to the launcher as its fixture option
      await expect(run({ releaseTrustFixtureDir: '/tmp/release-trust-main-x' })).rejects.toThrow('exited with 5');
      expect(JSON.parse(readFileSync(seen, 'utf8'))).toEqual([
        '--port',
        '9',
        '--root-key',
        'k',
        '--release-trust-fixture-dir',
        '/tmp/release-trust-main-x',
      ]);
      await expect(run({ volumeCache: '/cache', readyTimeoutMs: 1_500_000 })).rejects.toThrow('exited with 5');
      expect(JSON.parse(readFileSync(seen, 'utf8'))).toEqual([
        '--port',
        '9',
        '--root-key',
        'k',
        '--volume-cache',
        '/cache',
        '--ready-within',
        '1500',
      ]);
      // without the cache there is no other lane to wait for, without a wait no deadline
      await expect(run({ readyTimeoutMs: 1_500_000 })).rejects.toThrow('exited with 5');
      expect(JSON.parse(readFileSync(seen, 'utf8'))).toEqual(['--port', '9', '--root-key', 'k']);
      await expect(run({ volumeCache: '/cache' })).rejects.toThrow('exited with 5');
      expect(JSON.parse(readFileSync(seen, 'utf8'))).toEqual([
        '--port',
        '9',
        '--root-key',
        'k',
        '--volume-cache',
        '/cache',
      ]);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('maps every spelling of an app source', () => {
    expect(sourcePath('../../../../web/src/main.tsx')).toBe('src/main.tsx');
    expect(sourcePath('localhost-1/assets/src/ui/x.tsx')).toBe('src/ui/x.tsx');
    expect(sourcePath('src\\core\\a.ts')).toBe('src/core/a.ts');
    expect(sourcePath('node_modules/react/index.js')).toBe('node_modules/react/index.js');
    expect(isAppSource('src/a.ts')).toBe(true);
    expect(isAppSource('src/vite-env.d.ts')).toBe(false);
    expect(isAppSource('src/a.json')).toBe(false);
    // the core is gated by Vitest alone; the browser data covers the rest of src/
    expect(isBrowserGated('src/ui/a.tsx')).toBe(true);
    expect(isBrowserGated('src/core/a.ts')).toBe(false);
    expect(isBrowserGated('src/a.json')).toBe(false);
    // the branches of src/ui count from Vitest alone (decision WEB-03 18d)
    expect(isUnitBranched('src/ui/a.tsx')).toBe(true);
    expect(isUnitBranched('src/main.tsx')).toBe(false);
    expect(isUnitBranched('src/core/a.ts')).toBe(false);
    expect(isUnitBranched('src/ui/a.json')).toBe(false);
    expect(uiUnitCoverage.sourceFilter).toBeTypeOf('function');
    const filter = uiUnitCoverage.sourceFilter as (path: string) => boolean;
    expect(filter('../web/src/ui/a.tsx')).toBe(true);
    expect(filter('../web/src/main.tsx')).toBe(false);
  });

  it('counts the branches of src/ui from Vitest and of every other file from the merge', () => {
    const file = (sourcePath: string, covered: number, total: number) => ({
      sourcePath,
      summary: { branches: { covered, total } },
    });
    // the merge has extra, uncovered branch ranges in src/ui (the bundler's reprint); Vitest covers every one it has
    const merged = [file('src/ui/a.tsx', 10, 12), file('src/main.tsx', 3, 4)];
    const unit = [file('src/ui/a.tsx', 10, 10), file('src/main.tsx', 0, 9)];
    expect(gateBranches(merged, unit)).toEqual({ covered: 13, total: 14 });
    expect(gateBranches([], [])).toEqual({ covered: 0, total: 0 });
  });

  it('lists the app sources the gate expects', () => {
    expect(appSources()).toEqual(expect.arrayContaining(['src/main.tsx', 'src/core/registry.ts']));
    expect(appSources()).not.toContain('src/vite-env.d.ts');
  });

  it('attaches hidden source maps to bundle entries only', () => {
    const { staticDir } = dirs();
    const entries = withSourceMaps(
      [{ url: `${ORIGIN}/assets/a.js` }, { url: `${ORIGIN}/assets/b.js` }, { url: `${ORIGIN}/probe/p.js` }],
      staticDir,
    );
    expect(entries).toEqual([
      { url: `${ORIGIN}/assets/a.js`, sourceMap: { version: 3 } },
      { url: `${ORIGIN}/assets/b.js` },
      { url: `${ORIGIN}/probe/p.js` },
    ]);
  });
});

/** A route of `/v1/config` as Playwright hands it to `startNetFreeSwitch`, answered by `answer`. */
function configRoute(answer: { ok: boolean; json: () => Promise<unknown> }) {
  const fulfilled: Record<string, unknown>[] = [];
  const response = { ok: () => answer.ok, json: answer.json };
  return {
    fulfilled,
    response,
    route: {
      fetch: async () => response,
      fulfill: async (options: Record<string, unknown>) => fulfilled.push(options),
    },
  };
}

/** A context that keeps its routes, newest first as Playwright runs them. */
function fakeContext() {
  const routes: { pattern: string; handler: (route: unknown) => Promise<unknown> }[] = [];
  const closed: boolean[] = [];
  const pageListeners: Record<string, () => void> = {};
  const page = { once: (event: string, listener: () => void) => (pageListeners[event] = listener) };
  return {
    routes,
    closed,
    pageListeners,
    context: {
      route: async (pattern: string, handler: (route: unknown) => Promise<unknown>) => {
        routes.unshift({ pattern, handler });
      },
      newPage: async () => page,
      close: async () => void closed.push(true),
    },
  };
}

/** What the newest route of `context` answers for a hub configuration with every feature on. */
async function configOf(routes: ReturnType<typeof fakeContext>['routes']) {
  const config = configRoute({
    ok: true,
    json: async () => ({ rp_id: 'x', features: { [START_NET_FREE]: true, a: true } }),
  });
  await routes[0]!.handler(config.route);
  return (config.fulfilled[0]!.json as { features: Record<string, boolean> }).features;
}

describe('the switch of the start page of net free in the Playwright suites', () => {
  it('names the switch of the client', () => {
    expect(SUITE_SWITCH).toBe(START_NET_FREE);
  });

  it('answers the configuration with the hub answer and the switch as `on()` says at each read', async () => {
    const { context, routes } = fakeContext();
    let on = false;
    await startNetFreeSwitch(context as never, () => on);
    expect(routes.map((route) => route.pattern)).toEqual(['**/v1/config']);
    expect(await configOf(routes)).toEqual({ [START_NET_FREE]: false, a: true });
    on = true;
    expect(await configOf(routes)).toEqual({ [START_NET_FREE]: true, a: true });
    // an answer that is no configuration passes as it is
    for (const answer of [
      { ok: false, json: async () => ({ error: 'unavailable' }) },
      { ok: true, json: async () => Promise.reject(new Error('no JSON')) },
      { ok: true, json: async () => null },
      { ok: true, json: async () => 'text' },
    ]) {
      const refused = configRoute(answer);
      await routes[0]!.handler(refused.route);
      expect(refused.fulfilled).toEqual([{ response: refused.response }]);
    }
    // a configuration without features gets the switch alone
    const bare = configRoute({ ok: true, json: async () => ({ rp_id: 'x' }) });
    await routes[0]!.handler(bare.route);
    expect(bare.fulfilled[0]!.json).toEqual({ rp_id: 'x', features: { [START_NET_FREE]: true } });
  });

  it('drops a read that the end of the test or a closed context cut off, and reports every other failure', async () => {
    const { context, routes } = fakeContext();
    await startNetFreeSwitch(context as never, () => false);
    const failing = (message: string) => {
      const fulfilled: unknown[] = [];
      return {
        fulfilled,
        route: {
          fetch: async () => Promise.reject(new Error(message)),
          fulfill: async (options: unknown) => fulfilled.push(options),
        },
      };
    };
    for (const message of [
      'route.fetch: Test ended.',
      'route.fetch: Request context disposed.',
      'route.fetch: Target page, context or browser has been closed',
    ]) {
      const cut = failing(message);
      await expect(routes[0]!.handler(cut.route)).resolves.toBeUndefined();
      expect(cut.fulfilled).toEqual([]);
    }
    const broken = failing('route.fetch: net::ERR_CONNECTION_REFUSED');
    await expect(routes[0]!.handler(broken.route)).rejects.toThrow('ERR_CONNECTION_REFUSED');
    await expect(routes[0]!.handler({ fetch: async () => Promise.reject('no error') })).rejects.toBe('no error');
  });

  it('gives every context and page of a switched browser the switch, and keeps the rest of the browser', async () => {
    const made: ReturnType<typeof fakeContext>[] = [];
    const options: unknown[] = [];
    const browser = {
      name: 'chromium',
      newContext: async (given?: unknown) => {
        options.push(given);
        const fake = fakeContext();
        made.push(fake);
        return fake.context;
      },
      version() {
        return `${this.name} 1`;
      },
    };
    let on = false;
    const switched = switchedBrowser(browser as never, () => on);
    await switched.newContext({ locale: 'de-CH' });
    expect(options).toEqual([{ locale: 'de-CH' }]);
    expect(await configOf(made[0]!.routes)).toMatchObject({ [START_NET_FREE]: false });
    on = true;
    expect(await configOf(made[0]!.routes)).toMatchObject({ [START_NET_FREE]: true });
    // a page of its own context, which closes with the page
    await switched.newPage();
    expect(made).toHaveLength(2);
    expect(await configOf(made[1]!.routes)).toMatchObject({ [START_NET_FREE]: true });
    expect(made[1]!.closed).toEqual([]);
    made[1]!.pageListeners.close!();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(made[1]!.closed).toEqual([true]);
    // everything else is the browser's own, bound to it
    expect(switched.version()).toBe('chromium 1');
    expect((switched as unknown as { name: string }).name).toBe('chromium');
  });

  it('reads the switch off unless a spec sets it, in every browser of both suites', () => {
    const fixtures = readFileSync(join(WEB_DIR, 'e2e', 'fixtures', 'test.ts'), 'utf8');
    // the option's default and the worker's browser, which reads the running test's value
    expect(fixtures).toContain('startNetFree: [false, { option: true }],');
    expect(fixtures).toContain('use(switchedBrowser(browser, () => startNetFreeNow.on))');
    expect(fixtures).toMatch(/startNetFreeNow\.on = startNetFree;\n\s+await use\(\);\n\s+startNetFreeNow\.on = false;/);
    // a file that takes a browser or a `test` from Playwright itself (not from the suites' fixtures, whose browser is
    // switched) sets the switch itself; the time to interactive reads its own server's configuration, which has no
    // features (`testConfig`), and a run against a running system shows that system as it is
    expect(servedConfig(ORIGIN, 'K')).not.toHaveProperty('features');
    const own = /import \{[^}]*\b(test|chromium|firefox|webkit)\b[^}]*\} from '@playwright\/test'/;
    const roots = [join(WEB_DIR, 'e2e'), join(WEB_DIR, '..', 'e2e', 'platform')];
    const files = roots.flatMap((root) =>
      readdirSync(root, { recursive: true, encoding: 'utf8' })
        .filter((name) => name.endsWith('.ts') && !name.includes('node_modules'))
        .map((name) => join(root, name)),
    );
    // ... and opens a browser or a context with it (`test.fail` or `test.info` alone opens none)
    const opens = /\b(browser|chromium|firefox|webkit)\.\w+\(/;
    const direct = files.filter((file) => {
      const source = readFileSync(file, 'utf8');
      return own.test(source) && opens.test(source);
    });
    expect(direct.map((file) => file.slice(join(WEB_DIR, '..').length + 1)).sort()).toEqual([
      'web/e2e/fixtures/environment-guard.ts',
      'web/e2e/fixtures/test.ts',
      'web/e2e/helpers/community.ts',
      'web/e2e/performance.spec.ts',
      'web/e2e/stay-signed-in.spec.ts',
      'web/e2e/volume/fixtures.ts',
    ]);
    for (const file of direct.filter((name) => !/(performance\.spec|environment-guard)\.ts$/.test(name)))
      expect(readFileSync(file, 'utf8'), file).toMatch(/\b(startNetFreeSwitch|switchedBrowser)\(/);
    // the platform suite takes its `test` from its fixtures, which extend the web fixtures
    expect(readFileSync(join(roots[1]!, 'fixtures', 'test.ts'), 'utf8')).toContain(
      "import { test as web, expect } from '../../../web/e2e/fixtures/test.ts';",
    );
    for (const file of files.filter((name) => name.startsWith(roots[1]!) && name.endsWith('.spec.ts')))
      expect(readFileSync(file, 'utf8'), file).toMatch(/import \{[^}]*\btest\b[^}]*\} from '\.\.\/fixtures\/test\.ts'/);
  });
});

describe('hub test server', () => {
  it('serves the configuration for its origin', () => {
    const response = get('/v1/config');
    expect(response.headers).toMatchObject({ ...SECURITY_HEADERS, 'Content-Type': 'application/json' });
    expect(JSON.parse(response.body)).toEqual(servedConfig(ORIGIN, 'K'));
    expect(servedConfig(ORIGIN, 'K').rp_id).toBe('localhost');
  });

  it.each([
    ['/v1/health', 200, '{"ok":true}', CACHE_INDEX],
    ['/v1/other', 404, '{"error":"not_found"}', CACHE_INDEX],
    ['/', 200, '<p>app</p>', CACHE_INDEX],
    ['/o/x/t/y', 200, '<p>app</p>', CACHE_INDEX],
    ['/assets/a.js', 200, 'js', CACHE_ASSETS],
    ['/assets/missing.js', 404, 'not found', CACHE_INDEX],
    ['/assets/../../index.html', 200, '<p>app</p>', CACHE_INDEX],
    ['/probe/', 200, '<p>probe</p>', CACHE_INDEX],
  ])('%s → %i', (path, status, body, cache) => {
    const response = get(path);
    expect([response.status, response.body, response.headers['Cache-Control']]).toEqual([status, body, cache]);
    expect(response.headers['Content-Security-Policy']).toBe(SECURITY_HEADERS['Content-Security-Policy']);
  });
});
