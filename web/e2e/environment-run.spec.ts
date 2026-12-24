// A run against a running system (07-testing.md section 6.1), proven in `ci`: the versioned shared specs pass in the run
// mode against the hub of this suite, and the request guard stops everything else against a local server, before it leaves.
// The runs are processes of their own, as on the machine of the live check, and reach loopback addresses only.
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { expect, test } from './fixtures/test.ts';
import {
  E2E_DIR,
  loadAllowedRequests,
  refusal,
  sharedSpecs,
  type AllowedRequest,
} from './fixtures/test-environments.ts';
import { WEB_DIR } from './fixtures/env.ts';

type Line = Record<string, unknown> & { type: string };

interface Configuration {
  readonly origin: string;
  readonly specs: readonly string[];
  readonly allowed?: readonly AllowedRequest[];
}

/** One run with a test-only configuration: its exit code and the lines of its log. */
async function runOn(configuration: Configuration): Promise<{ code: number | null; log: Line[]; text: string }> {
  const dir = mkdtempSync(join(tmpdir(), 'environment-run-'));
  try {
    const file = join(dir, 'run.json');
    writeFileSync(file, JSON.stringify({ specsDir: E2E_DIR, outputDir: join(dir, 'results'), ...configuration }));
    const { PATH, HOME, PLAYWRIGHT_BROWSERS_PATH } = process.env;
    const child = spawn(
      process.execPath,
      ['node_modules/@playwright/test/cli.js', 'test', '-c', 'playwright.environments.config.ts'],
      {
        cwd: WEB_DIR,
        // nothing of this suite's own environment
        env: {
          PATH,
          HOME,
          ...(PLAYWRIGHT_BROWSERS_PATH !== undefined && { PLAYWRIGHT_BROWSERS_PATH }),
          E2E_RUN_ENVIRONMENT: 'stand-in',
          E2E_ENVIRONMENT_TEST_CONFIG: file,
        },
        stdio: ['ignore', 'pipe', 'pipe'],
      },
    );
    let text = '';
    let errors = '';
    child.stdout.on('data', (chunk: Buffer) => (text += chunk.toString()));
    child.stderr.on('data', (chunk: Buffer) => (errors += chunk.toString()));
    const code = await new Promise<number | null>((resolve) => child.once('close', resolve));
    expect(text, errors).toContain('"type":"run"');
    const log = text
      .trim()
      .split('\n')
      .map((line) => JSON.parse(line) as Line);
    return { code, log, text };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

const of = (log: Line[], type: string): Line[] => log.filter((line) => line.type === type);

test.beforeEach(({ browserName: _browserName }, info) => {
  test.skip(info.project.name !== 'desktop', 'a run has one browser profile');
  test.setTimeout(300_000);
});

test('every shared spec passes in the run mode with the versioned list of requests', async ({ baseURL }) => {
  const { code, log } = await runOn({ origin: baseURL!, specs: sharedSpecs() });
  const run = of(log, 'run')[0]!;
  expect(run.problems).toEqual([]);
  expect(of(log, 'test').filter((line) => line.result !== 'passed')).toEqual([]);
  expect([code, run.result]).toEqual([0, 'passed']);
  expect(run.app_version).toEqual({ version: expect.any(String), commit: expect.any(String) });
  expect(run.api_version).toEqual({ version: expect.any(String), commit: expect.any(String) });
  const tests = of(log, 'test');
  expect(new Set(tests.map((line) => line.file)).size).toBe(sharedSpecs().length);
  for (const line of tests)
    expect(line.topic, String(line.test)).toEqual({
      area: expect.any(String),
      group: expect.any(String),
      label: expect.any(String),
      order: expect.any(Number),
    });
  const requests = of(log, 'request');
  expect(new Set(requests.map((line) => new URL(String(line.url)).origin))).toEqual(new Set([baseURL]));
  // every answered request has the waiting time the guard measured
  for (const line of requests.filter((entry) => entry.outcome === 'finished'))
    expect(line.wait_ms, String(line.url)).toEqual(expect.any(Number));
  // every listed request is one a shared test sends
  const unused = loadAllowedRequests().filter(
    (entry) =>
      !requests.some(
        ({ method, url }) =>
          refusal({ name: '', origin: baseURL!, allowed: [entry] }, String(method), String(url)) === null,
      ),
  );
  expect(unused).toEqual([]);
});

test('the request guard stops everything else before it leaves, logs it and fails the test', async ({
  browserName: _browserName,
}) => {
  const received: string[] = [];
  const server = createServer((request, response) => {
    received.push(`${request.method} ${request.url}`);
    if (request.url === '/moved') return void response.writeHead(302, { location: '/page' }).end();
    if (request.url === '/away') return void response.writeHead(302, { location: '/unlisted' }).end();
    if (request.url === '/v1/health') return void response.end('{"version":"1","commit":"abc"}');
    if (request.url === '/build-manifest.json') return void response.end('{"version":"1","commit":"abc"}');
    response.writeHead(200, { 'content-type': 'text/html' }).end('<title>page</title>');
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  try {
    const paths = ['/page', '/moved', '/away', '/v1/health', '/build-manifest.json'];
    const { code, log, text } = await runOn({
      origin,
      specs: ['environment-checks/guard.check.ts'],
      allowed: paths.map((path) => ({ method: 'GET', path, why: 'a check of the guard' })),
    });
    expect(code).toBe(1);
    expect(of(log, 'run')[0]).toMatchObject({ result: 'failed', api_version: { version: '1', commit: 'abc' } });
    const results = Object.fromEntries(
      of(log, 'test').map((line) => [String(line.test).split(' > ').at(-1), line.result]),
    );
    const errors = of(log, 'test').map((line) => `${String(line.test)}: ${String(line.error)}`);
    // the guard fails them, but the last one, which a locked member stops
    expect.soft(errors.slice(1, -1).filter((error) => !error.includes('stopped by the request guard'))).toEqual([]);
    expect.soft(errors.at(-1)).toContain('route() is not allowed in a run');
    expect.soft(results, errors[0]).toEqual({
      'reads and follows a listed redirect': 'passed',
      'another host': 'failed',
      'a write': 'failed',
      'an unlisted path': 'failed',
      'a redirect to an unlisted path': 'failed',
      'a WebSocket': 'failed',
      'an event stream': 'failed',
      'the request fixture': 'failed',
      'a connection of its own': 'failed',
      'routing of its own': 'failed',
    });
    const blocked = of(log, 'request').filter((line) => line.outcome === 'blocked');
    const addresses = blocked.map((line) => `${line.source} ${line.method} ${String(line.url).replace(origin, '')}`);
    expect
      .soft(addresses)
      .toEqual([
        'browser GET https://example.org/?token=%5Bremoved%5D',
        'browser POST /page',
        'browser GET /unlisted',
        'browser GET /unlisted',
        `browser GET ${origin.replace('http', 'ws')}/live`,
        'browser GET /v1/events',
        'request GET /unlisted',
        `node null ${origin.replace('http://', '')}`,
      ]);
    // nothing else reached the server, and the secret stands nowhere in the log
    expect(received.filter((line) => !paths.some((path) => line === `GET ${path}`))).toEqual([]);
    expect(text).not.toContain('hidden-value');
    expect(of(log, 'console').map((line) => line.text)).toContain('said on the page');
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
