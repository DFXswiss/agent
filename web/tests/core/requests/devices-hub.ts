// The hub's answer of `GET /v1/me/devices` in the test doubles (03-api.md section 4.1, E-58): every row names what its
// device `can`, and with the query `purpose` the rows come in the hub's order with its `preferred` device – the rule of
// `agent_hub.requests.purposes`, which `devices-hub.test.ts` holds against the answer the hub's own test produces
// (`contracts/fixtures/api/me-devices.response/valid/purpose.json`). A row that names `can` and an answer that names
// `preferred` are kept as the test wrote them; a malformed answer is passed on unchanged.
import { isRecord } from '../../../src/core/registry';

type Row = Record<string, unknown>;

/** What a device with these announced features can serve (`purposes.can`): no subscription purpose while it announced
 *  that its login program is missing (`login.cli_missing`); the second program's login with `login.program` only, its
 *  options with `login.program_options` as well; no login at all without `subscriptions.addresses` (a login is stored
 *  only with its account's address). */
export function capabilities(features: readonly unknown[]): string[] {
  const announced = new Set(features);
  const addressed = announced.has('subscriptions.addresses');
  const logins = addressed && announced.has('subscriptions') && !announced.has('login.cli_missing');
  const program = addressed && announced.has('login.program');
  const served: [string, boolean][] = [
    [
      'github_sign_in',
      !announced.has('github.ways') || announced.has('github.device_flow') || announced.has('github.operator'),
    ],
    ['github_oauth_app', announced.has('github.oauth_app')],
    ['subscription_login', logins],
    ['subscription_parallel', logins && announced.has('subscriptions.parallel')],
    ['subscription_screen', logins && announced.has('subscriptions.parallel') && announced.has('vnc')],
    // the second program's login: by its own announcement only (`login.program`)
    ['program_login', program],
    ['program_parallel', program && announced.has('login.program_options')],
    ['program_screen', program && announced.has('login.program_options') && announced.has('vnc')],
    // the GitHub approval of a release (ADR-1821 section 7): by its own announcement only
    ['release_review', announced.has('github.release_review')],
    // an act of a person on GitHub (ADR-3726): by its own announcement only
    ['person_act', announced.has('github.person_act')],
    // a request of an agent with full access to GitHub (ADR-5867): by its own announcement only
    ['github_request', announced.has('github.request')],
  ];
  return served.filter(([, yes]) => yes).map(([name]) => name);
}

/** The rows for a purpose in the hub's order and its preferred device (`purposes.choose`). `central` names the central
 *  executors that take device requests: the GitHub approval of a release, an act of a person and a request
 *  of an agent to GitHub go to no other device. */
export function choose(
  rows: readonly Row[],
  purpose: string,
  scope: {
    readonly org?: string | null;
    readonly wg?: string | null;
    readonly first?: string | null;
    readonly central?: readonly unknown[];
  },
): { devices: Row[]; preferred: string | null } {
  const { org = null, wg = null, first = null, central = [] } = scope;
  const taken = (row: Row): boolean =>
    !['release_review', 'person_act', 'github_request'].includes(purpose) ||
    (central.includes(row.device_id) && (row.can as string[]).includes(purpose));
  const kept = rows.filter((row) => (org === null || row.org_id === org) && taken(row));
  const inWg = new Set(
    kept.filter((row) => wg !== null && (row.wg_ids as unknown[]).includes(wg)).map((row) => row.device_id),
  );
  const serves = (row: Row): boolean => {
    if (purpose === 'request') return true;
    return (row.can as string[]).includes(purpose);
  };
  const key = (row: Row): (boolean | string)[] => [
    row.device_id !== first,
    !serves(row),
    row.online !== true,
    !inWg.has(row.device_id),
    String(row.device_id),
  ];
  const compare = (a: Row, b: Row): number => {
    const [left, right] = [key(a), key(b)];
    for (let index = 0; index < left.length; index += 1) {
      if (left[index]! < right[index]!) return -1;
      if (left[index]! > right[index]!) return 1;
    }
    return 0;
  };
  const ordered = [...kept]
    .sort(compare)
    .map((row) => (wg === null ? row : { ...row, in_wg: inWg.has(row.device_id) }));
  const found = ordered.find((row) => serves(row) && row.online === true);
  return { devices: ordered, preferred: found === undefined ? null : String(found.device_id) };
}

/** The answer as the hub sends it for `target` (module comment); `taskDevices` names the device of a task's main
 *  session, `central` in the test's answer the central executors (never part of the hub's answer). */
export function hubDevices(
  given: unknown,
  target: string,
  taskDevices: Readonly<Record<string, string>> = {},
): unknown {
  if (!isRecord(given) || !Array.isArray(given.devices) || !given.devices.every(isRecord)) return given;
  const { central, ...answer } = given as Row & { devices: Row[] };
  const rows = answer.devices.map((row) =>
    'can' in row ? row : { ...row, can: capabilities(Array.isArray(row.features) ? row.features : []) },
  );
  const query = new URLSearchParams(target.split('?')[1] ?? '');
  const purpose = query.get('purpose');
  if (purpose === null) return { ...answer, devices: rows };
  const task = query.get('task');
  const chosen = choose(rows, purpose, {
    org: query.get('org'),
    wg: query.get('wg'),
    first: task === null ? null : (taskDevices[task] ?? null),
    central: Array.isArray(central) ? central : [],
  });
  return 'preferred' in answer ? { ...answer, devices: chosen.devices } : { ...answer, ...chosen };
}
