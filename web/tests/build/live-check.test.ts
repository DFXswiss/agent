// The shared browser tests and their run against the running systems (07-testing.md section 6.1), without a browser and
// with a loopback server only: the versioned files are correct, every shared test has its topic, the lint rules keep a shared spec
// to reads, and the log holds no secret. `e2e/environment-run.spec.ts` proves the run itself.
import { execFile, execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer, type RequestListener } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { Suite, TestCase, TestResult } from '@playwright/test/reporter';
import { ESLint } from 'eslint';
import { afterAll, afterEach, describe, expect, it, vi } from 'vitest';
import { passOn, Refused, TimedOut, USER_AGENT } from '../../e2e/fixtures/environment-client.ts';
import EnvironmentReporter from '../../e2e/fixtures/environment-reporter.ts';
import {
  allowedListErrors,
  checkTestEnvironments,
  E2E_DIR,
  ENVIRONMENT_LOG,
  entryLine,
  loadAllowedRequests,
  loadRunTestEnvironments,
  NOTHING_SWITCHED_ON_EXIT_CODE,
  redactText,
  redactUrl,
  refusal,
  requestRecord,
  resolveEnvironmentRun,
  sharedSpecs,
  unroutedFields,
} from '../../e2e/fixtures/test-environments.ts';
import { catalogueErrors, LABEL_LIMIT, loadCatalogue, topic, topicsOf } from '../../e2e/fixtures/topics.ts';
import { WEB_DIR } from '../helpers';

const read = (name: string) => readFileSync(join(WEB_DIR, name), 'utf8');
const dir = mkdtempSync(join(tmpdir(), 'live-check-'));
afterAll(() => rmSync(dir, { recursive: true, force: true }));

/** The environment of a run with the test-only configuration `config`. No helper here is named `test…`: `vitest list`
 * takes its calls for tests. */
function standInRun(config: object, name = 'stand-in') {
  const file = join(dir, 'run.json');
  writeFileSync(file, JSON.stringify(config));
  return { E2E_RUN_ENVIRONMENT: name, E2E_ENVIRONMENT_TEST_CONFIG: file };
}
const LOCAL = { origin: 'http://127.0.0.1:9', specsDir: E2E_DIR, outputDir: dir };
const CLI = ['node_modules/@playwright/test/cli.js', 'test', '-c', 'playwright.environments.config.ts'];

describe('web/test-environments.json', () => {
  it('has exactly one correct line for every shared spec', () => {
    const { errors, missing } = checkTestEnvironments(read('test-environments.json'), sharedSpecs());
    expect(errors).toEqual([]);
    expect(
      missing.map((spec) => entryLine(spec)),
      'add these lines, in the order of the names',
    ).toEqual([]);
  });

  it('names every wrong line', () => {
    const [a, b] = ['shared/a.spec.ts', 'shared/b.spec.ts'];
    const check = (...lines: string[]) => checkTestEnvironments(`{\n${lines.join(',\n')}\n}\n`, [a, b]).errors;
    expect(check(entryLine(a), entryLine(b))).toEqual([]);
    expect(check(entryLine(b), entryLine(a))).toEqual([expect.stringContaining('must stand before')]);
    expect(check(entryLine(a), entryLine(a))).toEqual([expect.stringContaining('twice')]);
    expect(check(entryLine('shared/c.spec.ts'))).toEqual([expect.stringContaining('does not exist')]);
    expect(check(entryLine(a, { ci: false, dev: true, stg: false, prd: false }))).toEqual([
      expect.stringContaining('always runs in ci'),
    ]);
    expect(check('  "shared/a.spec.ts": { "ci": true }')).toEqual([
      expect.stringContaining('not one spec on one line'),
    ]);
    expect(checkTestEnvironments('[]', []).errors[0]).toContain('one object');
    expect(checkTestEnvironments('{', []).errors[0]).toContain('no valid JSON');
  });

  it('takes a missing line as ci only in a run, with a notice, and stops at every other error', () => {
    const { entries, notices } = loadRunTestEnvironments('{\n}\n', ['shared/a.spec.ts']);
    expect(entries.get('shared/a.spec.ts')).toEqual({ ci: true, dev: false, stg: false, prd: false });
    expect(notices).toEqual([expect.stringContaining(entryLine('shared/a.spec.ts'))]);
    expect(() => loadRunTestEnvironments(`{\n${entryLine('shared/a.spec.ts')}\n}\n`, [])).toThrow('is not correct');
  });
});

describe('web/allowed-requests.json', () => {
  const run = { name: 'x', origin: 'https://a.test', allowed: loadAllowedRequests() };

  it('allows the listed reads of the own origin only', () => {
    expect(refusal(run, 'GET', 'https://a.test/v1/config?x=1')).toBeNull();
    expect(refusal(run, 'GET', 'https://a.test/assets/a/b.js')).toBeNull();
    for (const [method, url] of [
      ['POST', 'https://a.test/v1/config'],
      ['HEAD', 'https://a.test/v1/config'],
      ['GET', 'https://a.test/v1/me'],
      ['GET', 'https://a.test/assets/../v1/me'],
    ] as const)
      expect(refusal(run, method, url), `${method} ${url}`).toContain('not in the allowed requests');
    for (const url of ['https://b.test/v1/config', 'http://a.test/v1/config', 'https://a.test:8443/', 'nonsense'])
      expect(refusal(run, 'GET', url), url).toContain('another host');
  });

  it('refuses a list with a write, a host, a query or no reason', () => {
    const entry = { method: 'GET', path: '/a', why: 'reads a' };
    expect(allowedListErrors([entry, { ...entry, path: '/a/*' }])).toEqual([]);
    for (const wrong of [
      { ...entry, method: 'POST' },
      { ...entry, path: 'https://b.test/a' },
      { ...entry, path: '//b.test' },
      { ...entry, path: '/a?b' },
      { ...entry, path: '/*' },
      { ...entry, why: ' ' },
      { ...entry, host: 'b.test' },
      'text',
    ])
      expect(allowedListErrors([wrong]), JSON.stringify(wrong)).toHaveLength(1);
    expect(allowedListErrors({})).toHaveLength(1);
    expect(() => loadAllowedRequests('[{}]')).toThrow('is not correct');
  });
});

describe('the run', () => {
  it('has no default environment and never mixes a test-only configuration with a real one', () => {
    for (const env of [{}, { E2E_RUN_ENVIRONMENT: 'ci' }, { E2E_RUN_ENVIRONMENT: 'develop' }, standInRun(LOCAL, 'ci')])
      expect(() => resolveEnvironmentRun(env)).toThrow('there is no default');
    expect(() => resolveEnvironmentRun(standInRun(LOCAL, 'dev'))).toThrow('never runs as dev');
    expect(() => resolveEnvironmentRun(standInRun({ origin: 'https://agent.dfx.swiss' }))).toThrow(
      /loopback origin\n.*specsDir.*\n.*outputDir.*\n.*specs/,
    );
    const dev = resolveEnvironmentRun({ E2E_RUN_ENVIRONMENT: 'dev' });
    expect([dev.origin, dev.pace]).toEqual(['https://dev-agent.dfx.swiss', { requests: 20, windowMs: 60_000 }]);
    expect(resolveEnvironmentRun(standInRun({ ...LOCAL, specs: [] })).pace).toBeNull();
  });

  it('ends with exit code 3 and says so while nothing is switched on', async () => {
    const env = { PATH: process.env.PATH, ...standInRun({ ...LOCAL, specs: [] }) };
    const [code, stdout] = await new Promise<[unknown, string]>((resolve) =>
      execFile(process.execPath, CLI, { cwd: WEB_DIR, env }, (error, out) => resolve([error?.code, out])),
    );
    expect(code).toBe(NOTHING_SWITCHED_ON_EXIT_CODE);
    expect(JSON.parse(stdout)).toMatchObject({ type: 'run', environment: 'stand-in', result: 'nothing_switched_on' });
  });
});

describe('the client of the request guard', () => {
  /** What one read of `/a` gives when a server answers it with `listener`. */
  async function ask(listener: RequestListener, method = 'GET', headers = {}) {
    const server = createServer(listener);
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
    const origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
    const allowed = (['GET', 'HEAD'] as const).map((name) => ({ method: name, path: '/a', why: 'a check' }));
    const run = { name: 'x', origin, allowed, specsDir: '', specs: [], outputDir: '', timeoutMs: 200, pace: null };
    try {
      return await passOn(run, method, `${origin}/a`, headers).catch((error: Error) => error);
    } finally {
      server.closeAllConnections();
      server.close();
    }
  }

  it('measures an answer and names the browser when the request does not', async () => {
    const seen: unknown[] = [];
    const answer: RequestListener = (request, response) => {
      seen.push(request.headers['user-agent']);
      response.end('body');
    };
    expect(await ask(answer)).toMatchObject({ status: 200, size: 4, wait: expect.any(Number) });
    expect(await ask(answer, 'HEAD', { 'user-agent': 'own' })).toMatchObject({ status: 200, size: 0 });
    expect(seen).toEqual([USER_AGENT, 'own']);
  });

  it('says what went wrong', async () => {
    const silent = await ask(() => undefined);
    expect(silent).toBeInstanceOf(TimedOut);
    expect((silent as Error).message).toBe('no answer within 200 ms');
    expect(await ask((request) => request.socket.destroy())).toMatchObject({ code: 'ECONNRESET' });
    const cut: RequestListener = (request, response) => {
      response.writeHead(200, { 'content-length': '9' }).write('half');
      setTimeout(() => request.socket.destroy(), 50);
    };
    expect(await ask(cut)).toMatchObject({ code: 'ECONNRESET' });
    const broken: RequestListener = (_request, response) =>
      void response.writeHead(200, { 'content-encoding': 'gzip' }).end('no gzip');
    expect(await ask(broken)).toMatchObject({ code: 'Z_DATA_ERROR' });
    expect(await ask(() => undefined, 'POST')).toBeInstanceOf(Refused);
  });

  it('takes a request no route saw as aborted only when it is on the list', () => {
    const run = { name: 'x', origin: 'https://a.test', allowed: loadAllowedRequests() };
    expect(unroutedFields(run, 'GET', 'https://a.test/v1/config').outcome).toBe('aborted');
    expect(unroutedFields(run, 'POST', 'https://a.test/v1/config').outcome).toBe('unchecked');
    expect(unroutedFields(run, 'GET', 'https://b.test/').outcome).toBe('unchecked');
  });
});

describe('the reporter', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
  });

  /** A reporter of a run on an address nobody answers, with what it prints. */
  function reporter() {
    for (const [name, value] of Object.entries(standInRun({ ...LOCAL, specs: [] }))) vi.stubEnv(name, value);
    const [out, err]: [string[], string[]] = [[], []];
    vi.spyOn(process.stdout, 'write').mockImplementation((text) => out.push(String(text)) > 0);
    vi.spyOn(process.stderr, 'write').mockImplementation((text) => err.push(String(text)) > 0);
    const lines = () => out.map((line) => JSON.parse(line) as { type: string } & Record<string, unknown>);
    return { subject: new EnvironmentReporter(), lines, err };
  }
  const caseNamed = (title: string) =>
    ({
      title,
      titlePath: () => ['', 'a.spec.ts', title],
      location: { file: 'a.spec.ts' },
      annotations: [],
    }) as unknown as TestCase;
  const result = (attachments: object[], status = 'passed') =>
    ({ status, startTime: new Date(0), duration: 100, attachments }) as unknown as TestResult;
  const guardLog = { name: ENVIRONMENT_LOG, body: Buffer.from('{"records":[],"violations":[],"waited":40}') };
  const passed = { status: 'passed', startTime: new Date(0), duration: 1 } as const;

  it('fails a run without its versions, with a test without a log and with one that never ended', async () => {
    const { subject, lines, err } = reporter();
    const [logged, bare, skipped, lost] = ['logged', 'bare', 'skipped', 'lost'].map(caseNamed) as [
      TestCase,
      TestCase,
      TestCase,
      TestCase,
    ];
    subject.onBegin({}, { allTests: () => [logged, bare, skipped, lost] } as unknown as Suite);
    subject.onTestEnd(logged, result([guardLog]));
    subject.onTestEnd(bare, result([]));
    subject.onTestEnd(skipped, result([], 'skipped'));
    subject.onError({ message: 'stopped, token=hidden-value' });
    expect(await subject.onEnd(passed)).toEqual({ status: 'failed' });
    const run = lines().at(-1)!;
    expect(run).toMatchObject({ type: 'run', result: 'failed', app_version: null, api_version: null, artifacts: null });
    expect(run.problems).toEqual([
      '"a.spec.ts > bare" has no log of the request guard',
      'stopped, token=[removed]',
      expect.stringMatching(/^no (app|API) version: /),
      expect.stringMatching(/^no (app|API) version: /),
      '1 tests never ended',
    ]);
    expect(lines().filter(({ type }) => type === 'request')).toEqual([
      expect.objectContaining({ source: 'reporter', outcome: 'failed' }),
      expect.objectContaining({ source: 'reporter', outcome: 'failed' }),
    ]);
    // a test begins after the wait of the pace
    const [waited, unpaced] = lines().filter(({ type }) => type === 'test');
    expect(waited).toMatchObject({ start: new Date(40).toISOString(), waited_ms: 40, duration_ms: 100 });
    expect(unpaced).toMatchObject({ start: new Date(0).toISOString(), waited_ms: 0, duration_ms: 100 });
    expect(err.join('')).toContain('1 tests never ended');
  });

  it('removes the files of a failed test, and only those of the run', () => {
    const { subject } = reporter();
    const versioned = `${dir}-versioned.png`;
    const path = join(dir, 'error-context.md');
    for (const file of [versioned, path]) writeFileSync(file, 'token=hidden-value');
    const files = [versioned, path].map((file) => ({ name: 'a file', path: file }));
    subject.onTestEnd(caseNamed('failed'), result([guardLog, ...files], 'failed'));
    expect([versioned, path].map((file) => existsSync(file))).toEqual([true, false]);
    rmSync(versioned);
  });
});

describe('the log', () => {
  it('holds no secret', () => {
    expect(redactUrl('https://u:p@a.test/x?q=1&api_key=abc#frag')).toBe('https://a.test/x?q=1&api_key=%5Bremoved%5D');
    expect(redactText('Navigate to https://u:p@a.test/x?q=1 failed')).toBe('Navigate to https://a.test/x?q=1 failed');
    expect(redactText('{"session_token": "abc", "b": 1}')).toBe('{"session_token": [removed]');
    expect(redactText('at https://u:p@a.test/x?otp=123 now')).toBe('at https://a.test/x?otp=[removed]');
    expect(redactText('sent Bearer abc.def')).toBe('sent Bearer [removed]');
    expect(redactText(`got eyJhbGciOiJI.${'a'.repeat(9)}.b here`)).toBe('got [removed] here');
    expect(redactUrl('no address, token=1')).toBe('no address, token=[removed]');
    // a secret under a harmless name, in a path, and in the address of a WebSocket
    const jwt = `eyJhbGciOiJI.${'a'.repeat(9)}.b`;
    for (const value of [jwt, 'Bearer%20abc.def', 'a.b%40c.test', 'https%3A%2F%2Fb.test%2F%3Fotp%3D123'])
      expect(redactUrl(`https://a.test/x?q=1&next=${value}`), value).toBe('https://a.test/x?q=1&next=%5Bremoved%5D');
    expect(redactUrl(`https://a.test/x/${jwt}/a.b@c.test`)).toBe('https://a.test/x/[removed]/[removed]');
    expect(redactText('sent to a.b@c.test, then wss://u:p@a.test/x?key=1')).toBe(
      'sent to [removed], then wss://a.test/x?key=[removed]',
    );
    // addresses joined to one word, plain and encoded
    for (const joint of ['%2C', '%20', '%0A', '+', '-', '_', ',', ''])
      expect(redactText(`to a@b.test${joint}c%40d.test.`), joint).not.toMatch(/a@b|c%40d/);
    expect(redactUrl('https://a.test/x/a@b.test%2Cc@d.test')).toBe('https://a.test/x/[removed]');
    expect(redactText('open wss://u:p@a.test/x now')).toBe('open wss://a.test/x now');
  });

  it('looks for a mail address in a long word once, not from each of its letters', () => {
    // with the square of the length this takes half a minute, far above the limit of a test
    const long = 'w'.repeat(200_000);
    expect(redactText(`${long} a.b@c.test ${long}`)).toBe(`${long} [removed] ${long}`);
  });

  it('has every key in every request line, and null for a time nobody measured', () => {
    const line = requestRecord({ source: 'browser', method: 'GET', url: 'https://a.test/', outcome: 'blocked' });
    const keys =
      'type source method url status size start connect_ms wait_ms download_ms total_ms slow timing outcome reason';
    expect(Object.keys(line)).toEqual(keys.split(' '));
    expect(line).toMatchObject({ wait_ms: null, slow: null, timing: 'none' });
    const times = { start: 0, connect: 1.26, wait: 90, download: 9, total: 100.04 };
    const answer = { status: 200, headers: {}, body: Buffer.from(''), size: 0, ...times };
    expect(
      requestRecord({ source: 'browser', method: 'GET', url: 'https://a.test/', outcome: 'finished', answer }),
    ).toMatchObject({ connect_ms: 1.3, wait_ms: 90, total_ms: 100, slow: true, timing: 'guard' });
  });
});

describe('the topics', () => {
  interface Listed {
    specs?: { title: string; tests: { annotations: { type: string; description?: string }[] }[] }[];
    suites?: Listed[];
  }

  it('of every shared test are complete, in plain words and within the limits', () => {
    const report = execFileSync(process.execPath, [...CLI, '--list', '--reporter=json'], {
      cwd: WEB_DIR,
      env: { PATH: process.env.PATH, ...standInRun({ ...LOCAL, specs: sharedSpecs() }) },
      encoding: 'utf8',
    });
    const specsOf = (suite: Listed): { title: string; annotations: { type: string; description?: string }[] }[] => [
      ...(suite.specs ?? []).map(({ title, tests }) => ({ title, annotations: tests[0]!.annotations })),
      ...(suite.suites ?? []).flatMap(specsOf),
    ];
    const tests = specsOf(JSON.parse(report) as Listed);
    expect(tests.length).toBeGreaterThanOrEqual(sharedSpecs().length);
    const { topics, errors } = topicsOf(tests);
    expect(errors).toEqual([]);
    expect(catalogueErrors(loadCatalogue(), topics.values())).toEqual([]);
  });

  const catalogue = [
    { area: 'A', groups: ['One', 'Two'] },
    { area: 'B', groups: ['One'] },
  ];
  const named = (area: string, group: string, label: string) => ({
    title: label,
    annotations: [topic(area, group, label).annotation],
  });

  it('count area, group and test from 1', () => {
    const tests = [named('B', 'One', 'It works'), named('A', 'Two', 'It opens'), named('A', 'Two', 'It closes')];
    const { topics, errors } = topicsOf(tests, catalogue);
    expect(errors).toEqual([]);
    expect(tests.map((test) => topics.get(test)!.order)).toEqual([2001001, 1002001, 1002002]);
    expect(topics.get(tests[0]!)).toEqual({ area: 'B', group: 'One', label: 'It works', order: 2001001 });
  });

  it('name what is wrong', () => {
    const errorsOf = (...tests: Parameters<typeof topicsOf>[0][number][]) => topicsOf(tests, catalogue).errors;
    expect(errorsOf({ title: 'bare', annotations: [] })).toEqual([expect.stringContaining('names 0 topics')]);
    expect(errorsOf(named('B', 'Two', 'It works'))).toEqual([expect.stringContaining('does not have')]);
    expect(errorsOf(named('C', 'One', 'It works'))).toEqual([expect.stringContaining('does not have')]);
    expect(errorsOf(named('A', 'One', 'It works'), named('A', 'One', 'It works'))).toEqual([
      expect.stringContaining('twice'),
    ]);
    expect(errorsOf(named('A', 'One', `It ${'x'.repeat(LABEL_LIMIT)}`))).toEqual([expect.stringContaining('longer')]);
    for (const label of ['/login opens', 'Page login.spec.ts opens', 'Switch mac_booking is on', 'opens'])
      expect(errorsOf(named('A', 'One', label)), label).toEqual([expect.stringContaining('plain words')]);
    const eleven = Array.from({ length: 11 }, (_, index) => named('A', 'One', `Number ${index} works`));
    expect(errorsOf(...eleven)).toEqual([expect.stringContaining('11 tests')]);
    const groups = Array.from({ length: 11 }, (_, index) => `G${index}`);
    expect(catalogueErrors([{ area: 'A', groups }], [])).toHaveLength(12);
    expect(catalogueErrors([...catalogue, { area: 'A', groups: ['X', 'X'] }], [])).toEqual(
      expect.arrayContaining(['an area stands twice', '"A" has a group twice', '"A / X" has no test']),
    );
  });
});

describe('the lint rules of a shared spec', () => {
  it('refuse what goes around the request guard', async () => {
    const eslint = new ESLint({ cwd: WEB_DIR });
    const lint = async (code: string) => {
      const [result] = await eslint.lintText(`${code}\n`, { filePath: join(E2E_DIR, 'shared', 'example.spec.ts') });
      return result!.messages.map((message) => message.ruleId);
    };
    const good =
      "import { test } from '../fixtures/environment.ts';\ntest('x', async ({ page }) => void page.goto('/'));";
    expect(await lint(good)).toEqual([]);
    for (const [code, rule] of [
      ["import { test } from '@playwright/test';\ntest('x', () => {});", 'no-restricted-imports'],
      ["import { test } from '../fixtures/test.ts';\ntest('x', () => {});", 'no-restricted-imports'],
      ["import net from 'node:net';\nString(net);", 'no-restricted-imports'],
      ["await fetch('/');", 'no-restricted-globals'],
      ['process.exit();', 'no-restricted-globals'],
      ["await import('../helpers/user.ts');", 'no-restricted-syntax'],
      ["export const a = (page) => page.route('**', () => {});", 'no-restricted-syntax'],
      ['export const a = ({ browser }) => String(browser);', 'no-restricted-syntax'],
      ["export const a = { storageState: 'x' };", 'no-restricted-syntax'],
      ["export const a = (page) => page['route']('**', () => {});", 'no-restricted-syntax'],
      ['export const a = (type) => type.launch();', 'no-restricted-syntax'],
      ["export const a = (() => {}).constructor('return 1');", 'no-restricted-syntax'],
      ["new SharedWorker('/w.js');", 'no-restricted-globals'],
      ['global.fetch();', 'no-restricted-globals'],
      ["Reflect.get({}, 'x');", 'no-restricted-globals'],
      ["export const a = (page) => page[`route`]('**', () => {});", 'no-restricted-syntax'],
      ['export const a = ({ [`browser`]: b }) => String(b);', 'no-restricted-syntax'],
      ["export const a = (page) => page[`route` as 'route']('**', () => {});", 'no-restricted-syntax'],
    ] as const)
      expect(await lint(code), code).toEqual([rule]);
  });
});
