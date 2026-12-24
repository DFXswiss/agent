// The fixtures of a run against a running system (07-testing.md section 6.1): the request guard and the log of each test.
//
// - Every request of every browser context and of the `request` fixture is checked against `web/allowed-requests.json`
//   before it leaves, goes out through the guard's own client (`environment-client.ts`), which measures it, and gets one
//   line in the log. The guard follows a redirect itself and checks each hop.
// - Anything else is blocked, logged and fails the test when it ends, also when the test caught the error: another host,
//   a write, an unlisted path, a WebSocket, an event stream (a GET that is not on the list), and a connection the test
//   code opens itself.
// - Every context starts empty, without a stored session and with service workers blocked.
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
import { closeNetwork, passOn, Refused, SETTLE_LIMIT_MS, TimedOut } from './environment-client.ts';
import {
  ENVIRONMENT_LOG,
  redactText,
  redactUrl,
  requestRecord,
  resolveEnvironmentRun,
  type Answer,
  type LogRecord,
  type RequestFields,
} from './test-environments.ts';

if (process.env.E2E_ENVIRONMENT_CONFIG !== '1')
  throw new Error('E2E_RUN_ENVIRONMENT is set: start the run with playwright.environments.config.ts');
const run = resolveEnvironmentRun(process.env);

/** Connections the test code opened itself and that were refused, until a test's log takes them. */
const refusedConnections: string[] = [];
closeNetwork((target) => refusedConnections.push(target));

/** The records of one test, and what fails it. */
class TestLog {
  readonly records: LogRecord[] = [];
  readonly violations: string[] = [];
  private readonly open = new Map<Promise<unknown>, Pick<RequestFields, 'source' | 'method' | 'url'>>();

  add(fields: RequestFields): void {
    this.records.push(requestRecord(fields));
    if (['blocked', 'unchecked', 'unfinished'].includes(fields.outcome))
      this.violations.push(
        redactText(
          `${fields.outcome} ${fields.method ?? 'connection'} ${redactUrl(fields.url ?? '')}: ${fields.reason}`,
        ),
      );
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
    for (const url of refusedConnections.splice(0))
      this.add({ source: 'node', method: null, url, outcome: 'blocked', reason: 'opened by the test code itself' });
  }
}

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
  const send = (method: string) => (path: string) => {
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
  // a connection refused after the last test (a final `afterAll`) has no test to fail: it fails the worker's end
  refusedAfterTests: [
    async ({ browserName: _browserName }, use) => {
      await use();
      if (refusedConnections.length > 0)
        throw new Error(`blocked after the last test: ${redactText(refusedConnections.join(', '))}`);
    },
    { scope: 'worker', auto: true },
  ],
  browser: [async ({ browser }, use) => use(guardBrowser(browser)), { scope: 'worker' }],
  environmentLog: [
    async ({ baseURL: _baseURL }, use, info) => {
      const log = (current = new TestLog());
      log.takeRefusedConnections();
      await use(log);
      await log.settle();
      current = undefined;
      for (const unrouted of guarded.values())
        for (const request of unrouted)
          log.add({
            source: 'browser',
            method: request.method(),
            url: request.url(),
            outcome: 'unchecked',
            reason: "the browser sent it without the guard's route",
          });
      guarded.clear();
      log.takeRefusedConnections();
      const { records, violations } = log;
      const body = JSON.stringify({ records, violations });
      await info.attach(ENVIRONMENT_LOG, { body, contentType: 'application/json' });
      expect(violations, 'requests stopped by the request guard').toEqual([]);
    },
    { auto: true, timeout: SETTLE_LIMIT_MS + 15_000 },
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
