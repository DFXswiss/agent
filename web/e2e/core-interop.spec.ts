// Runtime interop of the crypto core (WCR-01, CON-02): the vector suite of tests/core/crypto/vector-suite.ts – the
// same checks Vitest runs on Node's WebCrypto – is bundled and executed in Chromium on the browser's own WebCrypto
// (X25519, Ed25519, HKDF, AES-GCM, ECDSA P-256), so a difference between the two runtimes fails here. The log vectors
// of tests/core/log/vector-suite.ts (log, events, rotation, wraps, platform log; CON-02/CON-03) run the same way. The
// page is served by request interception under an https origin (a secure context, as WebCrypto requires) with the
// hub's security headers, so the OPAQUE vectors compile the WebAssembly of `@serenity-kit/opaque` under the production
// CSP (`script-src 'self' 'wasm-unsafe-eval'`, ADR-019 as amended by ADR-563 section 11.2).
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { build, type Rolldown } from 'vite';
import { WEB_DIR } from './fixtures/env.ts';
import { SECURITY_HEADERS } from './fixtures/headers.ts';
import type { Page } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';

const ORIGIN = 'https://core-interop.test';
const SUITE = 'tests/core/crypto/vector-suite.ts';
const LOG_SUITE = 'tests/core/log/vector-suite.ts';

async function bundleSuite(entry: string): Promise<string> {
  const result = await build({
    configFile: false,
    root: WEB_DIR,
    logLevel: 'warn',
    build: {
      write: false,
      minify: false,
      target: 'es2022',
      lib: { entry, formats: ['es'], fileName: 'suite' },
      // one file: the lazily loaded OPAQUE library (`opaque.ts`) goes into the suite instead of a chunk of its own
      rolldownOptions: { output: { codeSplitting: false } },
    },
  });
  const outputs = (Array.isArray(result) ? result : [result]) as Rolldown.RolldownOutput[];
  const chunk = outputs.flatMap((out) => out.output).find((item) => item.type === 'chunk' && item.isEntry);
  return (chunk as Rolldown.OutputChunk).code;
}

interface Outcome {
  name: string;
  error: string | null;
}

/** Serves the page and `/suite.js` on the secure origin with `headers`. */
async function serve(page: Page, code: string, headers: Record<string, string> = SECURITY_HEADERS): Promise<void> {
  await page.route(`${ORIGIN}/**`, (route) =>
    new URL(route.request().url()).pathname === '/suite.js'
      ? route.fulfill({ contentType: 'text/javascript', body: code, headers })
      : route.fulfill({ contentType: 'text/html', body: '<!doctype html><title>core interop</title>', headers }),
  );
}

/** Runs the bundled suite's `runAll` in Chromium on a secure origin and returns its outcomes. */
async function runInChromium(page: Page, code: string): Promise<Outcome[]> {
  await serve(page, code);
  await page.goto(`${ORIGIN}/`);
  const result = await page.evaluate(async () => {
    const url = '/suite.js';
    const suite = await import(url);
    return { secure: isSecureContext, agent: navigator.userAgent, outcomes: await suite.runAll() };
  });
  expect(result.secure).toBe(true);
  expect(result.agent).toContain('Chrome');
  return result.outcomes as Outcome[];
}

const invalidCount = (dir: string, name: string): number =>
  (JSON.parse(readFileSync(join(WEB_DIR, '..', 'contracts', dir, `${name}.json`), 'utf8')).invalid as unknown[]).length;

test('Chromium reproduces every shared crypto vector with its own WebCrypto', async ({ page }) => {
  const outcomes = await runInChromium(page, await bundleSuite(SUITE));
  expect(outcomes.filter((outcome) => outcome.error !== null)).toEqual([]);
  // exactly the checks Vitest runs: one positive check per consumed file plus one per negative vector of those files
  const consumed = outcomes.filter((o) => o.name.endsWith(': positive vectors')).map((o) => o.name.split(':')[0]!);
  const negatives = consumed.reduce(
    (total, name) => total + invalidCount(name === 'title' ? 'tasks' : 'vectors', name),
    0,
  );
  // the 23 files of `CONSUMED` and the title cases (the same list `tests/core/crypto/vectors.test.ts` runs in Node)
  expect(consumed.length).toBe(24);
  // the live frames of the platform browser (KOR-44): HKDF, seal and open with Chromium's AES-GCM
  expect(consumed).toContain('browserframe');
  // the agent vault (ADR-904 S1e): its items sealed and opened with Chromium's WebCrypto
  expect(consumed).toContain('vault');
  // the direct messages between members (ADR-1050): sealed and opened with Chromium's WebCrypto
  expect(consumed).toContain('direct-message');
  // the attachments of prompts (ADR-109): sealed and opened with Chromium's AES-GCM
  expect(consumed).toContain('attachment');
  // the sign-in methods (ADR-563): OPAQUE in WebAssembly under the hub CSP, the access key and method_sig
  expect(consumed).toEqual(expect.arrayContaining(['opaque', 'access-key', 'method']));
  expect(outcomes.length).toBe(consumed.length + negatives);
});

test('the hub CSP lets same-origin scripts compile WebAssembly, a CSP without wasm-unsafe-eval does not', async ({
  page,
  cspViolations,
}) => {
  // the smallest module: the magic number and version 1
  const compile = `export const compile = () => WebAssembly.compile(new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0])).then(
    () => 'compiled', (error) => String(error.name));`;
  await serve(page, compile);
  await page.goto(`${ORIGIN}/`);
  const allowed = await page.evaluate(async () => (await import('/suite.js' as string)).compile());
  expect(allowed).toBe('compiled');
  const strict = { 'Content-Security-Policy': "default-src 'none'; script-src 'self'" };
  const other = await page.context().newPage();
  await serve(other, compile, strict);
  await other.goto(`${ORIGIN}/`);
  const refused = await other.evaluate(async () => (await import('/suite.js' as string)).compile());
  expect(refused).toBe('CompileError');
  // the refusal is a reported violation of `script-src`; nothing else was reported
  await expect.poll(() => cspViolations.length).toBeGreaterThan(0);
  expect(cspViolations.map((violation) => violation.directive).filter((name) => name !== 'script-src')).toEqual([]);
  cspViolations.splice(0);
  await other.close();
});

test('Chromium reproduces every log vector with its own WebCrypto', async ({ page }) => {
  const outcomes = await runInChromium(page, await bundleSuite(LOG_SUITE));
  expect(outcomes.filter((outcome) => outcome.error !== null)).toEqual([]);
  // exactly the checks Vitest runs: one positive check per log file plus one per negative vector of those files
  const files = ['log', 'log-events', 'log-rotation', 'log-wraps', 'platform-log'];
  const consumed = outcomes.filter((o) => o.name.endsWith(': positive vectors')).map((o) => o.name.split(':')[0]!);
  expect(consumed.sort()).toEqual(files);
  const negatives = files.reduce((total, name) => total + invalidCount('vectors', name), 0);
  expect(negatives).toBeGreaterThan(0);
  expect(outcomes.length).toBe(files.length + negatives);
});
