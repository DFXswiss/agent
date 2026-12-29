// The subscription part of the hub (03-api.md section 4.8, KOR-69) in memory, behind the credential world's client.
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { parseJson } from '../../../src/core/encoding/json';
import { openCredential } from '../../../src/core/crypto/credential';
import type { Secret } from '../../../src/core/crypto/secret';
import type { Sealed } from '../../../src/core/crypto/signed';
import { HubError } from '../../../src/core/net/signedFetch';
import { type actor, TS } from '../log/world';
import { sealed } from '../github/identity-hub';
import { account, asked, assertListPair, SUMMARY, variant } from '../subscriptions/answer';
import { type AddressedWrite, checkAddresses, type OwnerAddress } from './address-rule';
import { firstOf } from './first-rows';
import { credWorld, type CredWorld } from './world';

export const A = '0190f000-0000-7000-8000-0000000000c1';
export const B = '0190f000-0000-7000-8000-0000000000c2';
export const C = '0190f000-0000-7000-8000-0000000000c3';
export const ORG = '0190f000-0000-7000-8000-0000000000d1';
export const TOKEN = 'double-subscription-token-not-real';
export const body = (extra: Record<string, unknown> = {}) => ({
  token: TOKEN,
  email: 'team@example.com',
  kind: 'setup_token',
  ...extra,
});
export const reading = (week: number | null, unreadable = false) => ({
  fetched_at: TS,
  device_id: ORG,
  unreadable,
  windows: week === null ? [] : [{ window: 'seven_day', used_percent: week, resets_at: TS, severity: null }, 'x'],
});

const isUnreadable = (value: unknown): boolean =>
  typeof value === 'object' && value !== null && (value as { unreadable?: unknown }).unreadable === true;

export interface Row {
  primary: boolean;
  record: unknown;
  version: number;
  reading: unknown;
  owner?: string;
  /** The organizations of the mirror of its use, as the last write named them. */
  uses?: readonly string[];
  /** The account's address sealed for the owner, null for a record from before (absent: none in this test). */
  address?: OwnerAddress | null;
  /** The kind of its record, the first provider's without one. */
  kind?: string;
}

export class SubHub {
  readonly rows = new Map<string, Row>();
  readonly puts: { id: string; body: Record<string, unknown> }[] = [];
  /** The records whose read the hub refuses. */
  readonly failGet = new Map<string, HubError>();
  /** The records whose read the hub answers only once the promise is settled. */
  readonly heldGet = new Map<string, Promise<unknown>>();
  failPut: HubError[] = [];
  failDelete: HubError | null = null;
  /** Runs once before the next write or removal by ID (another writer meanwhile). */
  meanwhile: (() => Promise<void>) | null = null;
  /** A hub that knows no removal of one state alone: it refuses the query (03-api.md section 1). */
  older = false;
  /** A hub that knows that one and no record it was compared with: it refuses the further query or field. */
  alone = false;

  constructor(readonly t: CredWorld) {
    const fallback = t.client.request.bind(t.client);
    t.client.request = async (method: string, target: string, options: { body?: unknown } = {}) => {
      const match = /^\/v1\/subscriptions\/([^/?]+)(?:\?(.*))?$/.exec(target);
      if (match === null) return fallback(method, target, options);
      const id = decodeURIComponent(match[1]!);
      if (method === 'GET') await this.heldGet.get(id);
      else {
        const { meanwhile } = this;
        this.meanwhile = null;
        await meanwhile?.();
      }
      if (match[2] !== undefined) this.checkSeen(id, new URLSearchParams(match[2]));
      return this.handle(method, id, options.body as Record<string, unknown>);
    };
    t.client.on('GET /v1/me/subscriptions', (_body, target) => firstOf(this.list(), target, 'total'));
    // the primary record of either provider is written by its kind (`putPrimary`); without one the credential world's
    for (const kind of ['claude_subscription', 'openai_subscription']) {
      const put = `PUT /v1/me/credentials/${kind}`;
      const stored = t.client.routes.get(put);
      t.client.on(put, (sent, target) => {
        const id = this.primaryOf(kind);
        if (id !== undefined) return this.putPrimary(id, sent as Record<string, unknown>);
        if (stored === undefined) throw new HubError('not_found', 404);
        return stored(sent, target);
      });
    }
    // the figures of "My subscriptions" as the hub builds them from the same rows (the figures themselves are the
    // subject of tests/ui/subscriptions.test.tsx), checked with the list beside them, so this hub serves no pair that
    // `assertListPair` refuses
    t.client.on(SUMMARY, () => {
      const found = this.summary();
      assertListPair(this.list(), found);
      return found;
    });
  }

  /** The rows in the hub's order (`owner_records`: newest change first, then the ID descending; every row here has
   *  the same time of its last change, so the IDs decide). */
  private ordered(): [string, Row][] {
    return [...this.rows.entries()].sort(([a], [b]) => (a < b ? 1 : a > b ? -1 : 0));
  }

  /** Whether the hub verifies the record, as this hub decides it: by step 2 of `verdict.py` alone (its author is a
   *  writer of the owner's records - here the user or the world's device); steps 1 and 3 are not modelled. */
  private verified(row: Row): boolean {
    const header = (row.record as Sealed | undefined)?.header as Record<string, unknown> | undefined;
    return header?.author === this.t.me.id || header?.author === this.t.device.id;
  }

  /** `GET /v1/me/subscriptions` (`rows_for`): the rows in the hub's order with their readings and the need the hub
   *  names (`need_of`): an unreadable reading without a stored need and without a block asks for a login since that
   *  reading; this hub keeps neither a stored need nor a block. */
  list() {
    return {
      subscriptions: this.ordered().map(([id, row]) => ({
        id,
        kind: row.kind ?? 'claude_subscription',
        provider: row.kind === 'openai_subscription' ? 'openai' : 'claude',
        owner_id: this.t.me.id,
        primary: row.primary,
        version: row.version,
        epoch: 1,
        created_at: TS,
        updated_at: TS,
        reading: row.reading,
        need: isUnreadable(row.reading)
          ? { cause: 'unreadable', blocker: 'manual', since: (row.reading as { fetched_at: string }).fetched_at }
          : null,
      })),
    };
  }

  /** `GET /v1/me/subscriptions/summary` from the same rows: each in the hub's order, its `measured_at` and
   *  `unreadable` from its reading, `unverifiable` where the hub does not verify it, and `owner_requests` the verified
   *  ones whose need names a blocker (`owner_keys`: here the unreadable ones). Every record stands in "DFX Workspace"
   *  and no state or figure is named (the category of a verified record follows its sealed use, its state its windows
   *  and the limits the hub keeps;
   *  the tests of this hub read neither, and the checks do not ask for them). */
  summary() {
    const at = Date.parse(TS);
    const rows = this.ordered();
    const subs = rows.map(([id, row]) => {
      const reading = row.reading as { fetched_at: string; unreadable: boolean } | null;
      return account(id, {
        verdict: this.verified(row) ? 'verified' : 'unverifiable',
        measured_at: reading === null ? null : reading.fetched_at,
        unreadable: reading?.unreadable === true,
      });
    });
    const asking = rows.filter(([, row]) => this.verified(row) && isUnreadable(row.reading)).map(([id]) => id);
    return asked(at, asking, variant(at, subs));
  }

  /** The removal of the record in the state the caller opened alone (`version`, `sig`). */
  private checkSeen(id: string, query: URLSearchParams): void {
    const other = query.get('compared_id');
    if (this.older || (this.alone && other !== null)) throw new HubError('request_invalid', 400);
    const row = this.rows.get(id);
    if (row === undefined) return;
    const seen = [query.get('version'), query.get('sig')];
    if (seen[0] !== String(row.version) || seen[1] !== (row.record as Sealed).sig)
      throw new HubError('version_conflict', 409, { expected: row.version });
    if (other !== null)
      this.checkCompared({ id: other, version: Number(query.get('compared_version')), sig: query.get('compared_sig') });
  }

  /** The other record the caller compared this one with, in the state it read alone. */
  checkCompared({ id, version, sig }: { id: string; version: number; sig: string | null }): void {
    const row = this.rows.get(id);
    if (row === undefined || row.version !== version || (row.record as Sealed).sig !== sig)
      throw new HubError('version_conflict', 409, { compared: id });
  }

  private primaryOf(kind: string): string | undefined {
    const own = [...this.rows].find(([, row]) => row.primary && (row.kind ?? 'claude_subscription') === kind);
    return own?.[0];
  }

  /** `PUT /v1/me/credentials/{kind}` over the primary record: it stays the primary one, and a write that does not say
   *  `same_login` is a new login, which names its account. */
  private putPrimary(id: string, body: Record<string, unknown>) {
    checkAddresses(body as unknown as AddressedWrite, body.same_login !== true, []);
    const stored = this.handle('PUT', id, body);
    this.rows.set(id, { ...this.rows.get(id)!, primary: true });
    return stored;
  }

  handle(method: string, id: string, body: Record<string, unknown>) {
    const row = this.rows.get(id);
    if (method === 'DELETE') {
      if (this.failDelete !== null) throw this.failDelete;
      if (!this.rows.delete(id)) throw new HubError('not_found', 404);
      return {};
    }
    if (method === 'GET') {
      const refused = this.failGet.get(id);
      if (refused !== undefined) throw refused;
      if (row === undefined) throw new HubError('not_found', 404);
      return { owner_id: row.owner ?? this.t.me.id, primary: row.primary, record: row.record };
    }
    this.puts.push({ id, body });
    const failure = this.failPut.shift();
    if (failure !== undefined) throw failure;
    const header = (body.record as Sealed).header as Record<string, unknown>;
    const sent = body as unknown as AddressedWrite & { use?: { orgs: string[]; own?: boolean } };
    // a new record names its account and every organization of its use; a stored one those the use newly names - the
    // user itself, the use for the own sessions, is no organization (ADR-1882), and a write that says it gives them
    // names it
    const use = sent.use?.orgs ?? [];
    const me = this.t.me.id;
    if (sent.use?.own === true && !use.includes(me))
      throw new HubError('request_invalid', 400, { pointers: ['/use/own'] });
    checkAddresses(
      sent,
      row === undefined,
      use.filter((org) => org !== me && row?.uses?.includes(org) !== true),
    );
    const address = sent.address ?? row?.address ?? null;
    const version = header.version as number;
    // whatever it was before, a record written with its use is one like any other (ADR-1882, 2026-12-28)
    const kept = row?.kind !== undefined && { kind: row.kind };
    this.rows.set(id, { primary: false, record: body.record, version, reading: null, address, uses: use, ...kept });
    return { version: header.version };
  }

  async add(
    id: string,
    content: unknown,
    extra: Partial<Row> & { author?: Awaited<ReturnType<typeof actor>>; key?: Secret; kind?: string } = {},
  ) {
    // a record written again gets the next version, as every write at the hub does
    const version = (this.rows.get(id)?.version ?? 0) + 1;
    const options: Parameters<typeof sealed>[1] = {
      id,
      kind: extra.kind ?? 'claude_subscription',
      body: content,
      version,
    };
    if (extra.author !== undefined) options.author = extra.author;
    if (extra.key !== undefined) options.key = extra.key;
    const record = await sealed(this.t, options);
    const use = (content as { use?: { orgs?: string[] } } | null)?.use?.orgs;
    this.rows.set(id, { primary: false, record, version, reading: null, ...(use && { uses: use }), ...extra });
  }

  async opened(id: string): Promise<Record<string, unknown>> {
    const record = this.rows.get(id)!.record;
    const key = b64uDecode(this.t.me.identity.public().sig);
    return parseJson(await openCredential(this.t.credKey, record, key)) as Record<string, unknown>;
  }
}

export async function world() {
  const t = await credWorld();
  return { t, hub: new SubHub(t) };
}
