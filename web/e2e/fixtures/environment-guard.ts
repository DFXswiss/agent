// The fixtures of a run against a running system (07-testing.md section 6.1): the request guard and the log of each test.
//
// - Every request of every browser context and of the `request` fixture is checked against `web/allowed-requests.json`
//   before it leaves, goes out through the guard's own client (`environment-client.ts`), which measures it, and gets one
//   line in the log. The guard follows a redirect itself and checks each hop.
// - Anything else is blocked, logged and fails the test when it ends, also when the test caught the error: another host,
//   a write, an unlisted path, a WebSocket, an event stream (a GET that is not on the list), and a connection the test
//   code opens itself.
// - The browser has a proxy that refuses everything: what does not pass the guard's route (a shared worker, a WebSocket
//   of a worker) ends there. WebRTC, which no such proxy carries, is switched off in every page and may send no UDP. The
//   test code starts no browser of its own.
// - A run keeps its pace over the API requests (`environment-pace.ts`): it waits before a test, and a test sends no more
//   of them than its topic names.
// - Every context starts empty, without a stored session and with service workers blocked.
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import {
  test as base,
  expect,
  type APIRequestContext,
  type Browser,
  type BrowserContext,
  type BrowserContextOptions,
  type Page,
  type Request,
  type Route,
} from '@playwright/test';
import { listenForCspViolations, type CspViolation } from './csp-listener.ts';
import { closeNetwork, passOn, Refused, TimedOut } from './environment-client.ts';
import { isApiRequest, waitForRoom } from './environment-pace.ts';
import {
  ENVIRONMENT_LOG,
  redactText,
  redactUrl,
  requestRecord,
  resolveEnvironmentRun,
  unroutedFields,
  type Answer,
  type LogRecord,
  type RequestFields,
} from './test-environments.ts';
import { apiRequestsOf } from './topics.ts';

if (process.env.E2E_ENVIRONMENT_CONFIG !== '1')
  throw new Error('E2E_RUN_ENVIRONMENT is set: start the run with playwright.environments.config.ts');
const run = resolveEnvironmentRun(process.env);
/** How long the end of a test waits for its open requests: longer than one request may take. */
const SETTLE_LIMIT_MS = run.timeoutMs + 5_000;

/** What the test code or the browser sent past the guard and was refused, until a test's log takes it. */
const refusedConnections: RequestFields[] = [];
const refuse = (source: RequestFields['source'], method: string | null, url: string, reason: string) =>
  void refusedConnections.push({ source, method, url, outcome: 'blocked', reason });
closeNetwork((target) => refuse('node', null, target, 'opened by the test code itself'));

/** Runs `use` with the address of a proxy that refuses and reports every request. */
async function withRefusingProxy(use: (server: string) => Promise<void>): Promise<void> {
  const reason = "sent past the guard's route";
  const proxy = createServer((request, response) => {
    refuse('browser', request.method ?? null, request.url ?? '', reason);
    response.writeHead(403).end();
  });
  // a tunnel, for https and every WebSocket: only its host is known
  proxy.on('connect', (request, socket) => {
    refuse('browser', 'CONNECT', request.url ?? '', reason);
    socket.on('error', () => undefined).end('HTTP/1.1 403 Forbidden\r\n\r\n');
  });
  await new Promise<void>((resolve) => proxy.listen(0, '127.0.0.1', resolve));
  await use(`http://127.0.0.1:${(proxy.address() as AddressInfo).port}`);
  proxy.closeAllConnections();
  await new Promise((resolve) => proxy.close(resolve));
}

/** The records of one test, and what fails it. */
class TestLog {
  readonly records: LogRecord[] = [];
  readonly violations: string[] = [];
  private readonly apiLimit: number;
  private apiRequests = 0;
  private readonly open = new Map<Promise<unknown>, Pick<RequestFields, 'source' | 'method' | 'url'>>();

  constructor(apiLimit: number) {
    this.apiLimit = apiLimit;
  }

  /** Counts a request to send; one API request more than the test names is refused, since the run waited for no more. */
  count(url: string): void {
    if (URL.canParse(url) && isApiRequest(url) && ++this.apiRequests > this.apiLimit)
      throw new Refused(`more than the ${this.apiLimit} API requests the topic of the test names`);
  }

  add(fields: RequestFields): void {
    this.records.push(requestRecord(fields));
    if (['blocked', 'unchecked', 'unfinished'].includes(fields.outcome)) this.violations.push(violationText(fields));
  }

  /** Registers a request until its line is written; returns its work. */
  track<T>(source: RequestFields['source'], method: string, url: string, work: Promise<T>): Promise<T> {
    this.open.set(work, { source, method, url });
    const done = () => void this.open.delete(work);
    work.then(done, done);
    return work;
  }

  /** Waits until every request has its line; one still running then gets the line `unfinished`. */
  async settle(): Promise<void> {
    let timer: NodeJS.Timeout | undefined;
    const limit = new Promise((resolve) => (timer = setTimeout(resolve, SETTLE_LIMIT_MS)));
    await Promise.race([Promise.allSettled(this.open.keys()), limit]);
    clearTimeout(timer);
    for (const request of this.open.values())
      this.add({ ...request, outcome: 'unfinished', reason: `still running ${SETTLE_LIMIT_MS} ms after the test` });
  }

  takeRefusedConnections(): void {
    for (const fields of refusedConnections.splice(0)) this.add(fields);
  }
}

/** Address and reason are redacted on their own, so a value removed from the one never hides the other. */
const violationText = ({ outcome, method, url, reason }: RequestFields): string =>
  `${outcome} ${method ?? 'connection'} ${redactUrl(url ?? '')}: ${redactText(reason ?? '')}`;

/** The log of the running test; a context outside a test has none and is refused. */
let current: TestLog | undefined;

const MAX_REDIRECTS = 10;

/** Sends a read and follows its redirects; every hop but the last answered one has its line in `log` afterwards. */
async function read(
  log: TestLog,
  source: RequestFields['source'],
  method: string,
  first: string,
  headers: Record<string, string>,
): Promise<{ url: string; answer: Answer }> {
  let url = first;
  for (let hop = 0; ; hop += 1) {
    let answer: Answer;
    try {
      if (hop > MAX_REDIRECTS) throw new Refused(`more than ${MAX_REDIRECTS} redirects`);
      log.count(url);
      answer = await passOn(run, method, url, headers);
    } catch (error) {
      const outcome = error instanceof Refused ? 'blocked' : error instanceof TimedOut ? 'timed_out' : 'failed';
      const from = hop === 0 ? '' : ` (redirect ${hop} of ${redactUrl(first)})`;
      log.add({ source, method, url, outcome, reason: `${(error as Error).message}${from}` });
      throw error;
    }
    const location = answer.status >= 300 && answer.status < 400 ? answer.headers.location : undefined;
    if (location === undefined) return { url, answer };
    const next = new URL(location, url).toString();
    log.add({ source, method, url, answer, outcome: 'finished', reason: `redirect to ${redactUrl(next)}` });
    url = next;
  }
}

/** Answers a request of the browser with what the guard read, or aborts it. */
async function handle(log: TestLog, route: Route): Promise<void> {
  const request = route.request();
  const method = request.method();
  const gone = () => undefined; // the page may be closed by now
  let result: Awaited<ReturnType<typeof read>>;
  try {
    result = await read(log, 'browser', method, request.url(), request.headers());
  } catch (error) {
    await route.abort(error instanceof Refused ? 'blockedbyclient' : 'failed').catch(gone);
    return;
  }
  const { url, answer } = result;
  try {
    await route.fulfill({ status: answer.status, headers: answer.headers, body: answer.body });
    log.add({ source: 'browser', method, url, answer, outcome: 'finished' });
  } catch {
    log.add({ source: 'browser', method, url, answer, outcome: 'aborted', reason: 'the browser no longer waited' });
  }
}

/** Sends `get` and `head` of a `request` through the guard and locks its other methods; Playwright keeps its object. */
function guardRequest(request: APIRequestContext, log: TestLog): void {
  const send = (method: string) => (path: string, options?: unknown) => {
    if (options !== undefined) throw new Error(`a request takes no options in a run on ${run.name}`);
    const address = new URL(path, run.origin).toString();
    const answered = read(log, 'request', method, address, {}).then(({ url, answer }) => {
      log.add({ source: 'request', method, url, answer, outcome: 'finished' });
      return {
        url: () => url,
        status: () => answer.status,
        ok: () => answer.status >= 200 && answer.status < 300,
        headers: () => answer.headers,
        body: async () => answer.body,
        text: async () => answer.body.toString('utf8'),
        json: async () => JSON.parse(answer.body.toString('utf8')) as unknown,
      };
    });
    return log.track('request', method, address, answered);
  };
  Object.defineProperties(request, { get: { value: send('GET') }, head: { value: send('HEAD') } });
  lock(request, ['fetch', 'post', 'put', 'patch', 'delete']);
}

/** Replaces members that would go around the guard. */
function lock(target: object, names: readonly string[]): void {
  for (const name of names)
    Object.defineProperty(target, name, {
      value: () => {
        throw new Error(`${name}() is not allowed in a run on ${run.name}`);
      },
    });
}
const ROUTING = ['route', 'unroute', 'unrouteAll', 'routeFromHAR', 'routeWebSocket'];
/** Without it the browser sends the UDP packets of WebRTC past every proxy. */
const PROXIED_WEBRTC_ONLY = '--force-webrtc-ip-handling-policy=disable_non_proxied_udp';
const STARTS = ['launch', 'launchPersistentContext', 'launchServer', 'connect', 'connectOverCDP'];

/** Reports and refuses the connections of a page that no route sees and no proxy carries. */
const REPORT_BINDING = '__agentRequestGuard';
const switchOff = `for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'WebTransport'])
  if (name in window) window[name] = class {
    constructor() {
      window['${REPORT_BINDING}'](name);
      throw new DOMException('blocked by the request guard', 'NotAllowedError');
    }
  };`;

/** The requests of each guarded context that have not passed the guard's route. */
const guarded = new Map<BrowserContext, Set<Request>>();

async function guardContext(context: BrowserContext, log: TestLog): Promise<void> {
  if (guarded.has(context)) return;
  const unrouted = new Set<Request>();
  guarded.set(context, unrouted);
  context.on('request', (request) => unrouted.add(request));
  await context.route('**/*', (route) => {
    const request = route.request();
    unrouted.delete(request);
    return log.track('browser', request.method(), request.url(), handle(log, route));
  });
  await context.routeWebSocket(/.*/, (socket) => {
    log.add({ source: 'browser', method: 'GET', url: socket.url(), outcome: 'blocked', reason: 'a WebSocket' });
    void socket.close({ code: 1008, reason: 'blocked by the request guard' });
  });
  await context.exposeBinding(REPORT_BINDING, (_source, name: string) =>
    log.add({ source: 'browser', method: null, url: null, outcome: 'blocked', reason: `a ${name}` }),
  );
  await context.addInitScript({ content: switchOff });
  guardRequest(context.request, log); // also the `request` of its pages
  const watch = (page: Page) => {
    lock(page, ROUTING);
    page.on('console', (message) => {
      if (message.type() !== 'error' && message.type() !== 'warning') return;
      const { url } = message.location();
      logConsole(log, message.type(), message.text(), url ? redactUrl(url) : null);
    });
    page.on('pageerror', (error) => logConsole(log, 'error', `${error.name}: ${error.message}`, null));
  };
  context.pages().forEach(watch);
  context.on('page', watch);
  lock(context, [...ROUTING, 'newCDPSession']);
}

function logConsole(log: TestLog, level: string, text: string, source: string | null): void {
  log.records.push({ type: 'console', level, text: redactText(text), source, time: new Date().toISOString() });
}

/** The worker's browser: every new context gets the guard of the running test and starts empty. */
function guardBrowser(browser: Browser): Browser {
  const open = browser.newContext.bind(browser);
  Object.defineProperty(browser, 'newContext', {
    value: async (options: BrowserContextOptions = {}) => {
      if (current === undefined) throw new Error('a run opens a browser context only inside a test');
      if (options.storageState !== undefined) throw new Error('a run starts without a stored session');
      if (options.proxy !== undefined) throw new Error('a run keeps the proxy of the request guard');
      const context = await open({ ...options, serviceWorkers: 'block' });
      await guardContext(context, current);
      return context;
    },
  });
  lock(browser, ['newPage', 'newBrowserCDPSession']);
  return browser;
}

interface Fixtures {
  environmentLog: TestLog;
  cspViolations: CspViolation[];
  newContext: (options?: BrowserContextOptions) => Promise<BrowserContext>;
}

export const test = base.extend<Fixtures, { refusedAfterTests: void }>({
  // a connection refused after the last test (a final `afterAll`) has no test to fail: it fails the worker's end. It takes
  // the browser, so that `guardBrowser` and the locks are there before the first test, whatever that test uses
  refusedAfterTests: [
    async ({ browser: _browser }, use) => {
      await use();
      if (refusedConnections.length > 0)
        throw new Error(`after the last test: ${refusedConnections.map(violationText).join(', ')}`);
    },
    { scope: 'worker', auto: true },
  ],
  launchOptions: [
    async ({ launchOptions }, use) =>
      withRefusingProxy((server) =>
        use({ ...launchOptions, args: [...(launchOptions.args ?? []), PROXIED_WEBRTC_ONLY], proxy: { server } }),
      ),
    { scope: 'worker' },
  ],
  browser: [
    async ({ browser, playwright }, use) => {
      for (const type of [playwright.chromium, playwright.firefox, playwright.webkit]) lock(type, STARTS);
      await use(guardBrowser(browser));
    },
    { scope: 'worker' },
  ],
  environmentLog: [
    async ({ baseURL: _baseURL }, use, info) => {
      const apiRequests = apiRequestsOf(info);
      const waited = await waitForRoom(run, apiRequests);
      const log = (current = new TestLog(apiRequests));
      log.takeRefusedConnections();
      await use(log);
      await log.settle();
      current = undefined;
      for (const unrouted of guarded.values())
        for (const request of unrouted) log.add(unroutedFields(run, request.method(), request.url()));
      guarded.clear();
      log.takeRefusedConnections();
      const { records, violations } = log;
      const body = JSON.stringify({ records, violations, waited });
      await info.attach(ENVIRONMENT_LOG, { body, contentType: 'application/json' });
      expect(violations, 'requests stopped by the request guard').toEqual([]);
    },
    { auto: true, timeout: SETTLE_LIMIT_MS + 15_000 + (run.pace?.windowMs ?? 0) },
  ],
  cspViolations: async ({ baseURL: _baseURL }, use) => {
    const violations: CspViolation[] = [];
    await use(violations);
    expect(violations, 'Content-Security-Policy violations').toEqual([]);
  },
  context: async ({ context, environmentLog, cspViolations }, use) => {
    await guardContext(context, environmentLog);
    await listenForCspViolations(context, cspViolations);
    await use(context);
  },
  newContext: async ({ browser, environmentLog: _environmentLog, cspViolations }, use) => {
    const opened: BrowserContext[] = [];
    await use(async (options) => {
      const context = await browser.newContext(options);
      opened.push(context);
      await listenForCspViolations(context, cspViolations);
      return context;
    });
    for (const context of opened) await context.close();
  },
  request: async ({ request, environmentLog }, use) => {
    guardRequest(request, environmentLog);
    await use(request);
  },
});
