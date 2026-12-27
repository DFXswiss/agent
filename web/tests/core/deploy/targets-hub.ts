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

export class TargetsHub {
  readonly rows: TargetRow[] = [];
  readonly entries = new Map<string, Listed[]>();
  readonly signatures: { target: string; body: unknown }[] = [];
  readonly approvals: unknown[] = [];
  /** What `GET release-overview` answers (`releaseOverview`; set by a test). */
  overview: () => unknown = () => releaseOverview();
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
      const query = new URLSearchParams(target.split('?')[1] ?? '');
      const limit = Number(query.get('limit') ?? '20');
      const before = query.get('before');
      const start = before === null ? 0 : this.rows.findIndex((row) => row.id === before) + 1;
      const page = this.rows.slice(start, start + limit);
      return { targets: page, more: start + limit < this.rows.length };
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
    client.on(`GET /v1/workgroups/${wg}/release-overview`, () => this.overview());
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
