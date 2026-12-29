// The deploy-target routes of the hub (03-api.md section 4.21 of DFXswiss/agent#1827), simulated on the scriptable
// client of the task world (`tests/core/tasks/world`): create (`{id}`, a repeat of the same request answers the same
// ID), list (`?before=&limit=` -> `{targets, more}`, newest first), get (`{target}`), change the people to ask
// (`{ask, expected_version}` -> `{version}`, `409 version_conflict`), retire (`{}`), the mailbox reads (`GET .../entries`)
// and `POST .../signatures` (the same entry ID with the same bytes answers the same `seq`, other bytes
// `409 event_conflict`), and the release approvals and overview of ADR-1821. Nothing is verified here: the hub's own tests do that.
import { HubError } from '../../../src/core/net/signedFetch';
import type { FakeClient } from '../tasks/world';

export interface TargetRow {
  id: string;
  wg: string;
  device_sig: string;
  device_kem: string;
  reader_kem: string;
  ask: string[];
  version: number;
  record: unknown;
  created_by: string;
  created_at: string;
  updated_by: string;
  updated_at: string;
  retired_at: string | null;
}

export interface Listed {
  entry: unknown;
  received: string;
  seq: number;
}

/** The hub's overview of the release `releaseText` (`world.ts`) proposes, green and with nothing that holds it. */
export const releaseOverview = (change: Record<string, unknown> = {}): Record<string, unknown> => ({
  pull: 2274,
  head: '2'.repeat(40),
  base: '1'.repeat(40),
  read_at: '2026-12-19T09:59:00.000Z',
  pulls: [
    { number: 2273, title: 'The page shows the release' },
    { number: 2270, title: null },
  ],
  pulls_total: 2,
  migrations: [
    { series: 'hub', names: ['20261219080000_release'] },
    { series: 'runner', names: [] },
  ],
  switches: ['merge_requests'],
  checks: [{ name: 'platform / unit', state: 'passed', run: 11 }],
  checks_state: 'green',
  open: [],
  exception: null,
  lock: null,
  ...change,
});

type Row = { name: string; state: string };
type Series = { series: string; names: string[] };
const STATES = ['failed', 'missing', 'running', 'skipped', 'passed'];
const unpassed = (check: Row) => !['skipped', 'passed'].includes(check.state);

/** The answer of the hub to `?limit=`: at most that many entries of each list, the checks that did not pass first, then
 *  the ones an exception must name, and how many there are. The person's own act stays whole without `conditions`. */
export function limited(
  answer: Record<string, unknown>,
  limit: number,
  conditions: string | null = null,
): Record<string, unknown> {
  const checks = answer.checks as Row[];
  const named = answer.open as string[];
  const rank = (check: Row) => (unpassed(check) ? 0 : named.includes(check.name) ? 1 : 2);
  const exception = answer.exception as { reason: string | null; checks: string[] } | null;
  const switches = answer.switches as unknown[] | null;
  const own = answer.own as { conditions: string[] } | undefined;
  let left = limit;
  return {
    ...answer,
    ...(own &&
      conditions !== null && {
        own: {
          ...own,
          conditions: own.conditions.slice(0, Number(conditions)),
          conditions_total: own.conditions.length,
        },
      }),
    checks: [...checks].sort((a, b) => rank(a) - rank(b)).slice(0, limit),
    checks_total: checks.length,
    checks_not_passed: checks.filter(unpassed).length,
    open: named.slice(0, limit),
    open_total: named.length,
    exception: exception && {
      ...exception,
      checks: exception.checks.slice(0, limit),
      checks_total: exception.checks.length,
    },
    pulls: (answer.pulls as unknown[] | null)?.slice(0, limit) ?? null,
    migrations:
      (answer.migrations as Series[] | null)?.map(({ series, names }) => {
        const shown = names.slice(0, left);
        left -= shown.length;
        return { series, names: shown, total: names.length };
      }) ?? null,
    migrations_total: (answer.migrations as Series[] | null)?.flatMap(({ names }) => names).length ?? null,
    switches: switches?.slice(0, limit) ?? null,
    switches_total: switches?.length ?? null,
  };
}

/** The answer of the hub to `?part=`: one page of one list behind `before`, here the number of entries before it; a page
 *  of the checks holds what a person confirms whole. */
export function paged(answer: Record<string, unknown>, query: URLSearchParams): Record<string, unknown> {
  const part = query.get('part')!;
  const start = Number(query.get('before') ?? '0');
  const end = start + Number(query.get('limit') ?? '50');
  const { pull, head, base, read_at, checks_state, open, exception, lock } = answer;
  const pair = { pull, head, base, read_at, part };
  const rest = (total: number) => ({ total, next_before: end < total ? String(end) : null });
  if (part === 'checks') {
    const checks = [...(answer.checks as Row[])].sort((a, b) => STATES.indexOf(a.state) - STATES.indexOf(b.state));
    const confirmed = { checks_state, open, exception, lock, ...(answer.own !== undefined && { own: answer.own }) };
    return { ...pair, checks: checks.slice(start, end), ...confirmed, ...rest(checks.length) };
  }
  if (read_at === null) return { ...pair, [part]: null, total: null, next_before: null };
  if (part !== 'migrations') {
    const list = answer[part] as unknown[];
    const total = part === 'pulls' ? (answer.pulls_total as number) : list.length;
    return { ...pair, [part]: list.slice(start, end), ...rest(list.length), total };
  }
  const list = (answer.migrations as Series[]).flatMap(({ series, names }) => names.map((name) => ({ series, name })));
  const shown = list.slice(start, end);
  const migrations = ['hub', 'runner'].map((series) => ({
    series,
    names: shown.filter((item) => item.series === series).map((item) => item.name),
  }));
  return { ...pair, migrations, ...rest(list.length) };
}

export class TargetsHub {
  readonly rows: TargetRow[] = [];
  readonly entries = new Map<string, Listed[]>();
  readonly signatures: { target: string; body: unknown }[] = [];
  readonly approvals: unknown[] = [];
  /** What `GET release-overview` answers without `limit` and `part` (`releaseOverview`; set by a test). */
  overview: () => Record<string, unknown> = () => releaseOverview();
  /** The target an operator bound, as `GET release-approvals` names it; undefined: the newest target in use. */
  bound: string | null | undefined = undefined;
  /** The requests that created a target, by ID (a repeat with the same bytes answers the same ID). */
  readonly created = new Map<string, string>();
  /** What the hub says of the canary tasks (ADR-1821 section 13); undefined: an older hub, which says nothing. */
  canary: unknown = undefined;
  /** What `POST release-approvals` answers to each body (set by a test). */
  approve: (body: Record<string, unknown>) => unknown = () => {
    throw new Error('no approval route');
  };
  readonly client: FakeClient;

  constructor(client: FakeClient, wg: string, user: string) {
    this.client = client;
    client.on(`GET /v1/workgroups/${wg}/deploy-targets`, (_body, target) => {
      // the hub checks the signature over the address without a bare `?`, so it refuses one that was signed with it
      if (target.endsWith('?')) throw new Error(`the hub refuses the signature of ${target}`);
      const query = new URLSearchParams(target.split('?')[1] ?? '');
      const limit = Number(query.get('limit') ?? '20');
      const before = query.get('before');
      const start = before === null ? 0 : this.rows.findIndex((row) => row.id === before) + 1;
      const people = query.get('people');
      const page = this.rows
        .slice(start, start + limit)
        .map((row) =>
          people === null ? row : { ...row, ask: row.ask.slice(0, Number(people)), ask_total: row.ask.length },
        );
      const total = query.get('total') === 'true' ? { total: this.rows.length } : {};
      return { targets: page, more: start + limit < this.rows.length, ...total };
    });
    client.on(`POST /v1/workgroups/${wg}/deploy-targets`, (body) => {
      const data = body as Record<string, unknown>;
      const id = (data.record as { header: { id: string } }).header.id;
      const text = JSON.stringify(body);
      const known = this.created.get(id);
      if (known !== undefined) {
        if (known !== text) throw new HubError('event_conflict', 409);
        return { id };
      }
      this.created.set(id, text);
      const row: TargetRow = {
        id,
        wg,
        device_sig: data.device_sig as string,
        device_kem: data.device_kem as string,
        reader_kem: data.reader_kem as string,
        ask: data.ask as string[],
        version: 1,
        record: data.record,
        created_by: user,
        created_at: '2026-12-19T09:00:00.000Z',
        updated_by: user,
        updated_at: '2026-12-19T09:00:00.000Z',
        retired_at: null,
      };
      this.rows.unshift(row);
      this.serve(id);
      return { id };
    });
    client.on(`GET /v1/workgroups/${wg}/release-approvals`, () => ({
      requests: this.approvals,
      target: this.bound === undefined ? (this.rows.find((row) => row.retired_at === null)?.id ?? null) : this.bound,
      ...(this.canary !== undefined && { canary: this.canary }),
    }));
    client.on(`GET /v1/workgroups/${wg}/release-overview`, (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1] ?? '');
      const limit = query.get('limit');
      if (query.has('part')) return paged(this.overview(), query);
      return limit === null ? this.overview() : limited(this.overview(), Number(limit), query.get('conditions'));
    });
    client.on(`POST /v1/workgroups/${wg}/release-approvals`, (body) => this.approve(body as Record<string, unknown>));
  }

  row(id: string): TargetRow {
    return this.rows.find((item) => item.id === id)!;
  }

  /** Serves the routes of one target's ID. */
  serve(id: string): void {
    this.client.on(`GET /v1/deploy-targets/${id}`, () => ({ target: this.row(id) }));
    this.client.on(`POST /v1/deploy-targets/${id}/retire`, () => {
      this.row(id).retired_at = '2026-12-19T10:00:00.000Z';
      return {};
    });
    this.client.on(`PUT /v1/deploy-targets/${id}/ask`, (body) => {
      const data = body as { ask: string[]; expected_version: number };
      const row = this.row(id);
      if (data.expected_version !== row.version) throw new HubError('version_conflict', 409);
      row.ask = data.ask;
      row.version += 1;
      return { version: row.version };
    });
    this.client.on(`GET /v1/deploy-targets/${id}/entries`, (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1]);
      const newest = query.has('before');
      const start = Number(query.get(newest ? 'before' : 'after'));
      const all = this.entries.get(id) ?? [];
      const list = newest ? all.filter((item) => item.seq < start).reverse() : all.filter((item) => item.seq > start);
      const page = list.slice(0, Number(query.get('limit')));
      return { entries: page, more: list.length > page.length, next: page.at(-1)?.seq ?? start };
    });
    this.client.on(`POST /v1/deploy-targets/${id}/signatures`, (body) => {
      this.signatures.push({ target: id, body });
      const entryId = (body as { header: { id: string } }).header.id;
      const same = (this.entries.get(id) ?? []).find(
        (item) => (item.entry as { header: { id: string } }).header.id === entryId,
      );
      if (same !== undefined) {
        if (JSON.stringify(same.entry) !== JSON.stringify(body)) throw new HubError('event_conflict', 409);
        return { seq: same.seq };
      }
      return { seq: this.append(id, body) };
    });
  }

  /** Appends an entry to a target's mailbox; answers its seq. */
  append(id: string, entry: unknown): number {
    const list = this.entries.get(id) ?? [];
    const seq = list.length + 1;
    list.push({ entry, received: '2026-12-19T09:00:05.000Z', seq });
    this.entries.set(id, list);
    return seq;
  }
}
