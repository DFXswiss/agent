// Locations, ports and lanes of the Playwright suite. The hub test server listens on WP_PORT_BASE+2 when the work
// package environment is set (ADR-027 section 7), else on WEB_E2E_PORT or 8790; every further lane takes two ports
// above the performance servers (decisions/HOT-21.md).
import { existsSync, readdirSync } from 'node:fs';
import { matchesGlob } from 'node:path';
import { fileURLToPath } from 'node:url';

export const WEB_DIR = fileURLToPath(new URL('../../', import.meta.url));
export const STATIC_DIR = fileURLToPath(new URL('../../../src/agent_hub/static/', import.meta.url));
export const PROBE_DIR = fileURLToPath(new URL('../.probe/', import.meta.url));

export function e2ePort(env: NodeJS.ProcessEnv = process.env): number {
  if (env.WP_PORT_BASE) return Number(env.WP_PORT_BASE) + 2;
  return Number(env.WEB_E2E_PORT ?? 8790);
}

export const PORT = e2ePort();
export const ORIGIN = `http://localhost:${PORT}`;
/** Static server of the style-injection probe page (same headers as the hub), next to the hub port. */
export const PROBE_PORT = PORT + 1;
export const PROBE_ORIGIN = `http://localhost:${PROBE_PORT}`;
/** The device double of the suite (scripts/hub_test_director.py, decision WEB-04), next to the probe server. */
export const DIRECTOR_PORT = PORT + 2;
/** `e2e/performance.spec.ts` serves its gzip builds on the three ports after the device double. */
const LANE_BASE = 6;

/**
 * Lanes (decisions/HOT-21.md): a lane is a hub test server of its own – own database, device double, community keeper
 * and port pair – so the projects of different lanes run at the same time without seeing each other's devices, users
 * or data. `main` is the hub of every project not listed here.
 */
export const PROJECT_LANES: Readonly<Record<string, string>> = {
  volume: 'volume',
  'volume-mobile': 'volume-mobile',
  'mobile-devices': 'mobile-devices',
  'mobile-iphone-devices': 'mobile-iphone-devices',
  'attention-volume': 'attention-volume',
  devices: 'devices',
};
export const LANES: readonly string[] = ['main', ...new Set(Object.values(PROJECT_LANES))];
/** The lanes of the volume gate: their founder holds the community key (no keeper), their data set is cached. */
export const VOLUME_LANES: readonly string[] = ['volume', 'volume-mobile'];

/** The cache of the volume data set (`scripts/hub_test_volume_cache.py`): WEB_E2E_VOLUME_CACHE, else below
 *  `node_modules/.cache` of the web tree. */
export function volumeCache(env: NodeJS.ProcessEnv = process.env): string {
  return env.WEB_E2E_VOLUME_CACHE || `${WEB_DIR}node_modules/.cache/volume-data`;
}
/** The lane of the worker's project (set by the worker fixture `lane`, `fixtures/test.ts`). */
export const LANE_VARIABLE = 'WEB_E2E_LANE';

/** The temporary directories of the release gate's trusted configuration by lane, as JSON (set by the global setup,
 *  which made them and started each lane's test hub with its own). */
export const RELEASE_TRUST_VARIABLE = 'WEB_E2E_RELEASE_TRUST_DIRS';

/** The lane's temporary directory of the release gate's trusted configuration (ADR-1821): a spec writes its
 *  `allowed_signers`, `device_sig.pub` and `target` there; the lane's test hub reads no other trust. */
export function releaseTrustDir(lane: string, env: NodeJS.ProcessEnv = process.env): string {
  const dirs = JSON.parse(env[RELEASE_TRUST_VARIABLE] ?? '{}') as Record<string, string>;
  const dir = dirs[lane];
  if (dir === undefined) throw new Error(`no release trust directory for the lane ${lane}`);
  return dir;
}

export const laneOf = (project: string): string => PROJECT_LANES[project] ?? 'main';

/** The hub port of a lane: `main` on `port`, lane n (1, 2, …) on `port + 6 + 2 (n - 1)`. */
export function lanePort(lane: string, port = PORT): number {
  const index = LANES.indexOf(lane);
  if (index < 0) throw new Error(`unknown lane ${lane}`);
  return index === 0 ? port : port + LANE_BASE + 2 * (index - 1);
}

/** The device double of a lane: next to the probe server for `main`, else the port after the lane's hub. */
export const laneDirectorPort = (lane: string, port = PORT): number =>
  lane === 'main' ? port + 2 : lanePort(lane, port) + 1;

export const laneOrigin = (lane: string): string => `http://localhost:${lanePort(lane)}`;

/** The device double of the current worker's lane (`main` outside a worker of a lane project). */
export function directorOrigin(env: NodeJS.ProcessEnv = process.env): string {
  return `http://127.0.0.1:${laneDirectorPort(env[LANE_VARIABLE] ?? 'main')}`;
}

/**
 * The projects of the time to interactive (`TIME_TO_INTERACTIVE` of playwright.config.ts, HOT-21 point 1): they depend
 * on every other project, so naming one runs the whole suite before it, unless `--no-deps`.
 */
export const isAfterSuite = (project: string): boolean => /^performance(-|$)/i.test(project);

type Patterns = string | RegExp | readonly (string | RegExp)[];

/** A project of the Playwright configuration, as far as the choice of its lane reads it. */
export interface LaneProject {
  readonly name?: string;
  readonly testMatch?: Patterns;
  readonly testIgnore?: Patterns;
}

/** The options of a run that take no value; a value behind any other one may be that option's own. */
const FLAGS: readonly string[] = ['--no-deps', '--headed'];

/** The names behind `--project`: like Playwright, it takes every following value up to the next option. The other values
 *  that are no option are `rest`; `open` says that one of them may be the value of the option before it. */
function argumentsOf(argv: readonly string[]): { named: string[]; rest: string[]; open: boolean } {
  const named: string[] = [];
  const rest: string[] = [];
  let open = false;
  let option = '';
  for (const arg of argv.slice(argv.indexOf('test') + 1)) {
    if (arg.startsWith('--project=')) named.push(arg.slice('--project='.length));
    if (arg.startsWith('-')) option = arg.includes('=') || FLAGS.includes(arg) ? '' : arg;
    else if (option === '--project') named.push(arg);
    else {
      rest.push(arg);
      open ||= option !== '';
    }
  }
  return { named, rest, open };
}

/** Every spec file of the suite, from `web/`. */
const specFiles = (): string[] =>
  readdirSync(`${WEB_DIR}e2e`, { recursive: true, encoding: 'utf8' })
    .filter((name) => name.endsWith('.spec.ts'))
    .map((name) => `e2e/${name}`);

/** The spec files the values `rest` of a command name, each read as Playwright does: a pattern of the whole path, with
 *  `:line` or `:line:column` behind it. Null when one of them is no spec file (a directory): then the files of the run
 *  are not known here. */
function filesNamed(rest: readonly string[]): string[] | null {
  const names = rest.map((arg) => arg.replace(/(:\d+){1,2}$/, ''));
  if (!names.length || !names.every((name) => name.endsWith('.spec.ts'))) return null;
  const patterns = names.map((name) => new RegExp(name, 'i'));
  return specFiles().filter((file) => patterns.some((pattern) => pattern.test(WEB_DIR + file)));
}

/** Whether one of `patterns` fits `file`; like Playwright, a pattern without a directory fits in every one. */
const fits = (patterns: Patterns, file: string): boolean =>
  [patterns]
    .flat()
    .some((pattern) =>
      typeof pattern === 'string'
        ? matchesGlob(file, pattern.startsWith('**/') ? pattern : `**/${pattern}`)
        : pattern.test(file),
    );

/**
 * The lanes a run needs: those of the projects named with `--project`, whose names are matched without regard to case.
 * Without one or with a pattern every project counts; a project that runs after the suite (`isAfterSuite`) brings every
 * lane, unless `--no-deps`. When the command names spec files, but no pattern of projects, and `projects` is given,
 * only the projects that hold one of these files count: each hub keeps at least 21 connections to PostgreSQL open, so
 * five of them, one for each named project and `main`, exceed the 100 a server admits by default.
 */
export function lanesOf(argv: readonly string[], projects: readonly LaneProject[] = []): string[] {
  const { named, rest, open } = argumentsOf(argv);
  const suiteBefore = (names: readonly string[]) => !argv.includes('--no-deps') && names.some(isAfterSuite);
  if (suiteBefore(named) || named.some((project) => project.includes('*'))) return [...LANES];
  const lower = named.map((project) => project.toLowerCase());
  const files = projects.length && !open ? filesNamed(rest) : null;
  if (!files && !named.length) return [...LANES];
  const holders = files
    ? projects
        .filter(({ testMatch = '*.spec.ts', testIgnore = [] }) =>
          files.some((file) => fits(testMatch, file) && !fits(testIgnore, file)),
        )
        .map(({ name = '' }) => name)
        .filter((name) => !named.length || lower.includes(name.toLowerCase()))
    : lower;
  if (suiteBefore(holders)) return [...LANES];
  const needed = holders.map(laneOf);
  return LANES.filter((lane) => needed.includes(lane));
}
export const REPO_DIR = fileURLToPath(new URL('../../../', import.meta.url));

/** Python with agent_hub installed: WEB_E2E_PYTHON, else the repository's .venv, else python3 on PATH. */
export function hubPython(env: NodeJS.ProcessEnv = process.env, venv = `${REPO_DIR}.venv/bin/python`): string {
  if (env.WEB_E2E_PYTHON) return env.WEB_E2E_PYTHON;
  return existsSync(venv) ? venv : 'python3';
}
export { TEST_ROOT_KEY } from '../../build/manifest.ts';
