// Where the shared specs of `e2e/shared/` run, and what a run against a running system may do (07-testing.md section 6.1).
//
// `web/test-environments.json` has one line per shared spec with the places `ci` (the suite of playwright.config.ts) and
// `dev`, `stg`, `prd` (the running systems, playwright.environments.config.ts). `web/allowed-requests.json` names the
// only requests a run there sends, all of them reads of the environment's own origin. Nothing here opens a connection or
// needs a browser; `tests/build/live-check.test.ts` holds the versioned files to these checks.
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { isAbsolute, join } from 'node:path';
import { WEB_DIR } from './env.ts';

export const PLACES = ['ci', 'dev', 'stg', 'prd'] as const;
export type Place = (typeof PLACES)[number];
export type SpecPlaces = Record<Place, boolean>;

/** One origin each for the pages and the Agent API; the branch each one runs is develop, staging and main. */
export const REAL_ENVIRONMENTS = {
  dev: 'https://dev-agent.dfx.swiss',
  stg: 'https://stg-agent.dfx.swiss',
  prd: 'https://agent.dfx.swiss',
} as const;
export type RealEnvironment = keyof typeof REAL_ENVIRONMENTS;

const isRealEnvironment = (name: string): name is RealEnvironment => Object.hasOwn(REAL_ENVIRONMENTS, name);
const isRecord = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);

/** The exit code of a run in which no spec is switched on: no test ran, so nothing passed. */
export const NOTHING_SWITCHED_ON_EXIT_CODE = 3;

export const E2E_DIR = join(WEB_DIR, 'e2e');
export const SHARED_DIR = 'shared';
const LIST = 'web/test-environments.json';
const ALLOWED = 'web/allowed-requests.json';

/** The shared specs that exist, as `web/test-environments.json` names them. */
export function sharedSpecs(): string[] {
  return readdirSync(join(E2E_DIR, SHARED_DIR))
    .filter((name) => name.endsWith('.spec.ts'))
    .map((name) => `${SHARED_DIR}/${name}`)
    .sort();
}

// ---------------------------------------------------------------------------------------------------------------------
// web/test-environments.json
// ---------------------------------------------------------------------------------------------------------------------

/** What a run takes for a shared spec without its line. */
export const CI_ONLY: Readonly<SpecPlaces> = { ci: true, dev: false, stg: false, prd: false };

/** The line of one spec as the file writes it. */
export const entryLine = (spec: string, places: SpecPlaces = CI_ONLY): string =>
  `  ${JSON.stringify(spec)}: { ${PLACES.map((place) => `"${place}": ${places[place]}`).join(', ')} }`;

const ENTRY_LINE =
  /^ {2}"([^"\\]+)": \{ "ci": (true|false), "dev": (true|false), "stg": (true|false), "prd": (true|false) \},?$/;

export interface TestEnvironmentsCheck {
  readonly entries: Map<string, SpecPlaces>;
  /** What stops a run and fails the light check. */
  readonly errors: string[];
  /** The shared specs without a line: a run takes them as `CI_ONLY`, the light check fails. */
  readonly missing: string[];
}

/** Checks the text of `web/test-environments.json` against the shared specs that exist. */
export function checkTestEnvironments(text: string, specs: readonly string[]): TestEnvironmentsCheck {
  const entries = new Map<string, SpecPlaces>();
  const errors: string[] = [];
  try {
    if (!isRecord(JSON.parse(text))) errors.push(`${LIST} must be one object with one line per shared spec`);
  } catch (error) {
    errors.push(`${LIST} is no valid JSON: ${(error as Error).message}`);
  }
  // read line by line: JSON.parse would keep only the last of two lines with one name
  let previous = '';
  for (const [index, line] of text.split('\n').entries()) {
    if (['', '{', '}'].includes(line.trim())) continue;
    const match = ENTRY_LINE.exec(line);
    if (match === null) {
      errors.push(`${LIST} line ${index + 1} is not one spec on one line, as in ${entryLine('shared/<name>.spec.ts')}`);
      continue;
    }
    const [, name, ...values] = match as unknown as [string, string, string, string, string, string];
    if (entries.has(name)) errors.push(`${LIST} names "${name}" twice`);
    else if (name < previous) errors.push(`${LIST}: "${name}" must stand before "${previous}" (order of the names)`);
    previous = name;
    const [ci, dev, stg, prd] = values.map((value) => value === 'true') as [boolean, boolean, boolean, boolean];
    entries.set(name, { ci, dev, stg, prd });
    // the suite runs every spec of its folder, so no shared spec can leave it
    if (!ci) errors.push(`${LIST}: "${name}" sets ci to false, but a shared spec always runs in ci`);
    if (!specs.includes(name)) errors.push(`${LIST} has a line for "${name}", but web/e2e/${name} does not exist`);
  }
  return { entries, errors, missing: specs.filter((spec) => !entries.has(spec)) };
}

/** The list as a run takes it: a missing line is `ci` only, with a notice; every other error stops the run. */
export function loadRunTestEnvironments(
  text = readFileSync(join(WEB_DIR, 'test-environments.json'), 'utf8'),
  specs = sharedSpecs(),
): { entries: Map<string, SpecPlaces>; notices: string[] } {
  const { entries, errors, missing } = checkTestEnvironments(text, specs);
  if (errors.length > 0) throw new Error(`${LIST} is not correct:\n- ${errors.join('\n- ')}`);
  for (const spec of missing) entries.set(spec, { ...CI_ONLY });
  const notices = missing.map(
    (spec) => `Notice: ${LIST} has no line for ${spec}, so it runs in ci only. Add:\n${entryLine(spec)}`,
  );
  return { entries, notices };
}

// ---------------------------------------------------------------------------------------------------------------------
// web/allowed-requests.json
// ---------------------------------------------------------------------------------------------------------------------

export interface AllowedRequest {
  readonly method: 'GET' | 'HEAD';
  /** The path, or everything below a folder with `/*` at its end; the query is not part of it. */
  readonly path: string;
  readonly why: string;
}

/** The errors of a list of allowed requests: reads only, one path each, with its reason. */
export function allowedListErrors(list: unknown): string[] {
  if (!Array.isArray(list)) return [`${ALLOWED} must be a list`];
  return list.flatMap((entry: unknown, index) => {
    const at = `${ALLOWED}[${index}]`;
    if (!isRecord(entry) || Object.keys(entry).sort().join() !== 'method,path,why')
      return [`${at} must have exactly method, path and why (the host is always the environment's own)`];
    const errors: string[] = [];
    if (entry.method !== 'GET' && entry.method !== 'HEAD') errors.push(`${at}: only GET and HEAD are allowed`);
    if (typeof entry.path !== 'string' || !/^\/(?!\/)[^?#*]*$|^\/[^?#*]+\/\*$/.test(entry.path))
      errors.push(`${at}: the path starts with / and has no query and no wildcard but a last /*`);
    if (typeof entry.why !== 'string' || entry.why.trim() === '') errors.push(`${at}: why says what it reads`);
    return errors;
  });
}

export function loadAllowedRequests(
  text = readFileSync(join(WEB_DIR, 'allowed-requests.json'), 'utf8'),
): AllowedRequest[] {
  const list: unknown = JSON.parse(text);
  const errors = allowedListErrors(list);
  if (errors.length > 0) throw new Error(`${ALLOWED} is not correct:\n- ${errors.join('\n- ')}`);
  return list as AllowedRequest[];
}

/** Why `run` does not send this request, or null when it does: the environment's own origin, a listed read. */
export function refusal(run: Pick<EnvironmentRun, 'name' | 'origin' | 'allowed'>, method: string, url: string) {
  const target = URL.canParse(url) ? new URL(url) : null;
  if (target?.origin !== run.origin)
    return `another host than ${run.origin}: the pages use the Agent API of their own origin only`;
  const listed = run.allowed.some(
    (entry) =>
      entry.method === method &&
      (entry.path.endsWith('/*')
        ? target.pathname.startsWith(entry.path.slice(0, -1))
        : target.pathname === entry.path),
  );
  return listed ? null : `not in the allowed requests (${ALLOWED})`;
}

// ---------------------------------------------------------------------------------------------------------------------
// What the log of a run holds
// ---------------------------------------------------------------------------------------------------------------------

const SENSITIVE_WORDS =
  'token|session|secret|passw|otp|pin|code|sig|key|auth|jwt|cookie|mail|credential|iban|address|invite';
const SENSITIVE_NAME = new RegExp(SENSITIVE_WORDS, 'i');
export const REMOVED = '[removed]';
/** A sensitive name (also inside a longer one, in brackets or quoted) with its `=`, `:` or `=>`, also encoded. */
const SENSITIVE_SEPARATOR = new RegExp(
  `(?:${SENSITIVE_WORDS})(?:[A-Za-z0-9_.\\[\\]-]|%5[BD])*(?:\\s|\\\\?["'\`]|%22)*(?:=>|[=:]|%3[AD])[ \\t]*`,
  'i',
);
const ADDRESS_IN_TEXT = /(?:https?|wss?):\/\/[^\s"'<>)]+/gi;

/**
 * Values that are sensitive under any name: Bearer and Basic values, JWTs and mail addresses, also encoded. A mail address
 * is looked for from the start of a word only, together with the ones joined to it (`a@b.ch%2Cc@d.ch`), so a long word
 * is read once and not from each of its letters.
 */
const redactValues = (text: string): string =>
  text
    .replace(/\b(Bearer|Basic)(?:\s|%20|\+)+[A-Za-z0-9._~+/=%-]+/gi, `$1 ${REMOVED}`)
    .replace(/\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)?/g, REMOVED)
    .replace(/(?<![\w.%+-])(?:[\w.%+-]+(?:@|%40)[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})+/gi, REMOVED);

/** The address without user, password, fragment and the values that may carry a secret. */
export function redactUrl(raw: string): string {
  if (!URL.canParse(raw)) return redactText(raw);
  const url = new URL(raw);
  url.username = '';
  url.password = '';
  url.hash = '';
  for (const name of new Set(url.searchParams.keys()))
    if (SENSITIVE_NAME.test(name) || url.searchParams.getAll(name).some((value) => redactText(value) !== value))
      url.searchParams.set(name, REMOVED);
  return redactValues(url.toString());
}

/**
 * A free text (an error, a console message, a step title): everything from the first sensitive name with a separator to
 * the end is replaced; addresses before it pass `redactUrl`; the values of `redactValues` are replaced everywhere.
 */
export function redactText(text: string): string {
  const first = SENSITIVE_SEPARATOR.exec(text);
  const kept = first ? text.slice(0, first.index + first[0].length) : text;
  const clean = kept.replace(ADDRESS_IN_TEXT, (address, at: number) =>
    // an address the cut goes through ends at the sensitive name: only its user and password are left to remove
    first && at + address.length >= kept.length
      ? address.replace(/^((?:https?|wss?):\/\/)[^/@\s]*@/i, '$1')
      : URL.canParse(address)
        ? redactUrl(address)
        : address,
  );
  return redactValues(`${clean}${first ? REMOVED : ''}`);
}

/** The line of a request no route of the guard saw when its test ended. */
export function unroutedFields(run: Pick<EnvironmentRun, 'name' | 'origin' | 'allowed'>, method: string, url: string) {
  const sent = { source: 'browser', method, url } as const;
  // a page closed while it loads; had the request left the browser, the refusing proxy would have reported it
  return refusal(run, method, url) === null
    ? ({ ...sent, outcome: 'aborted', reason: 'the page closed before the guard sent it' } as const)
    : ({ ...sent, outcome: 'unchecked', reason: "the browser sent it without the guard's route" } as const);
}

/** The attachment that carries the log of one test from `environment-guard.ts` to the reporter. */
export const ENVIRONMENT_LOG = 'environment-log';
/** A slower request is marked `slow`. The run asserts no limit: the binding one is measured at the hub (ADR-1191). */
export const SLOW_MS = 100;

export type LogRecord = { type: string } & Record<string, unknown>;

export interface RequestFields {
  /** The browser, the `request` fixture, the reporter (the versions), or the test code past the guard (`node`). */
  readonly source: 'browser' | 'request' | 'reporter' | 'node';
  readonly method: string | null;
  readonly url: string | null;
  readonly outcome: 'finished' | 'failed' | 'aborted' | 'timed_out' | 'blocked' | 'unchecked' | 'unfinished';
  readonly reason?: string | null;
  /** The answer with the guard's own times; absent when there is none. */
  readonly answer?: Answer;
}

export interface Answer {
  readonly status: number;
  readonly headers: Record<string, string>;
  readonly body: Buffer;
  /** Bytes on the wire. */
  readonly size: number;
  readonly start: number;
  readonly connect: number | null;
  /** From the sent request to the first byte of the answer. */
  readonly wait: number | null;
  readonly download: number;
  readonly total: number;
}

const ms = (value: number | null | undefined): number | null =>
  value === null || value === undefined ? null : Math.round(value * 10) / 10;

/** One line per request, always with every key; a time nobody measured is null. */
export function requestRecord({ source, method, url, outcome, reason, answer }: RequestFields): LogRecord {
  return {
    type: 'request',
    source,
    method,
    url: url === null ? null : redactUrl(url),
    status: answer?.status ?? null,
    size: answer?.size ?? null,
    start: answer ? new Date(answer.start).toISOString() : null,
    connect_ms: ms(answer?.connect),
    wait_ms: ms(answer?.wait),
    download_ms: ms(answer?.download),
    total_ms: ms(answer?.total),
    slow: answer ? answer.total > SLOW_MS : null,
    timing: answer ? 'guard' : 'none',
    outcome,
    reason: reason ? redactText(reason) : null,
  };
}

// ---------------------------------------------------------------------------------------------------------------------
// The run
// ---------------------------------------------------------------------------------------------------------------------

export interface EnvironmentRun {
  /** dev, stg, prd, or the name of a test-only configuration. */
  readonly name: string;
  readonly origin: string;
  readonly specsDir: string;
  /** The specs of the run, relative to `specsDir`. */
  readonly specs: readonly string[];
  readonly allowed: readonly AllowedRequest[];
  readonly outputDir: string;
  /** How long a request may stay without a sign of an answer. */
  readonly timeoutMs: number;
  /** The most anonymous API requests the run sends in any `windowMs`; null: no pace (`environment-pace.ts`). */
  readonly pace: { readonly requests: number; readonly windowMs: number } | null;
}

const TIMEOUT_MS = 30_000;
/** Two thirds of what the hub allows a source: 30 a minute (`agent_hub/http/limits.py`). */
const PACE = { requests: 20, windowMs: 60_000 };

/** The run named by E2E_RUN_ENVIRONMENT; a missing or unknown name stops it before anything is sent. */
export function resolveEnvironmentRun(env: NodeJS.ProcessEnv): EnvironmentRun {
  const name = env.E2E_RUN_ENVIRONMENT ?? '';
  const testConfig = env.E2E_ENVIRONMENT_TEST_CONFIG;
  if (isRealEnvironment(name)) {
    if (testConfig) throw new Error(`E2E_ENVIRONMENT_TEST_CONFIG never runs as ${name}`);
    const { entries } = loadRunTestEnvironments();
    return {
      name,
      origin: REAL_ENVIRONMENTS[name],
      specsDir: E2E_DIR,
      specs: [...entries].filter(([, places]) => places[name]).map(([spec]) => spec),
      allowed: loadAllowedRequests(),
      outputDir: join(WEB_DIR, 'environment-results', name),
      timeoutMs: TIMEOUT_MS,
      pace: PACE,
    };
  }
  if (name === '' || name === 'ci' || !testConfig)
    throw new Error(
      `Set E2E_RUN_ENVIRONMENT to dev, stg or prd (it is ${JSON.stringify(name)}); there is no default, and ci is ` +
        'the suite of playwright.config.ts',
    );
  return testOnlyRun(name, JSON.parse(readFileSync(testConfig, 'utf8')));
}

/**
 * A test-only configuration (E2E_ENVIRONMENT_TEST_CONFIG, a JSON file with the fields of `EnvironmentRun`), so the suite
 * proves the run mode against a local server: a loopback origin only, and `allowed` is the versioned list when absent.
 */
function testOnlyRun(name: string, config: unknown): EnvironmentRun {
  const { origin, specsDir, specs, outputDir, allowed, timeoutMs, pace } = config as Partial<EnvironmentRun>;
  const errors = allowed === undefined ? [] : allowedListErrors(allowed);
  if (!/^http:\/\/(localhost|127\.0\.0\.1):\d+$/.test(origin ?? '')) errors.push('origin must be a loopback origin');
  if (!isAbsolute(specsDir ?? '') || !existsSync(specsDir!)) errors.push('specsDir must be an existing directory');
  if (!isAbsolute(outputDir ?? '')) errors.push('outputDir must be an absolute directory');
  if (!Array.isArray(specs)) errors.push('specs must be a list');
  if (errors.length > 0) throw new Error(`The test-only configuration is not correct:\n- ${errors.join('\n- ')}`);
  return {
    name,
    origin: origin!,
    specsDir: specsDir!,
    specs: specs!,
    outputDir: outputDir!,
    allowed: allowed ?? loadAllowedRequests(),
    timeoutMs: timeoutMs ?? TIMEOUT_MS,
    pace: pace ?? null,
  };
}
