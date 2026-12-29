// The identity part of the hub (03-api.md section 4.8, ADR-078) in memory behind a test world's fake client, and
// sealed own records (shared by the core and UI tests of GitHub identities).
import { bodyJson } from '../../../src/core/encoding/json';
import { newHeader, sealCredential } from '../../../src/core/crypto/credential';
import type { Secret } from '../../../src/core/crypto/secret';
import type { Sealed } from '../../../src/core/crypto/signed';
import { HubError } from '../../../src/core/net/signedFetch';
import { type Actor, TS } from '../log/world';
import { type CredWorld, credWorld } from '../credentials/world';

export const BODY = {
  token: 'gho_not_real',
  login: 'octo-cat',
  user_id: 42,
  scopes: ['repo'],
  created_at: '2026-11-21T12:00:00.000Z',
};
export const OWN = '0190f000-0000-7000-8000-0000000000e1';
export const SECOND = '0190f000-0000-7000-8000-0000000000e2';
export const COMPANY = '0190f000-0000-7000-8000-0000000000e3';

export interface Stored {
  owner_id: string;
  owner_kind: 'user' | 'org';
  primary: boolean;
  record: unknown;
  version: number;
  epoch: number;
  /** `app` of the metadata (ADR-681): the GitHub App a company record holds; null or left out without one. */
  app?: { app_id: number; slug: string } | null;
}

/** The identity part of the hub (03-api.md section 4.8), in memory, behind the world's fake client. */
export class IdentityHub {
  readonly records = new Map<string, Stored>();
  defaults: unknown[] = [];
  /** `enablement` of the list (ADR-113); undefined leaves it out like a hub before ADR-113. */
  enablement: unknown[] | undefined = undefined;
  readonly puts: { id: string; body: Record<string, unknown> }[] = [];
  failPut: HubError[] = [];
  answerVersion: number | null = null;

  constructor(
    readonly t: CredWorld,
    readonly isPrivate: boolean = false,
  ) {
    this.workgroups = [t.wg];
    const fallback = t.client.request.bind(t.client);
    t.client.request = async (method: string, target: string, options: { body?: unknown } = {}) => {
      const enable = /^\/v1\/github-identities\/([^/]+)\/workgroups$/.exec(target);
      if (enable !== null && method === 'PUT') {
        t.client.calls.push({ method, target, body: options.body });
        const id = decodeURIComponent(enable[1]!);
        const wgs = (options.body as { wg_ids: string[] }).wg_ids;
        const others = (this.enablement ?? []).filter((item) => (item as { identity_id: string }).identity_id !== id);
        this.enablement = [...others, ...wgs.map((wg) => ({ identity_id: id, wg_id: wg }))];
        return {};
      }
      const match = /^\/v1\/github-identities\/([^/]+)$/.exec(target);
      if (match === null) return fallback(method, target, options);
      t.client.calls.push({ method, target, body: options.body });
      return this.handle(method, decodeURIComponent(match[1]!), options.body as Record<string, unknown>);
    };
    t.client.on('GET /v1/me/github-identities', (_body, target) => this.answer(target));
  }

  /** The list, or with a query the page of it that `agent_hub.github.listing` answers: of one owner, its primary record
   *  or default first, no `choices`; `before` is the place in the list. */
  answer(target: string) {
    if (!target.includes('?')) return this.list();
    const query = new URLSearchParams(target.slice(target.indexOf('?')));
    const { identities, defaults, enablement } = this.list();
    const chosen = (defaults as { scope: string; identity_id: string }[])
      .filter((item) => item.scope === 'org')
      .map((item) => item.identity_id);
    const first = (item: { id: string; primary: boolean }) => Number(item.primary || chosen.includes(item.id));
    const owned = identities
      .filter((item) => item.owner_id === query.get('owner'))
      .sort((one, other) => first(other) - first(one));
    const start = Number(query.get('before') ?? 0);
    const end = start + Number(query.get('limit'));
    const page = owned.slice(start, end);
    const named = (item: unknown) => page.some((row) => row.id === (item as { identity_id: string }).identity_id);
    return {
      identities: page,
      defaults: defaults.filter(named),
      ...(enablement !== undefined && { enablement: enablement.filter(named) }),
      next_before: end < owned.length ? String(end) : null,
      total: owned.length,
    };
  }

  list() {
    return {
      identities: [...this.records.entries()].map(([id, item]) => ({
        id,
        owner_id: item.owner_id,
        owner_kind: item.owner_kind,
        primary: item.primary,
        version: item.version,
        epoch: item.epoch,
        created_at: TS,
        updated_at: TS,
        app: item.app ?? null,
      })),
      defaults: this.defaults,
      ...(this.enablement !== undefined && { enablement: this.enablement }),
      choices: this.choices ?? this.workgroups.map((wg) => this.choice(wg)),
    };
  }

  /** `choices` sent as they are; undefined: computed for `workgroups` (`choice`). */
  choices: unknown[] | undefined = undefined;
  /** The workgroups the user has access to (the world's workgroup; tests add more). */
  readonly workgroups: string[];

  /**
   * The choice of a workgroup of the world's organization as `agent_hub.github.identities` computes it (E-58; its test produces
   * `contracts/fixtures/api/github-identities-list.response/valid/choices.json`): the own records, then the company
   * records of the organization enabled for the workgroup – none in a private organization – and "Automatic": the
   * workgroup's default, else the organization's, each only while enabled. While a test sets no `enablement`, every
   * company record is enabled for the workgroup (the state migration 0060 left for a setup before ADR-113).
   */
  choice(wg: string) {
    const { org } = this.t;
    const enabled = (id: unknown) =>
      this.enablement === undefined ||
      this.enablement.some((item) => {
        const row = item as { identity_id: string; wg_id: string };
        return row.identity_id === id && row.wg_id === wg;
      });
    const records = [...this.records.entries()];
    const own = records.filter(([, item]) => item.owner_kind === 'user').map(([id]) => id);
    const company = this.isPrivate
      ? []
      : records
          .filter(([id, item]) => item.owner_kind === 'org' && item.owner_id === org && enabled(id))
          .map(([id]) => id);
    const named = (['wg', 'org'] as const).map(
      (scope) =>
        (this.defaults as { scope: string; scope_id: string; identity_id: string }[]).find(
          (item) => item.scope === scope && item.scope_id === (scope === 'wg' ? wg : org),
        )?.identity_id,
    );
    const automatic = this.isPrivate ? null : (named.find((id) => id !== undefined && enabled(id)) ?? null);
    return { wg_id: wg, usable: [...own, ...company], usable_others: company, automatic };
  }

  handle(method: string, id: string, body: Record<string, unknown>) {
    const found = this.records.get(id);
    if (method === 'GET') {
      if (found === undefined) throw new HubError('not_found', 404);
      return {
        owner_id: found.owner_id,
        owner_kind: found.owner_kind,
        primary: found.primary,
        record: found.record,
        app: found.app ?? null,
      };
    }
    this.puts.push({ id, body });
    const failure = this.failPut.shift();
    if (failure !== undefined) throw failure;
    if ((found?.version ?? 0) !== body.expected_version) throw new HubError('version_conflict', 409);
    const header = (body.record as Sealed).header as Record<string, unknown>;
    const org = body.owner_id !== this.t.me.id;
    this.records.set(id, {
      owner_id: body.owner_id as string,
      owner_kind: org ? 'org' : 'user',
      primary: found?.primary ?? false,
      record: body.record,
      version: header.version as number,
      epoch: header.epoch as number,
    });
    return { version: this.answerVersion ?? header.version };
  }
}

export async function sealed(
  t: CredWorld,
  options: {
    id?: string;
    owner?: string;
    author?: Actor;
    epoch?: number;
    version?: number;
    key?: Secret;
    body?: unknown;
    kind?: string;
    ts?: string;
  } = {},
): Promise<Sealed> {
  const header = newHeader({
    id: options.id ?? OWN,
    owner: options.owner ?? t.me.id,
    kind: options.kind ?? 'github',
    version: options.version ?? 1,
    epoch: options.epoch ?? 1,
    author: (options.author ?? t.me).id,
    ts: options.ts ?? TS,
  });
  return sealCredential(
    options.key ?? t.credKey,
    header,
    bodyJson(options.body ?? BODY),
    (options.author ?? t.me).identity.sig.privateKey,
  );
}

/** A team organization unless `private` (ADR-113: company accounts are offered only there). */
export async function world(options: { member?: boolean; private?: boolean } = {}) {
  const t = await credWorld({ private: false, ...options });
  const hub = new IdentityHub(t, options.private === true);
  return { t, hub };
}

export function own(hub: IdentityHub, id: string, record: unknown, extra: Partial<Stored> = {}) {
  hub.records.set(id, {
    owner_id: hub.t.me.id,
    owner_kind: 'user',
    primary: false,
    record,
    version: 1,
    epoch: 1,
    ...extra,
  });
}

export function company(hub: IdentityHub, id: string, extra: Partial<Stored> = {}) {
  hub.records.set(id, {
    owner_id: hub.t.org,
    owner_kind: 'org',
    primary: false,
    record: { header: {} },
    version: 1,
    epoch: 1,
    ...extra,
  });
}
