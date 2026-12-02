// `npm run local` as a whole (local/start.ts): options, the state directory outside the repository, the banner, the
// hub configuration read through the upstream, and the start/stop sequence with a fake hub, a fake build and a fake
// Chrome. No real hub, DNS server or browser is used.
import { spawnSync, type ChildProcess } from 'node:child_process';
import { EventEmitter } from 'node:events';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HUB_HOST } from '../../local/cert.ts';
import { HUB_ORIGIN, watchBuild, type Watcher, type WatchOptions } from '../../local/build.ts';
import { findChrome } from '../../local/chrome.ts';
import {
  banner,
  DEFAULT_PORT,
  defaultDeps,
  hubJson,
  hubUpstream,
  main,
  parseArgs,
  PUBLIC_DNS,
  DNS_TIMEOUT_MS,
  run,
  stateDir,
  USAGE,
  type Deps,
} from '../../local/start.ts';
import { WEB_DIR } from '../helpers';
import { scratch, startFakeHub, testCertificate, type FakeHub } from './local-helpers';

const KEY = 'A'.repeat(43);

describe('options and texts', () => {
  it('parses the port and --no-open and refuses anything else', () => {
    expect(parseArgs([])).toEqual({ port: DEFAULT_PORT, open: true });
    expect(parseArgs(['--port', '9443', '--no-open'])).toEqual({ port: 9443, open: false });
    for (const argv of [['--port'], ['--port', 'x'], ['--port', '70000'], ['--open'], ['extra']]) {
      expect(() => parseArgs(argv), argv.join(' ')).toThrow(USAGE);
    }
  });

  it('keeps its state outside the repository, in the home directory unless AGENT_LOCAL_HOME names another', () => {
    expect(stateDir({}, '/home/dev')).toBe('/home/dev/.agent-dfx-swiss-local');
    expect(stateDir({ AGENT_LOCAL_HOME: '/tmp/x' }, '/home/dev')).toBe('/tmp/x');
    expect(stateDir({})).toBe(join(homedir(), '.agent-dfx-swiss-local'));
  });

  it('says clearly that the window shows the local frontend against the production hub', () => {
    expect(banner(8443, '/tmp/state', '/opt/chrome').split('\n')).toEqual([
      '',
      '  ================================================================',
      `  LOCAL web client  ->  PRODUCTION hub ${HUB_ORIGIN}`,
      '  ================================================================',
      '  The Chrome window (own profile /tmp/state/chrome-profile) shows the',
      '  frontend of THIS working copy. Every action in it is a real action on',
      '  the production hub.',
      `  Local server: https://127.0.0.1:8443 (reached as ${HUB_ORIGIN} only in that window)`,
      '  Stop: Ctrl+C',
      '',
    ]);
    expect(banner(1, '/tmp/state', null)).toContain(
      '  No Chrome window was opened (--no-open, or no Chrome found: CHROME_PATH names one).',
    );
  });
});

describe('hub access', () => {
  let hub: FakeHub | null = null;
  afterEach(async () => {
    await hub?.close();
    hub = null;
  });

  it('reads JSON of the hub and refuses errors, broken JSON, untrusted certificates and no connection', async () => {
    hub = await startFakeHub((req, res) => {
      if (req.url === '/ok') return void res.end('{"a":1}');
      if (req.url === '/broken') return void res.end('{');
      res.writeHead(500);
      res.end();
    });
    expect(await hubJson(hub.upstream, '/ok')).toEqual({ a: 1 });
    expect(hub.seen[0]).toMatchObject({ url: '/ok', servername: HUB_HOST });
    await expect(hubJson(hub.upstream, '/fail')).rejects.toThrow('GET /fail: HTTP 500');
    await expect(hubJson(hub.upstream, '/broken')).rejects.toThrow(SyntaxError);
    const { ca: _ca, ...untrusted } = hub.upstream;
    await expect(hubJson(untrusted, '/ok')).rejects.toThrow();
    await hub.close();
    await expect(hubJson({ ...hub.upstream }, '/ok')).rejects.toThrow();
    hub = null;
  });

  it('resolves the hub through the public resolvers', async () => {
    const calls: unknown[] = [];
    const upstream = hubUpstream({
      setServers: (servers) => calls.push(servers),
      resolve4: async (host, options) => (calls.push(host, options), [{ address: '192.0.2.1', ttl: 30 }]),
    });
    expect([upstream.hostname, upstream.port, upstream.ca]).toEqual([HUB_HOST, 443, undefined]);
    const address = await new Promise((resolve) => upstream.lookup(HUB_HOST, {}, (_e, a) => resolve(a)));
    expect(address).toBe('192.0.2.1');
    expect(calls).toEqual([PUBLIC_DNS, HUB_HOST, { ttl: true }]);
    // one server and one try: a blocked resolver costs one timeout
    expect([PUBLIC_DNS, DNS_TIMEOUT_MS]).toEqual([['1.1.1.1'], 2000]);
  });
});

class FakeChrome extends EventEmitter {
  killed = false;
  kill() {
    this.killed = true;
    return true;
  }
}

interface Harness {
  deps: Deps;
  readonly logs: string[];
  readonly launches: [string, readonly string[]][];
  readonly chromes: FakeChrome[];
  readonly watchCalls: WatchOptions[];
  readonly closes: string[];
  signal: () => void;
}

function harness(hub: FakeHub, overrides: Partial<Deps> = {}, created = true): Harness {
  const logs: string[] = [];
  const launches: [string, readonly string[]][] = [];
  const chromes: FakeChrome[] = [];
  const watchCalls: WatchOptions[] = [];
  const closes: string[] = [];
  const state: Harness = {
    logs,
    launches,
    chromes,
    watchCalls,
    closes,
    signal: () => {},
    deps: {
      env: { AGENT_LOCAL_HOME: '/tmp/state' },
      platform: 'linux',
      upstream: hub.upstream,
      log: (text) => logs.push(text),
      certificate: () => ({ ...testCertificate(), created }),
      watch: async (options) => {
        watchCalls.push(options);
        const watcher: Watcher = { on: () => {}, close: () => void closes.push('watcher') };
        return watcher;
      },
      findChrome: () => '/opt/chrome',
      launch: (binary, args) => {
        launches.push([binary, args]);
        const chrome = new FakeChrome();
        chromes.push(chrome);
        return chrome as unknown as ChildProcess;
      },
      onSignal: (stop) => (state.signal = stop),
      ...overrides,
    },
  };
  return state;
}

describe('start and stop', () => {
  let hub: FakeHub | null = null;
  afterEach(async () => {
    await hub?.close();
    hub = null;
  });

  const configHub = () =>
    startFakeHub((_req, res) => res.end(JSON.stringify({ origin: HUB_ORIGIN, platform_root_key: KEY })));

  it('builds with the hub key, serves, opens Chrome once after the first build and stops with Ctrl+C', async () => {
    hub = await configHub();
    const h = harness(hub);
    const running = await main(['--port', '0'], h.deps);
    expect(running.port).toBeGreaterThan(0);
    expect(hub.seen.map((seen) => seen.url)).toEqual(['/v1/config']);
    const [options] = h.watchCalls;
    expect(options).toMatchObject({ outDir: '/tmp/state/build', rootKey: KEY, env: h.deps.env });
    expect(h.logs[0]).toBe('created the local certificate in /tmp/state/tls');
    expect(h.logs.at(-1)).toBe(banner(running.port, '/tmp/state', '/opt/chrome'));
    expect(h.launches).toEqual([]);
    options!.onBuilt();
    options!.onBuilt();
    options!.onError(new Error('syntax'));
    options!.onError('text');
    expect(h.launches).toEqual([
      [
        '/opt/chrome',
        [
          '--user-data-dir=/tmp/state/chrome-profile',
          `--host-resolver-rules=MAP ${HUB_HOST} 127.0.0.1:${running.port}`,
          `--ignore-certificate-errors-spki-list=${testCertificate().spki}`,
          '--disable-quic',
          '--no-proxy-server',
          '--no-first-run',
          '--no-default-browser-check',
          '--new-window',
          `${HUB_ORIGIN}/`,
        ],
      ],
    ]);
    expect(h.logs.filter((line) => line.startsWith('built '))).toHaveLength(2);
    expect(h.logs).toContain('build failed: syntax');
    expect(h.logs).toContain('build failed: text');
    h.signal();
    h.signal();
    await running.stopped;
    expect(h.chromes[0]!.killed).toBe(true);
    expect(h.closes).toEqual(['watcher']);
    options!.onBuilt();
    expect(h.launches).toHaveLength(1);
  });

  it('stops when the Chrome instance ends, and opens none with --no-open or without Chrome', async () => {
    hub = await configHub();
    const h = harness(hub, {}, false);
    const running = await main(['--port', '0'], h.deps);
    expect(h.logs[0]).toBe('reusing the local certificate');
    h.watchCalls[0]!.onBuilt();
    h.chromes[0]!.emit('exit', 0);
    expect(await running.stopped).toBeNull();
    expect(h.logs).toContain('the Chrome instance ended; stopping');

    // a CHROME_PATH that does not exist: the spawn fails, everything stops with the reason
    const missing = harness(hub, { findChrome: () => '/opt/no-chrome' });
    const fourth = await main(['--port', '0'], missing.deps);
    missing.watchCalls[0]!.onBuilt();
    missing.chromes[0]!.emit('error', new Error('spawn /opt/no-chrome ENOENT'));
    expect(await fourth.stopped).toBe('Chrome could not start (/opt/no-chrome): spawn /opt/no-chrome ENOENT');

    const find = vi.fn(() => '/opt/chrome');
    const closed = harness(hub, { findChrome: find });
    const second = await main(['--port', '0', '--no-open'], closed.deps);
    closed.watchCalls[0]!.onBuilt();
    expect([find.mock.calls.length, closed.launches.length]).toEqual([0, 0]);
    second.stop();
    await second.stopped;

    const none = harness(hub, { findChrome: () => null });
    const third = await main(['--port', '0'], none.deps);
    none.watchCalls[0]!.onBuilt();
    expect(none.launches).toEqual([]);
    expect(none.logs.some((line) => line.includes('No Chrome window was opened'))).toBe(true);
    third.stop();
    await third.stopped;
  });

  it('closes the build when Ctrl+C came while the first build started', async () => {
    hub = await configHub();
    const h = harness(hub);
    const closes: string[] = [];
    h.deps = {
      ...h.deps,
      watch: async () => {
        h.signal();
        return { on: () => {}, close: () => void closes.push('watcher') };
      },
    };
    const running = await main(['--port', '0'], h.deps);
    await running.stopped;
    expect(closes).toEqual(['watcher']);
  });

  it('refuses to start when the port is taken, the build cannot start or the hub is not the production hub', async () => {
    hub = await configHub();
    const first = harness(hub);
    const running = await main(['--port', '0'], first.deps);
    await expect(main(['--port', String(running.port)], harness(hub).deps)).rejects.toThrow('EADDRINUSE');
    running.stop();
    await running.stopped;

    const broken = harness(hub, { watch: () => Promise.reject(new Error('no vite')) });
    await expect(main(['--port', '0'], broken.deps)).rejects.toThrow('no vite');

    await hub.close();
    hub = await startFakeHub((_req, res) => res.end(JSON.stringify({ origin: 'https://example.org' })));
    await expect(main(['--port', '0'], harness(hub).deps)).rejects.toThrow('did not describe');
  });
});

describe('run', () => {
  let hub: FakeHub | null = null;
  afterEach(async () => {
    await hub?.close();
    hub = null;
  });

  it('exits with 0 after a stop and with 1 and the reason when it cannot start or has to stop', async () => {
    hub = await startFakeHub((_req, res) => res.end(JSON.stringify({ origin: HUB_ORIGIN, platform_root_key: KEY })));
    const h = harness(hub, { onSignal: (stop) => setTimeout(stop, 10) });
    const codes: number[] = [];
    await run(['--port', '0'], h.deps, (code) => codes.push(code));
    const errors: string[] = [];
    await run(
      ['--bad'],
      h.deps,
      (code) => codes.push(code),
      (text) => errors.push(text),
    );
    await run(
      ['--port', '0'],
      {
        ...h.deps,
        certificate: () => {
          throw 'no openssl';
        },
      },
      (code) => codes.push(code),
      (text) => errors.push(text),
    );
    // stopped with a reason (a Chrome that could not start): printed, exit 1
    const failing = harness(hub, {
      launch: () => {
        const chrome = new FakeChrome();
        setTimeout(() => chrome.emit('error', new Error('spawn EACCES')), 10);
        return chrome as unknown as ChildProcess;
      },
      watch: async (options) => {
        setTimeout(options.onBuilt, 5);
        return { on: () => {}, close: () => {} };
      },
    });
    await run(
      ['--port', '0'],
      failing.deps,
      (code) => codes.push(code),
      (text) => errors.push(text),
    );
    expect(codes).toEqual([0, 1, 1, 1]);
    expect(errors).toEqual([USAGE, 'no openssl', 'Chrome could not start (/opt/chrome): spawn EACCES']);
    const printed = vi.spyOn(console, 'error').mockImplementation(() => {});
    await run(['--bad'], h.deps, (code) => codes.push(code));
    expect(printed).toHaveBeenCalledWith(USAGE);
  });

  it('runs as the npm script and exits with the usage on a wrong argument', () => {
    const result = spawnSync(process.execPath, [join(WEB_DIR, 'local', 'start.ts'), '--bad'], { encoding: 'utf8' });
    expect([result.status, result.stderr.trim()]).toEqual([1, USAGE]);
  });

  it('starts itself only when it is the script node runs', async () => {
    const exit = vi.spyOn(process, 'exit').mockImplementation((() => undefined) as never);
    const printed = vi.spyOn(console, 'error').mockImplementation(() => {});
    const argv = process.argv;
    process.argv = [argv[0]!, join(WEB_DIR, 'local', 'start.ts'), '--bad'];
    try {
      vi.resetModules();
      await import('../../local/start.ts');
      await vi.waitFor(() => expect(exit).toHaveBeenCalledWith(1));
    } finally {
      process.argv = argv;
    }
    expect(printed).toHaveBeenCalledWith(USAGE);
  });
});

describe('default dependencies', () => {
  it('use the process, the production hub, openssl, Vite, Chrome and the stop signals', async () => {
    const deps = defaultDeps();
    expect([deps.env, deps.platform, deps.upstream.hostname, deps.upstream.port]).toEqual([
      process.env,
      process.platform,
      HUB_HOST,
      443,
    ]);
    const printed = vi.spyOn(console, 'log').mockImplementation(() => {});
    deps.log('hello');
    expect(printed).toHaveBeenCalledWith('hello');
    const tls = deps.certificate(scratch('local-default-tls'));
    expect(tls.created).toBe(true);
    const child = deps.launch(process.execPath, ['-e', '']);
    expect(await new Promise((resolve) => child.once('exit', resolve))).toBe(0);
    const stop = () => {};
    deps.onSignal(stop);
    for (const signal of ['SIGINT', 'SIGTERM'] as const) {
      expect(process.listeners(signal)).toContain(stop);
      process.removeListener(signal, stop);
    }
    expect(deps.findChrome).toBe(findChrome);
    expect(deps.watch).toBe(watchBuild);
  });
});
