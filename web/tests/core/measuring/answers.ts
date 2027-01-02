// Answers of `GET /v1/orgs/{org}/measuring-runs` in the form of the API contract, for the tests of the page.
export const TASK = '0190f000-0000-7000-8000-00000000aa01';
export const RUN = '0190f000-0000-7000-8000-00000000bb01';
export const OLDER = '0190f000-0000-7000-8000-00000000bb02';
export const OLDEST = '0190f000-0000-7000-8000-00000000bb03';

type Json = Record<string, unknown>;

export const runRow = (id: string, over: Json = {}): Json => ({
  id,
  repo: 'dfxswiss/front-api',
  alias: null,
  head: 'a1b2c3d4'.padEnd(40, '0'),
  night: '2026-12-27',
  started_by: null,
  state: 'done',
  reason: null,
  stopped_by: null,
  number: 141,
  created_at: '2026-12-27T01:00:00.000Z',
  ended_at: '2026-12-27T05:00:00.000Z',
  vms: { waiting: 0, placed: 0, done: 5, unfinished: 0 },
  rows: { total: 24, passed: 22, failed: 2 },
  ...over,
});

/** A night without a run of a measured repository. */
export const nightRow = (id: string, over: Json = {}): Json => ({
  id,
  repo: 'dfxswiss/front-api',
  alias: null,
  night: '2026-12-26',
  reason: 'no_pass',
  ...over,
});

/** A row of develop that needs a person. */
export const givenUpRow = (entry: string, over: Json = {}): Json => ({
  repo: 'dfxswiss/front-api',
  alias: null,
  list: 'test-results',
  entry,
  due_at: '2026-12-27T00:20:48.000Z',
  tries: 3,
  reason: 'no_room',
  number: null,
  ...over,
});

/** The setting of a page, and the answer of a change that names nothing else. */
export const SETTING: Json = {
  task_id: TASK,
  free_percent: 30,
  device_vms: 1,
  device_cores: 2,
  total_vms: 6,
  total_cores: 16,
  renew_hours: 24,
};

export const runPage = (runs: readonly Json[], over: Json = {}): Json => ({
  runs,
  next_before: null,
  repositories: [
    { repo: 'dfxswiss/front-api', alias: null },
    { repo: null, alias: 'api' },
  ],
  setting: SETTING,
  given_up: { total: 0, rows: [] },
  ...over,
});
