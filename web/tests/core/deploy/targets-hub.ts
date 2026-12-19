// The deploy-target routes of the hub, simulated on the scriptable client of the task world (`tests/core/tasks/world`):
// `GET`/`POST /v1/workgroups/{wg}/deploy-targets`, `POST /v1/deploy-targets/{id}/retire`, the mailbox reads of
// `GET /v1/deploy-targets/{id}/entries` and `POST /v1/deploy-targets/{id}/signatures`, and the release approvals of
// ADR-1821 (`GET`/`POST /v1/workgroups/{wg}/release-approvals`), each as the interfaces of the pull request describe
// them. Nothing is verified here: the hub's own tests do that.
import type { FakeClient } from '../tasks/world';

export interface TargetRow {
  id: string;
  wg: string;
  device_sig: string;
  device_kem: string;
  reader_kem: string;
  ask: string[];
  created_by: string;
  created_at: string;
  retired_at: string | null;
  record: unknown;
}

export interface Listed {
  entry: unknown;
  received: string;
  seq: number;
}

export class TargetsHub {
  readonly rows: TargetRow[] = [];
  readonly entries = new Map<string, Listed[]>();
  readonly signatures: { target: string; body: unknown }[] = [];
  readonly approvals: unknown[] = [];
  /** What `POST release-approvals` answers to each body (set by a test). */
  approve: (body: Record<string, unknown>) => unknown = () => {
    throw new Error('no approval route');
  };

  readonly client: FakeClient;

  constructor(client: FakeClient, wg: string, user: string) {
    this.client = client;
    client.on(`GET /v1/workgroups/${wg}/deploy-targets`, () => ({ targets: this.rows }));
    client.on(`POST /v1/workgroups/${wg}/deploy-targets`, (body) => {
      const data = body as Record<string, unknown>;
      const row: TargetRow = {
        id: data.id as string,
        wg,
        device_sig: data.device_sig as string,
        device_kem: data.device_kem as string,
        reader_kem: data.reader_kem as string,
        ask: data.ask as string[],
        created_by: user,
        created_at: '2026-12-19T09:00:00.000Z',
        retired_at: null,
        record: data.record,
      };
      this.rows.unshift(row);
      this.serve(row.id);
      return { target: row };
    });
    client.on(`GET /v1/workgroups/${wg}/release-approvals`, () => ({ requests: this.approvals }));
    client.on(`POST /v1/workgroups/${wg}/release-approvals`, (body) => this.approve(body as Record<string, unknown>));
  }

  /** Serves the routes of one target's ID. */
  serve(id: string): void {
    this.client.on(`POST /v1/deploy-targets/${id}/retire`, () => {
      const row = this.rows.find((item) => item.id === id)!;
      row.retired_at = '2026-12-19T10:00:00.000Z';
      return { target: row };
    });
    this.client.on(`GET /v1/deploy-targets/${id}/entries`, (_body, target) => {
      const after = Number(new URLSearchParams(target.split('?')[1]).get('after'));
      const list = (this.entries.get(id) ?? []).filter((item) => item.seq > after);
      return { entries: list, more: false, next: list.at(-1)?.seq ?? after };
    });
    this.client.on(`POST /v1/deploy-targets/${id}/signatures`, (body) => {
      this.signatures.push({ target: id, body });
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
