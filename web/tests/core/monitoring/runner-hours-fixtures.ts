// Answers of `GET /v1/monitoring/runner-hours` in the form of their contract
// (`contracts/api/monitoring-runner-hours.response.json`, ADR-1291).
import { USER_A, USER_B } from './capacity-fixtures';

export const H1 = '2026-12-14T09:00:00.000Z';
export const H2 = '2026-12-14T10:00:00.000Z';

export const RUNNER_HOURS = {
  since: H1,
  until: '2026-12-14T10:05:00.000Z',
  complete_from: H1,
  total: 9000,
  hours: [
    { start: H1, core_seconds: 5400 },
    { start: H2, core_seconds: 3600 },
  ],
  people: [
    { user_id: USER_A, total: 7200, core_seconds: [3600, 3600] },
    { user_id: USER_B, total: 1800, core_seconds: [1800, 0] },
  ],
  people_count: 2,
  people_rest: null,
  kinds: [
    { kind: 'session', total: 1800, core_seconds: [900, 900] },
    { kind: 'workvm', total: 4500, core_seconds: [2700, 1800] },
    { kind: 'ci', total: 1800, core_seconds: [900, 900] },
    { kind: 'test_run', total: 900, core_seconds: [900, 0] },
  ],
};

/** Five people: the hub sends the first three and the sum of the two others as `people_rest`. */
export const MANY_PEOPLE = {
  ...RUNNER_HOURS,
  people: [
    ...RUNNER_HOURS.people,
    { user_id: '0193002d-0000-7000-8000-0000000000c3', total: 0.5, core_seconds: [0.5, 0] },
  ],
  people_count: 5,
  people_rest: { count: 2, total: 0.5, core_seconds: [0.25, 0.25] },
};

/** The back-fill reached the second hour only: the first has no figures. */
export const PARTLY = {
  ...RUNNER_HOURS,
  complete_from: H2,
  total: 3600,
  hours: [
    { start: H1, core_seconds: null },
    { start: H2, core_seconds: 3600 },
  ],
  people: [{ user_id: USER_A, total: 3600, core_seconds: [null, 3600] }],
  people_count: 1,
  kinds: [
    { kind: 'session', total: 0, core_seconds: [null, 0] },
    { kind: 'workvm', total: 3600, core_seconds: [null, 3600] },
    { kind: 'ci', total: 0, core_seconds: [null, 0] },
    { kind: 'test_run', total: 0, core_seconds: [null, 0] },
  ],
};

/** The second hour has not begun by the hub clock (the end of a 30d or 90d window): it has no figure. */
export const NOT_BEGUN = {
  ...RUNNER_HOURS,
  total: 5400,
  hours: [
    { start: H1, core_seconds: 5400 },
    { start: H2, core_seconds: null },
  ],
  people: [{ user_id: USER_A, total: 5400, core_seconds: [5400, null] }],
  people_count: 1,
  kinds: [
    { kind: 'session', total: 900, core_seconds: [900, null] },
    { kind: 'workvm', total: 3600, core_seconds: [3600, null] },
    { kind: 'ci', total: 900, core_seconds: [900, null] },
    { kind: 'test_run', total: 0, core_seconds: [0, null] },
  ],
};

/** The back-fill has not started: nothing is known. */
export const PENDING = {
  ...RUNNER_HOURS,
  complete_from: null,
  total: null,
  hours: [
    { start: H1, core_seconds: null },
    { start: H2, core_seconds: null },
  ],
  people: [],
  people_count: 0,
  kinds: ['session', 'workvm', 'ci', 'test_run'].map((kind) => ({ kind, total: null, core_seconds: [null, null] })),
};

/** Nobody used anything in the range. */
export const NOBODY = {
  ...RUNNER_HOURS,
  total: 0,
  hours: [
    { start: H1, core_seconds: 0 },
    { start: H2, core_seconds: 0 },
  ],
  people: [],
  people_count: 0,
  kinds: ['session', 'workvm', 'ci', 'test_run'].map((kind) => ({ kind, total: 0, core_seconds: [0, 0] })),
};
