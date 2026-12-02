// `npm run local`: the web client of this working copy against the production hub
// (docs/platform/runbooks/local-development-and-tests.md section 4). Builds with watch, serves the build under the
// hub's origin from 127.0.0.1 with every other request forwarded to the hub, and opens a separate Chrome instance in
// which only the hub's host name points to the local server. Stops with Ctrl+C or when that Chrome instance ends.
import type { ChildProcess } from 'node:child_process';
import { Resolver } from 'node:dns/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { request } from 'node:https';
import { ensureCertificate, HUB_HOST, type LocalCertificate } from './cert.ts';
import { chromeArgs, findChrome, launchChrome } from './chrome.ts';
import { HUB_ORIGIN, rootKeyFor, watchBuild, type Watcher } from './build.ts';
import { connectOptions, createLocalServer, publicLookup, type Address, type Upstream } from './proxy.ts';

export const DEFAULT_PORT = 8443;
/** The public resolver for the hub's address: one server, so one try takes at most `DNS_TIMEOUT_MS`. */
export const PUBLIC_DNS = ['1.1.1.1'];
/** How long the one query to it may take before the system resolver answers instead (for the rest of the run). */
export const DNS_TIMEOUT_MS = 2000;

export interface Options {
  readonly port: number;
  readonly open: boolean;
}

export const USAGE = 'usage: npm run local [-- --port PORT] [-- --no-open]';

export function parseArgs(argv: readonly string[]): Options {
  let port = DEFAULT_PORT;
  let open = true;
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '--no-open') open = false;
    else if (arg === '--port' && /^\d+$/.test(argv[i + 1] ?? '') && Number(argv[i + 1]) <= 65535)
      port = Number(argv[++i]);
    else throw new Error(USAGE);
  }
  return { port, open };
}

/** The directory of everything this tool keeps: certificate, Chrome profile, build. Outside the repository. */
export function stateDir(env: Readonly<Record<string, string | undefined>>, home: string = homedir()): string {
  return env.AGENT_LOCAL_HOME || join(home, '.agent-dfx-swiss-local');
}

export function banner(port: number, dir: string, chrome: string | null): string {
  const window = chrome
    ? [
        `  The Chrome window (own profile ${join(dir, 'chrome-profile')}) shows the`,
        '  frontend of THIS working copy. Every action in it is a real action on',
        '  the production hub.',
      ]
    : ['  No Chrome window was opened (--no-open, or no Chrome found: CHROME_PATH names one).'];
  return [
    '',
    '  ================================================================',
    `  LOCAL web client  ->  PRODUCTION hub ${HUB_ORIGIN}`,
    '  ================================================================',
    ...window,
    `  Local server: https://127.0.0.1:${port} (reached as ${HUB_ORIGIN} only in that window)`,
    '  Stop: Ctrl+C',
    '',
  ].join('\n');
}

/** `GET path` of the hub as JSON (no cookies, no credentials). */
export function hubJson(upstream: Upstream, path: string): Promise<unknown> {
  return new Promise((resolve, reject) => {
    const outgoing = request(
      { ...connectOptions(upstream), path, headers: { Accept: 'application/json' } },
      (response) => {
        const chunks: Buffer[] = [];
        response.on('data', (chunk: Buffer) => chunks.push(chunk));
        response.on('end', () => {
          if (response.statusCode !== 200) return reject(new Error(`GET ${path}: HTTP ${response.statusCode}`));
          try {
            resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')));
          } catch (error) {
            reject(error);
          }
        });
      },
    );
    outgoing.on('error', reject);
    outgoing.end();
  });
}

export interface DnsResolver {
  setServers(servers: string[]): void;
  resolve4(hostname: string, options: { ttl: true }): Promise<Address[]>;
}

/**
 * The production hub, its address from the public resolver: one server and one try, so a lookup waits at most
 * `DNS_TIMEOUT_MS`; after a failure the system resolver answers for the rest of the run (local/proxy.ts
 * `publicLookup`, which keeps a public answer for its TTL and refuses a system answer that is this machine).
 */
export function hubUpstream(resolver: DnsResolver = new Resolver({ timeout: DNS_TIMEOUT_MS, tries: 1 })): Upstream {
  resolver.setServers(PUBLIC_DNS);
  return { hostname: HUB_HOST, port: 443, lookup: publicLookup((host) => resolver.resolve4(host, { ttl: true })) };
}

export interface Deps {
  readonly env: Record<string, string | undefined>;
  readonly platform: string;
  readonly upstream: Upstream;
  readonly log: (text: string) => void;
  readonly certificate: (dir: string) => LocalCertificate;
  readonly watch: typeof watchBuild;
  readonly findChrome: typeof findChrome;
  readonly launch: (binary: string, args: readonly string[]) => ChildProcess;
  /** Registers the stop signals (Ctrl+C). */
  readonly onSignal: (stop: () => void) => void;
}

export const defaultDeps = (): Deps => ({
  env: process.env,
  platform: process.platform,
  upstream: hubUpstream(),
  log: (text) => console.log(text),
  certificate: (dir) => ensureCertificate(dir),
  watch: watchBuild,
  findChrome,
  launch: (binary, args) => launchChrome(binary, args),
  onSignal: (stop) => {
    process.once('SIGINT', stop);
    process.once('SIGTERM', stop);
  },
});

export interface Running {
  readonly port: number;
  /** Resolves when everything has stopped: null after Ctrl+C or the end of Chrome, else why it had to stop. */
  readonly stopped: Promise<string | null>;
  stop(reason?: string | null): void;
}

export async function main(argv: readonly string[], deps: Deps): Promise<Running> {
  const options = parseArgs(argv);
  const dir = stateDir(deps.env);
  const rootKey = rootKeyFor(await hubJson(deps.upstream, '/v1/config'), deps.env);
  const tls = deps.certificate(join(dir, 'tls'));
  deps.log(tls.created ? `created the local certificate in ${join(dir, 'tls')}` : 'reusing the local certificate');
  const buildDir = join(dir, 'build');
  const local = createLocalServer({ key: tls.key, cert: tls.cert, buildDir, upstream: deps.upstream });
  await new Promise<void>((resolve, reject) => {
    local.server.once('error', reject);
    local.server.listen(options.port, '127.0.0.1', resolve);
  });
  const port = (local.server.address() as { port: number }).port;

  let chrome: ChildProcess | null = null;
  let watcher: Watcher | null = null;
  let finish!: (reason: string | null) => void;
  const stopped = new Promise<string | null>((resolve) => (finish = resolve));
  let stopping = false;
  const stop = (reason: string | null = null) => {
    if (stopping) return;
    stopping = true;
    chrome?.kill();
    // a build that cannot close does not keep the server open
    void Promise.allSettled([watcher?.close()])
      .then(() => local.close())
      .then(() => finish(reason));
  };
  deps.onSignal(() => stop());

  let opened = false;
  const binary = options.open ? deps.findChrome(deps.env, deps.platform) : null;
  const onBuilt = () => {
    deps.log(`built ${new Date().toISOString()}`);
    local.notify();
    if (opened || !binary || stopping) return;
    opened = true;
    const profileDir = join(dir, 'chrome-profile');
    chrome = deps.launch(binary, chromeArgs({ profileDir, port, spki: tls.spki, url: `${HUB_ORIGIN}/` }));
    chrome.once('exit', () => {
      deps.log('the Chrome instance ended; stopping');
      stop();
    });
    // a binary that does not exist or cannot run (CHROME_PATH)
    chrome.once('error', (error) => stop(`Chrome could not start (${binary}): ${error.message}`));
  };
  const onError = (error: unknown) =>
    deps.log(`build failed: ${error instanceof Error ? error.message : String(error)}`);
  try {
    watcher = await deps.watch({ outDir: buildDir, rootKey, env: deps.env, onBuilt, onError });
  } catch (error) {
    await local.close();
    throw error;
  }
  // stopped while the first build started
  if (stopping) void watcher.close();
  deps.log(banner(port, dir, binary));
  return { port, stopped, stop };
}

/**
 * Runs `main` to its end and exits with 0, or prints the reason it could not start or had to stop and exits with 1.
 */
export async function run(
  argv: readonly string[],
  deps: Deps,
  exit: (code: number) => void,
  error: (text: string) => void = console.error,
): Promise<void> {
  let failure: string | null;
  try {
    failure = await (await main(argv, deps)).stopped;
  } catch (reason) {
    failure = reason instanceof Error ? reason.message : String(reason);
  }
  if (failure !== null) error(failure);
  exit(failure === null ? 0 : 1);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) void run(process.argv.slice(2), defaultDeps(), process.exit);
