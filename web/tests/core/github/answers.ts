// Answers of the two reads of a GitHub owner's overview page (`contracts/api/org-github*.response.json`) for the tests.
// No repository here is real.
export const NOW = '2026-12-26T10:00:00.000Z';
export const OWNER = 'invented';

export type Json = Record<string, unknown>;

export const counts = (values: Json = {}): Json => ({
  total: 0,
  red: 0,
  due: 0,
  fresh: 0,
  ignored: 0,
  never: 0,
  slow: 0,
  expiring: 0,
  invalid: 0,
  ...values,
});

export const file = (values: Json = {}): Json => ({
  state: 'current',
  reason: null,
  seen_at: '2026-12-26T09:59:00.000Z',
  written_at: '2026-12-26T09:00:00.000Z',
  counts: counts(),
  ...values,
});

export const NO_FILE = file({ state: 'none', written_at: null, counts: null });

export const entry = (values: Json = {}): Json => ({
  repo: 'invented/one',
  branch: 'develop',
  list: 'test-results',
  entry: 'a run',
  state: 'fresh',
  reason: null,
  at: '2026-12-26T08:00:00.000Z',
  duration: 12.5,
  cores: 1,
  result: 'pass',
  slow: false,
  invalid: false,
  ignored_until: null,
  due_at: '2026-12-29T08:00:00.000Z',
  target: null,
  marker: null,
  ...values,
});

export const repo = (values: Json = {}): Json => ({
  repo: 'invented/one',
  private: false,
  read_at: '2026-12-26T09:59:00.000Z',
  problem: null,
  pulls: { open: 0, conflict: 0, red: 0, ready: 0, review: 0, progress: 0 },
  branches: [{ name: 'develop', ci: 'success', head_sha: 'a'.repeat(40), read_at: NOW }],
  releases: [],
  lists: {
    develop: { 'test-results': file(), 'response-times': file() },
    staging: { 'test-results': file(), 'response-times': file() },
  },
  ...values,
});

export const cell = (values: Json = {}): Json => ({ state: 'current', count: 0, read_at: NOW, ...values });

export const ignoredRow = (values: Json = {}): Json => ({
  repo: 'invented/one',
  measurements: cell(),
  tests: { ...cell(), runs: 0, markers: 0 },
  ...values,
});

export const page = (values: Json = {}): Json => ({
  owner: OWNER,
  now: NOW,
  totals: { repos: 1, pulls: 0, ignored: 0, tests_red: 0, tests_due: 0, times_due: 0, times_slow: 0 },
  missing: { repos: 0, pulls: 0, 'test-results': 0, 'response-times': 0 },
  ignored: [],
  ignored_by_repo: [ignoredRow()],
  repos: [repo()],
  ...values,
});

export const entries = (values: Json = {}): Json => ({
  owner: OWNER,
  now: NOW,
  branch: 'develop',
  repos: [
    {
      repo: 'invented/one',
      read_at: NOW,
      problem: null,
      lists: { 'test-results': file(), 'response-times': file() },
      markers: null,
    },
  ],
  total: 1,
  entries: [entry()],
  next: null,
  ...values,
});
