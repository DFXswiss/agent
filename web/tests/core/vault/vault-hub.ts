// The vault part of the hub (03-api.md section 4.8, ADR-101, ADR-904 stages S1a-S1d) in memory, behind the credential
// world's client: the list of a collection page by page, one item, a version (`expected_version`), the policy, the
// revocation, the VM release and the confirmation of a session - with the records the core and UI tests share.
import { bodyJson } from '../../../src/core/encoding/json';
import { newHeader, sealItem } from '../../../src/core/crypto/vault';
import type { Secret } from '../../../src/core/crypto/secret';
import type { Sealed } from '../../../src/core/crypto/signed';
import { epochKey } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { TS, type Actor } from '../log/world';
import { credWorld, type CredWorld } from '../credentials/world';

export const ITEM = '0190f000-0000-7000-8000-0000000000c1';
export const ITEM2 = '0190f000-0000-7000-8000-0000000000c2';
export const ITEM3 = '0190f000-0000-7000-8000-0000000000c3';
export const TASK = '0190f000-0000-7000-8000-0000000000e1';
export const SESSION = '0190f000-0000-7000-8000-0000000000e2';
export const SECRET = 'not-a-real-password';
export const LOGIN = {
  name: 'Example tracker',
  purpose: 'sign-in of the example tracker',
  tags: ['tracker'],
  fields: { password: SECRET, username: 'agent', url: 'https://tracker.example.com' },
};

export interface Row {
  scope: string;
  scopeId: string;
  org: string | null;
  kind: string;
  version: number;
  epoch: number;
  record: Sealed | Record<string, unknown>;
  expiresAt: string | null;
  revokedAt: string | null;
  policy: { wgs: string[]; tasks: string[] | null; tools: string[] | null };
  vm: Record<string, unknown> | null;
}

export class VaultHub {
  readonly rows = new Map<string, Row>();
  readonly puts: { id: string; body: Record<string, unknown> }[] = [];
  readonly writes: { method: string; target: string; body: unknown }[] = [];
  /** The targets of the list requests, in their order. */
  readonly lists: string[] = [];
  failPut: HubError[] = [];
  failList: HubError | null = null;
  pageSize = 200;
  /** The figures the list answers name instead of the counted ones (`null`: count the collection). */
  counts: unknown = null;
  /** A cursor the list repeats (a hub that keeps the client looping). */
  loopCursor = false;

  constructor(readonly t: CredWorld) {
    const fallback = t.client.request.bind(t.client);
    t.client.request = async (method: string, target: string, options: { body?: unknown } = {}) => {
      if (target.startsWith('/v1/vault/items?')) return this.list(target);
      const match = /^\/v1\/vault\/items\/([^/]+)(\/.*)?$/.exec(target);
      if (match === null) return fallback(method, target, options);
      return this.handle(
        method,
        decodeURIComponent(match[1]!),
        match[2] ?? '',
        options.body as Record<string, unknown>,
      );
    };
  }

  meta(id: string, row: Row) {
    return {
      id,
      scope: row.scope,
      scope_id: row.scopeId,
      org_id: row.org,
      kind: row.kind,
      version: row.version,
      epoch: row.epoch,
      expires_at: row.expiresAt,
      policy: row.policy,
      policy_set_at: TS,
      created_at: TS,
      created_by: this.t.me.id,
      updated_at: TS,
      updated_by: this.t.me.id,
      revoked_at: row.revokedAt,
      vm: row.vm,
      record: row.record,
    };
  }

  list(target: string) {
    this.lists.push(target);
    if (this.failList !== null) throw this.failList;
    const query = new URLSearchParams(target.split('?')[1]);
    const all = [...this.rows.entries()].filter(
      ([, row]) => row.scope === query.get('scope') && row.scopeId === query.get('scope_id'),
    );
    const start = query.has('before') ? Number(query.get('before')) : 0;
    const end = start + Math.min(this.pageSize, Number(query.get('limit') ?? this.pageSize));
    const page = all.slice(start, end);
    const next = end < all.length ? String(end) : null;
    return {
      items: page.map(([id, row]) => this.meta(id, row)),
      next_before: this.loopCursor ? '0' : next,
      // the hub's figures of the whole collection, on every page (a test may name its own)
      counts: this.counts ?? { items: all.length, revoked: all.filter(([, row]) => row.revokedAt !== null).length },
    };
  }

  handle(method: string, id: string, rest: string, body: Record<string, unknown>) {
    const row = this.rows.get(id);
    if (method === 'GET') {
      if (row === undefined) throw new HubError('not_found', 404);
      return this.meta(id, row);
    }
    this.writes.push({ method, target: `${id}${rest}`, body });
    if (rest === '' && method === 'PUT') return this.put(id, row, body);
    if (row === undefined) throw new HubError('not_found', 404);
    if (rest === '/revoke') {
      row.revokedAt = TS;
      return { revoked_at: TS };
    }
    if (rest === '/policy') {
      row.policy = body.policy as Row['policy'];
      return { policy: row.policy };
    }
    if (rest === '/vm') {
      row.vm =
        body.task_id === null
          ? null
          : { task_id: body.task_id, until: TS, set_by: this.t.me.id, confirm: body.confirm, sessions: [] };
      return { vm: row.vm };
    }
    const session = /^\/vm\/sessions\/(.+)$/.exec(rest)![1]!;
    (row.vm!.sessions as string[]).push(session);
    return { vm: row.vm };
  }

  put(id: string, row: Row | undefined, body: Record<string, unknown>) {
    this.puts.push({ id, body });
    const failure = this.failPut.shift();
    if (failure !== undefined) throw failure;
    if ((row?.version ?? 0) !== body.expected_version) throw new HubError('version_conflict', 409);
    const header = (body.record as Sealed).header as Record<string, unknown>;
    const org = header.scope === 'cred' ? null : (row?.org ?? this.t.org);
    this.rows.set(id, {
      scope: header.scope as string,
      scopeId: header.scope_id as string,
      org,
      kind: header.kind as string,
      version: header.version as number,
      epoch: header.epoch as number,
      record: body.record as Sealed,
      expiresAt: (body.expires_at as string | undefined) ?? null,
      revokedAt: null,
      policy: row?.policy ?? {
        wgs: header.scope === 'wg' ? [header.scope_id as string] : [],
        tasks: null,
        tools: null,
      },
      vm: row?.vm ?? null,
    });
    return { version: header.version };
  }

  /** Seeds an item as another client would have written it. */
  async add(
    id: string,
    options: {
      scope?: string;
      scopeId?: string;
      kind?: string;
      body?: unknown;
      author?: Actor;
      key?: Secret;
      epoch?: number;
      version?: number;
      ts?: string;
      row?: Partial<Row>;
    } = {},
  ): Promise<Row> {
    const scope = options.scope ?? 'cred';
    const scopeId = options.scopeId ?? this.t.me.id;
    const kind = options.kind ?? 'login';
    const epoch = options.epoch ?? 1;
    const author = options.author ?? this.t.me;
    const header = newHeader({
      id,
      scope,
      scope_id: scopeId,
      kind,
      version: options.version ?? 1,
      epoch,
      author: author.id,
      ts: options.ts ?? TS,
    });
    const key = options.key ?? (scope === 'cred' ? this.t.credKey : this.scopeKey(scope, scopeId, epoch));
    const record = await sealItem(key, header, bodyJson(options.body ?? LOGIN), author.identity.sig.privateKey);
    const row: Row = {
      scope,
      scopeId,
      org: scope === 'cred' ? null : this.t.org,
      kind,
      version: options.version ?? 1,
      epoch,
      record,
      expiresAt: null,
      revokedAt: null,
      policy: { wgs: [], tasks: null, tools: null },
      vm: null,
      ...options.row,
    };
    this.rows.set(id, row);
    return row;
  }

  scopeKey(scope: string, scopeId: string, epoch: number): Secret {
    return this.t.world.held.get(this.t.me.id)!.get(epochKey(scope, scopeId, epoch))!;
  }
}

export async function vaultWorld(options: Parameters<typeof credWorld>[0] = {}) {
  const t = await credWorld(options);
  return { t, hub: new VaultHub(t) };
}
