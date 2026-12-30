// The world around the one-step release in the Playwright suite (ADR-849 and ADR-1821 against the real hub), with
// node:crypto only (the spec process loads no module of the web client):
// - a simulated receiving device: its Ed25519 signing key and X25519 receive key; it proposes release texts through the
//   hub's own device API (`POST /v1/deploy-targets/{id}/proposals`, the request signed as ADR-849 section 3.6 says),
//   each text signed in `dfx-deploy-proposal` and sealed to the target's reader key (HPKE of section 3.4);
// - the trusted configuration of the release gate (`allowed_signers`, `device_sig.pub`, `target`) in the lane's own
//   temporary directory, which the global setup made and handed to the test hub (`--release-trust-fixture-dir`); no
//   other trust is ever read;
// - the facts a GitHub reader would keep (the release pull request, its computed merge, its green checks and what it
//   brings, ADR-1821 section 12), written into the lane's
//   database (the one that holds the test's deploy target) on the superuser connection of `AGENT_HUB_TEST_POSTGRES`.
import { execFileSync } from 'node:child_process';
import {
  createCipheriv,
  createHash,
  createHmac,
  createPublicKey,
  diffieHellman,
  generateKeyPairSync,
  type KeyObject,
  randomBytes,
  sign,
} from 'node:crypto';
import { chmodSync, writeFileSync } from 'node:fs';

export const PULL = 2274;
export const BASE = '1'.repeat(40);
export const TREE = '3'.repeat(40);

// --- encodings ---

const u32 = (value: number): Buffer => {
  const out = Buffer.alloc(4);
  out.writeUInt32BE(value);
  return out;
};
const str = (data: Buffer | string): Buffer => {
  const raw = typeof data === 'string' ? Buffer.from(data) : data;
  return Buffer.concat([u32(raw.length), raw]);
};
export const b64u = (raw: Uint8Array): string => Buffer.from(raw).toString('base64url');
export const fromB64u = (text: string): Buffer => Buffer.from(text, 'base64url');

/** Canonical JSON (sorted keys, no spaces; the values here are ASCII strings, integers and objects). */
function canonical(value: unknown): string {
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return `{${entries.map(([key, item]) => `${JSON.stringify(key)}:${canonical(item)}`).join(',')}}`;
}

/** A UUIDv7 (the ID of an entry). */
function uuid7(): string {
  const raw = randomBytes(16);
  raw.writeUIntBE(Date.now(), 0, 6);
  raw[6] = 0x70 | (raw[6]! & 0x0f);
  raw[8] = 0x80 | (raw[8]! & 0x3f);
  const hex = raw.toString('hex');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

// --- SSHSIG ---

const armor = (blob: Buffer): string => {
  const text = blob.toString('base64');
  const lines: string[] = [];
  for (let at = 0; at < text.length; at += 70) lines.push(text.slice(at, at + 70));
  return `-----BEGIN SSH SIGNATURE-----\n${lines.join('\n')}\n-----END SSH SIGNATURE-----\n`;
};

/** The approval key's line of an allowed-signers file (principal `ops`), from its 65-byte point and the RP ID. */
export function allowedSignersLine(point: Uint8Array, rpId: string): string {
  const blob = Buffer.concat([
    str('sk-ecdsa-sha2-nistp256@openssh.com'),
    str('nistp256'),
    str(Buffer.from(point)),
    str(rpId),
  ]);
  return `ops namespaces="dfx-deploy-prd" sk-ecdsa-sha2-nistp256@openssh.com ${blob.toString('base64')}`;
}

/** The simulated receiving device of the target `agent-core/agent-hub`. */
export interface Device {
  readonly signing: KeyObject;
  readonly signingPublic: Buffer;
  readonly kemPublic: Buffer;
  /** `ssh-ed25519 <base64>` as the gate's installer prints it (with a comment). */
  readonly line: string;
  /** The same line without the comment, as the hub keeps it. */
  readonly bareLine: string;
}

export function receivingDevice(): Device {
  const { privateKey: signing, publicKey } = generateKeyPairSync('ed25519');
  const signingPublic = fromB64u(publicKey.export({ format: 'jwk' }).x!);
  const kem = generateKeyPairSync('x25519');
  const kemPublic = fromB64u(kem.publicKey.export({ format: 'jwk' }).x!);
  const bareLine = `ssh-ed25519 ${Buffer.concat([str('ssh-ed25519'), str(signingPublic)]).toString('base64')}`;
  return { signing, signingPublic, kemPublic, line: `${bareLine} root@device`, bareLine };
}

/** `ssh-keygen -Y sign -n <namespace>` over `text` with the device's key (sha512). */
function sshsign(by: Device, text: string, namespace: string): string {
  const digest = createHash('sha512').update(text).digest();
  const data = Buffer.concat([Buffer.from('SSHSIG'), str(namespace), str(''), str('sha512'), str(digest)]);
  const raw = sign(null, data, by.signing);
  const keyBlob = Buffer.concat([str('ssh-ed25519'), str(by.signingPublic)]);
  const inner = Buffer.concat([str('ssh-ed25519'), str(raw)]);
  return armor(
    Buffer.concat([Buffer.from('SSHSIG'), u32(1), str(keyBlob), str(namespace), str(''), str('sha512'), str(inner)]),
  );
}

// --- HPKE (RFC 9180 base mode, DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, AES-256-GCM) ---

const hmac = (key: Buffer, data: Buffer): Buffer => createHmac('sha256', key).update(data).digest();
const KEM = Buffer.concat([Buffer.from('KEM'), Buffer.from([0x00, 0x20])]);
const SUITE = Buffer.concat([Buffer.from('HPKE'), Buffer.from([0x00, 0x20, 0x00, 0x01, 0x00, 0x02])]);
const extract = (salt: Buffer, label: string, ikm: Buffer, suite: Buffer) =>
  hmac(salt.length ? salt : Buffer.alloc(32), Buffer.concat([Buffer.from('HPKE-v1'), suite, Buffer.from(label), ikm]));
function expand(prk: Buffer, label: string, info: Buffer, length: number, suite: Buffer): Buffer {
  const labeled = Buffer.concat([
    Buffer.from([length >> 8, length & 255]),
    Buffer.from('HPKE-v1'),
    suite,
    Buffer.from(label),
    info,
  ]);
  let out: Buffer = Buffer.alloc(0);
  let block: Buffer = Buffer.alloc(0);
  for (let counter = 1; out.length < length; counter += 1) {
    block = hmac(prk, Buffer.concat([block, labeled, Buffer.from([counter])]));
    out = Buffer.concat([out, block]);
  }
  return out.subarray(0, length);
}

function hpkeSeal(recipient: Buffer, info: Buffer, plain: Buffer): Buffer {
  const eph = generateKeyPairSync('x25519');
  const enc = fromB64u(eph.publicKey.export({ format: 'jwk' }).x!);
  const pub = createPublicKey({ key: { kty: 'OKP', crv: 'X25519', x: b64u(recipient) }, format: 'jwk' });
  const dh = diffieHellman({ privateKey: eph.privateKey, publicKey: pub });
  const shared = expand(
    extract(Buffer.alloc(0), 'eae_prk', dh, KEM),
    'shared_secret',
    Buffer.concat([enc, recipient]),
    32,
    KEM,
  );
  const context = Buffer.concat([
    Buffer.from([0]),
    extract(Buffer.alloc(0), 'psk_id_hash', Buffer.alloc(0), SUITE),
    extract(Buffer.alloc(0), 'info_hash', info, SUITE),
  ]);
  const secret = extract(shared, 'secret', Buffer.alloc(0), SUITE);
  const key = expand(secret, 'key', context, 32, SUITE);
  const nonce = expand(secret, 'base_nonce', context, 12, SUITE);
  const cipher = createCipheriv('aes-256-gcm', key, nonce);
  return Buffer.concat([enc, cipher.update(plain), cipher.final(), cipher.getAuthTag()]);
}

// --- the device's writes ---

/** A release text of the pull request at `head` (the gate's order), valid 12 hours from now. */
export function releaseText(head: string, tree: string = TREE): string {
  const now = new Date();
  now.setUTCMilliseconds(0);
  const time = (at: Date) => `${at.toISOString().slice(0, 19)}Z`;
  const later = new Date(now.getTime() + 12 * 3_600_000);
  return (
    `dfx-agent-release-v1\nrepository DFXswiss/agent\nenvironment prd\ntarget agent-core/agent-hub\npull ${PULL}\n` +
    `branch main\nbase ${BASE}\nhead-branch staging\nhead ${head}\ntree ${tree}\nartifact source\n` +
    `issued ${time(now)}\nnot-after ${time(later)}\nnonce ${randomBytes(16).toString('hex')}\n`
  );
}

/** The device proposes `text` (ADR-849 sections 3.4 to 3.6): signed, sealed to the reader key, posted as itself;
 *  `signer` signs the text in its stead (a proposal whose device signature does not verify). */
export async function propose(
  by: Device,
  origin: string,
  target: string,
  reader: Buffer,
  text: string,
  signer: Device = by,
) {
  const notAfter = /\nnot-after (\S+)\n/.exec(text)![1]!;
  const meta = { not_after: notAfter, request: createHash('sha256').update(text).digest('hex') };
  const sig = sshsign(signer, text, 'dfx-deploy-proposal');
  return deviceWrite(by, origin, target, reader, 'proposal', meta, { sig, text, v: 1 });
}

/** The device reports its signed status `text` (the gate's `dfx-deploy-status-v1`), `deployed` its `meta`. */
export function report(by: Device, origin: string, target: string, reader: Buffer, text: string, deployed = '') {
  const sig = sshsign(by, text, 'dfx-deploy-status');
  return deviceWrite(by, origin, target, reader, 'status', { deployed }, { sig, text, v: 1 });
}

/** One entry of the device, sealed to the reader key and sent through the device API with its signed headers. */
async function deviceWrite(
  by: Device,
  origin: string,
  target: string,
  reader: Buffer,
  kind: 'proposal' | 'status',
  meta: Record<string, string>,
  content: Record<string, unknown>,
) {
  const header = {
    enc_alg: 'HPKE-X25519-A256GCM',
    id: uuid7(),
    kind,
    meta,
    target,
    ts: new Date().toISOString(),
    v: 1,
  };
  const plain = Buffer.from(canonical(content));
  const info = Buffer.concat([
    Buffer.from('agent.dfx.swiss/v1/deploy-entry\0reader\0'),
    Buffer.from(canonical(header)),
  ]);
  const body = canonical({ boxes: { reader: b64u(hpkeSeal(reader, info, plain)) }, header });
  const method = kind === 'proposal' ? 'POST' : 'PUT';
  const path = `/v1/deploy-targets/${target}/${kind === 'proposal' ? 'proposals' : 'status'}`;
  const time = `${new Date().toISOString().slice(0, 19)}Z`;
  const nonce = randomBytes(16).toString('hex');
  const request =
    `dfx-deploy-hub-request-v1\nmethod ${method}\npath ${path}\ntarget ${target}\ntime ${time}\nnonce ${nonce}\n` +
    `body-sha256 ${createHash('sha256').update(body).digest('hex')}\n`;
  const signature = sshsign(by, request, 'dfx-deploy-hub')
    .split('\n')
    .filter((line) => line !== '' && !line.startsWith('-----'))
    .join('');
  const answer = await fetch(`${origin}${path}`, {
    method,
    headers: {
      'content-type': 'application/json',
      'x-deploy-time': time,
      'x-deploy-nonce': nonce,
      'x-deploy-signature': signature,
    },
    body,
  });
  const found = (await answer.json()) as { seq: number };
  if (!answer.ok) throw new Error(`${method} ${path}: ${answer.status} ${JSON.stringify(found)}`);
  return found;
}

// --- the hub's host and the GitHub reader ---

/** `AGENT_HUB_TEST_POSTGRES` (a URL or a key=value conninfo) on another database of the same server. */
export function onDatabase(admin: string, name: string): string {
  if (!/^postgres(ql)?:\/\//.test(admin)) return `${admin} dbname=${name}`; // a later `dbname` overrides
  const url = new URL(admin);
  url.pathname = `/${name}`;
  return url.toString();
}

export function psql(connection: string, statement: string): string {
  return execFileSync('psql', [connection, '-v', 'ON_ERROR_STOP=1', '-Atc', statement], { stdio: 'pipe' })
    .toString()
    .trim();
}

const q = (value: string): string => `'${value.replace(/'/g, "''")}'`;
const lanes = new Map<string, string>();

/** The lane's database: of the test hubs' throwaway databases, the one that holds the deploy target `target`. */
function laneDatabase(target: string): string {
  const known = lanes.get(target);
  if (known !== undefined) return known;
  const admin = process.env.AGENT_HUB_TEST_POSTGRES!;
  const names = psql(admin, "SELECT datname FROM pg_database WHERE datname LIKE 't\\_web\\_%'").split('\n');
  for (const name of names) {
    const connection = onDatabase(admin, name);
    try {
      if (psql(connection, `SELECT 1 FROM hub.deploy_target WHERE id = ${q(target)}`) === '1') {
        lanes.set(target, connection);
        return connection;
      }
    } catch {
      // a database without the hub's tables (a role's or one still migrating)
    }
  }
  throw new Error(`no test hub database holds the deploy target ${target}`);
}

/** One SQL statement in the database of the lane that holds the deploy target `target`. */
export const sql = (target: string, statement: string): string => psql(laneDatabase(target), statement);

/** The merge facts of a green release pull request as the hub's reader keeps them (`hub.core_pull_facts.facts`). */
const GREEN = {
  open: true,
  draft: false,
  fork: false,
  draft_hold: 'none',
  base_listed: false,
  base_release: true,
  base_default: false,
  base_excluded: true,
  base_release_rule: true,
  guard: 'missing',
  review2: 'missing',
  checks: 'success',
  heavy_rows: 'success', // every build names the state of the rows; facts without it decide nothing (ADR-3478)
  migrations: 'undeclared',
  mergeable: true,
  changes_requested: false,
  criteria: true,
  protected: true,
  approvals: 0,
  head_at: '2026-12-18T11:00:00.000Z',
  change_class: 'none',
  class_check: null,
  review1: 'missing',
  head_release: true,
  guard_source: 'status',
  migration_files: false,
  wording: true,
  merge_methods: ['merge'],
  light_missing: false,
  red_checks: false,
  class_owed: null,
  draft_held_at: null,
  merge_policy: {
    config: {
      a38: { exclude: ['staging', 'main'] },
      lifecycle: {
        enabled: true,
        auto_ready: true,
        required_workflows: ['.github/workflows/platform-pr-check.yml'],
      },
    },
    release_gate: 'success',
  },
};

/** The release pull request staging -> main of dfxswiss/agent as the hub's reader keeps it, open, with its merge facts
 *  (in the lane of the deploy target `target`). Both rows take a UUIDv7 as the hub gives its rows (`new_id`): the
 *  open-pull sweep audits the pull request's row as `pr.unattended` with its ID as `pull_id`, which must be one. */
export function releasePull(target: string, org: string, head: string, tree: string = TREE): void {
  sql(
    target,
    `INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds) SELECT ${q(uuid7())}::uuid, ` +
      `${q(org)}, 'dfxswiss/agent', now(), 'ok', 60 WHERE NOT EXISTS (SELECT 1 FROM hub.core_repo WHERE org_id = ` +
      `${q(org)} AND full_name = 'dfxswiss/agent')`,
  );
  sql(
    target,
    `INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, ` +
      `created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT ${q(uuid7())}::uuid, ` +
      `${q(org)}, r.id, ${PULL}, 'Release: staging -> main', 'github-actions', false, 'open', 'main', 'staging', ` +
      `${q(head)}, now(), now(), 'release', true, false, true, now(), 'reconcile' FROM hub.core_repo r WHERE ` +
      `r.org_id = ${q(org)} AND r.full_name = 'dfxswiss/agent' ON CONFLICT (repo_id, number) DO UPDATE SET ` +
      `head_sha = EXCLUDED.head_sha, state = 'open', updated_at = now(), read_at = now()`,
  );
  // the tips of both branches: where a review of the release starts and that the head is the repository's own
  sql(
    target,
    `INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha) SELECT b.id, ${q(org)}, r.id, b.name, ` +
      `now(), b.sha FROM hub.core_repo r CROSS JOIN (VALUES (${q(uuid7())}::uuid, 'main', ${q(BASE)}), ` +
      `(${q(uuid7())}::uuid, 'staging', ${q(head)})) AS b(id, name, sha) WHERE r.org_id = ${q(org)} AND ` +
      `r.full_name = 'dfxswiss/agent' ON CONFLICT (repo_id, name) DO UPDATE SET head_sha = EXCLUDED.head_sha`,
  );
  sql(
    target,
    `INSERT INTO hub.release_fact (org_id, number, head_sha, main_sha, merge_sha, parent_base, parent_head, tree, ` +
      `read_at) VALUES (${q(org)}, ${PULL}, ${q(head)}, ${q(BASE)}, ${q('c'.repeat(40))}, ${q(BASE)}, ${q(head)}, ` +
      `${q(tree)}, now()) ON CONFLICT (org_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, ` +
      `parent_head = EXCLUDED.parent_head, tree = EXCLUDED.tree, read_at = now()`,
  );
  sql(
    target,
    `INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at, ` +
      `source_read_at) SELECT r.id, ${PULL}, ${q(org)}, ${q(head)}, 'main', ${q(JSON.stringify(GREEN))}::jsonb, true, ` +
      `now(), now() + interval '1 day' FROM hub.core_repo r WHERE r.org_id = ${q(org)} AND ` +
      `r.full_name = 'dfxswiss/agent' ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, ` +
      `built_at = now(), source_read_at = EXCLUDED.source_read_at`,
  );
  sql(
    target,
    `INSERT INTO hub.release_overview (org_id, number, head_sha, base_sha, contained, contained_total, migrations, switches, ` +
      `read_at) VALUES (${q(org)}, ${PULL}, ${q(head)}, ${q(BASE)}, ARRAY[2270], 1, '{"hub": [], "runner": []}', ` +
      `ARRAY[]::text[], now()) ON CONFLICT (org_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, read_at = now()`,
  );
  // the default merge constraints of the target's workgroup as its person publishes them: without them the hub merges
  // nothing for it (`merge_criteria`)
  sql(
    target,
    `INSERT INTO hub.wg_merge_constraints (wg_id, org_id, scope_seq, event_id, passed_verdicts, verdict_profile, ` +
      `checks_green, github_approvals, separate_duties, protected_branches, published_kind, published_by, published_at) ` +
      `SELECT t.wg_id, t.org_id, COALESCE(e.scope_seq, 0), e.id, 0, 'review', false, 0, false, ARRAY[]::text[], 'user', ` +
      `t.created_by, now() FROM hub.deploy_target t LEFT JOIN LATERAL (SELECT scope_seq, id FROM hub.event WHERE ` +
      `scope_id = t.wg_id AND kind = 'settings.workgroup' ORDER BY scope_seq DESC LIMIT 1) e ON true WHERE ` +
      `t.id = ${q(target)} ON CONFLICT (wg_id) DO NOTHING`,
  );
}

/** Makes the trusted configuration in `dir` unsafe (the allowlist writable by others): the hub then trusts nothing. */
export function unsafeTrust(dir: string): void {
  chmodSync(`${dir}/allowed_signers`, 0o666);
}

/** Writes the trusted configuration into the lane's temporary directory `dir`: regular files of the hub process's
 *  user, writable by nobody else. */
export function trust(dir: string, target: string, deviceLine: string, lines: readonly string[]): void {
  chmodSync(dir, 0o700);
  const files: [string, string][] = [
    ['allowed_signers', lines.map((line) => `${line}\n`).join('')],
    ['device_sig.pub', `${deviceLine}\n`],
    ['target', `${target}\n`],
  ];
  for (const [name, text] of files) {
    writeFileSync(`${dir}/${name}`, text);
    chmodSync(`${dir}/${name}`, 0o644);
  }
}
