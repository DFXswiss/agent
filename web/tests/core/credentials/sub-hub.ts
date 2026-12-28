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
  /** The record the forms without an ID mean. */
  primary: boolean;
  /** Whether it serves its owner's own sessions (`own_use` of the list); left out, it follows `primary`. */
  own?: boolean;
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

  constructor(readonly t: CredWorld) {
    const fallback = t.client.request.bind(t.client);
    t.client.request = async (method: string, target: string, options: { body?: unknown } = {}) => {
      const match = /^\/v1\/subscriptions\/([^/]+)$/.exec(target);
      if (match === null) return fallback(method, target, options);
      const id = decodeURIComponent(match[1]!);
      if (method === 'GET') await this.heldGet.get(id);
      return this.handle(method, id, options.body as Record<string, unknown>);
    };
    t.client.on('GET /v1/me/subscriptions', () => this.list());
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
        own_use: row.own ?? row.primary,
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
    // a new record names its account and every organization of its use; a stored one those the use newly names
    const use = sent.use?.orgs ?? [];
    checkAddresses(
      sent,
      row === undefined,
      use.filter((org) => row?.uses?.includes(org) !== true),
    );
    const address = sent.address ?? row?.address ?? null;
    const version = header.version as number;
    // `use.own` sets whether it serves the own sessions, left out it stays; the forms without an ID mean one of those
    const own = sent.use?.own ?? row?.own ?? row?.primary ?? false;
    const others = [...this.rows.entries()].some(([key, item]) => key !== id && item.primary);
    const primary = own && (row?.primary === true || !others);
    const kind = row?.kind === undefined ? {} : { kind: row.kind };
    this.rows.set(id, { primary, own, record: body.record, version, reading: null, address, uses: use, ...kind });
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
