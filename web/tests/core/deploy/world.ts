// Test helpers of the deploy mailbox and the one-step release: a device that signs like `ssh-keygen -Y sign` (Ed25519
// SSHSIG, deterministic), release texts, proposal entries sealed to a reader, and a software approval passkey that
// answers WebAuthn `get` ceremonies with real P-256 signatures (a `Credentials` for the flows).
import type { Credentials } from '../../../src/core/account/ceremony';
import { ed25519KeyPair, ed25519Sign, x25519KeyPair } from '../../../src/core/crypto/keys';
import { sha256 } from '../../../src/core/crypto/subtle';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { concat, toHex, utf8 } from '../../../src/core/encoding/bytes';
import { uuid7 } from '../../../src/core/encoding/ids';
import { type EntryHeader, ENC_ALG, sealEntry } from '../../../src/core/deploy/mailbox';
import {
  b64,
  clientDataPrefix,
  ed25519KeyBlob,
  NS_PROPOSAL,
  signedData,
  type SshsigHash,
} from '../../../src/core/deploy/sshsig';

/** The `code` of whatever `run` throws or rejects with (a `CryptoError`, `HubError`, `RequestError` or `TextRefused`'s
 *  `reason`); `'none'` if it succeeds. */
export async function failure(run: () => unknown): Promise<string> {
  try {
    await run();
  } catch (error) {
    const found = error as { code?: string; reason?: string };
    return found.code ?? found.reason ?? String(error);
  }
  return 'none';
}

export const TARGET = '0193d5c4-8f00-7000-8000-000000000001';
/** 2026-12-19T10:00:00Z: one hour after `releaseText`'s default issue time. */
export const NOW = Date.UTC(2026, 11, 19, 10, 0, 0);

function u32(value: number): Uint8Array {
  return new Uint8Array([(value >>> 24) & 255, (value >>> 16) & 255, (value >>> 8) & 255, value & 255]);
}

function str(data: Uint8Array | string): Uint8Array {
  const raw = typeof data === 'string' ? utf8(data) : data;
  return concat(u32(raw.length), raw);
}

/** The armor of an SSHSIG blob, as `ssh-keygen` writes it (70 characters per line). */
export function armor(blob: Uint8Array): string {
  const text = b64(blob);
  const lines: string[] = [];
  for (let at = 0; at < text.length; at += 70) lines.push(text.slice(at, at + 70));
  return `-----BEGIN SSH SIGNATURE-----\n${lines.join('\n')}\n-----END SSH SIGNATURE-----\n`;
}

/** The parts of an Ed25519 SSHSIG blob, each replaceable by a test. */
export interface SshsigParts {
  magic?: Uint8Array;
  version?: number;
  keyBlob?: Uint8Array;
  namespace?: Uint8Array | string;
  reserved?: Uint8Array | string;
  hash?: string;
  inner?: Uint8Array;
  tail?: Uint8Array;
}

export function sshsigBlob(parts: Required<Omit<SshsigParts, 'tail'>> & { tail?: Uint8Array }): Uint8Array {
  return concat(
    parts.magic,
    u32(parts.version),
    str(parts.keyBlob),
    str(parts.namespace),
    str(parts.reserved),
    str(parts.hash),
    str(parts.inner),
    parts.tail ?? new Uint8Array(0),
  );
}

/** A device: its Ed25519 signing key (from a seed) and its X25519 receive key. */
export async function device(name = 'device') {
  const sig = await ed25519KeyPair(await sha256(utf8(`${name} sig`)));
  const kem = await x25519KeyPair(await sha256(utf8(`${name} kem`)));
  const line = `ssh-ed25519 ${b64(ed25519KeyBlob(sig.publicKey))} root@device`;
  /** `ssh-keygen -Y sign -n <namespace>` over `text`; `parts` replaces parts of the blob. */
  const sign = async (
    text: string,
    namespace = NS_PROPOSAL,
    hash: SshsigHash = 'sha512',
    parts: SshsigParts = {},
  ): Promise<string> => {
    const raw = await ed25519Sign(sig.privateKey, await signedData(utf8(text), namespace, hash));
    return armor(
      sshsigBlob({
        magic: utf8('SSHSIG'),
        version: 1,
        keyBlob: ed25519KeyBlob(sig.publicKey),
        namespace,
        reserved: '',
        hash,
        inner: concat(str('ssh-ed25519'), str(raw)),
        ...parts,
      }),
    );
  };
  return { sig, kem, line, sign };
}

export type Device = Awaited<ReturnType<typeof device>>;

/** A release text of `pull` (the gate's order), with lines replaced by `change`. */
export function releaseText(pull = 2274, change: Record<string, string> = {}): string {
  const values: Record<string, string> = {
    repository: 'DFXswiss/agent',
    environment: 'prd',
    target: 'agent-core/agent-hub',
    pull: String(pull),
    branch: 'main',
    base: '1'.repeat(40),
    'head-branch': 'staging',
    head: '2'.repeat(40),
    tree: '3'.repeat(40),
    artifact: 'source',
    issued: '2026-12-19T09:00:00Z',
    'not-after': '2026-12-20T09:00:00Z',
    nonce: '0123456789abcdef'.repeat(2),
    ...change,
  };
  return `dfx-agent-release-v1\n${Object.entries(values)
    .map(([key, value]) => `${key} ${value}`)
    .join('\n')}\n`;
}

export const requestIdOf = async (text: string): Promise<string> => toHex(await sha256(utf8(text)));

export const COMMIT = '0123456789abcdef0123456789abcdef01234567';
export const BASE = 'fedcba9876543210fedcba9876543210fedcba98';

/** A production deploy request of the gate (`dfx-deploy-approval-v1`, ADR-849 section 3.3) in its order, valid from
 *  one hour before `NOW` for 24 hours, with lines replaced by `change` (`null` drops a line). */
export function approvalText(change: Record<string, string | null> = {}, artifacts = ['source']): string {
  const head: Record<string, string | null> = {
    repository: 'example-org/service',
    environment: 'prd',
    branch: 'main',
    target: 'host-a/api/service',
    commit: COMMIT,
    base: BASE,
    rollback: 'no',
  };
  const tail: Record<string, string | null> = {
    issued: '2026-12-19T09:00:00Z',
    'not-after': '2026-12-20T09:00:00Z',
    nonce: '9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f',
  };
  const lines = (fields: Record<string, string | null>) =>
    Object.entries({ ...fields, ...Object.fromEntries(Object.entries(change).filter(([key]) => key in fields)) })
      .filter(([, value]) => value !== null)
      .map(([key, value]) => `${key} ${value}`);
  return ['dfx-deploy-approval-v1', ...lines(head), ...artifacts.map((item) => `artifact ${item}`), ...lines(tail)]
    .join('\n')
    .concat('\n');
}

/** A header of `kind` for the target. */
export function header(kind: EntryHeader['kind'], meta: Record<string, string>, target = TARGET): EntryHeader {
  return { v: 1, id: uuid7(NOW), target, kind, ts: '2026-12-19T09:00:05.000Z', meta, enc_alg: ENC_ALG };
}

/** A proposal of `text` signed by `by`, sealed to `reader`; `meta` replaces values of its meta. */
export async function proposal(
  by: Device,
  reader: Uint8Array,
  text: string,
  options: { sig?: string; meta?: Record<string, string>; target?: string } = {},
): Promise<unknown> {
  const notAfter = /\nnot-after (\S+)\n/.exec(text)?.[1] ?? '2026-12-20T09:00:00Z';
  const meta = { not_after: notAfter, request: await requestIdOf(text), ...options.meta };
  const sig = options.sig ?? (await by.sign(text));
  return sealEntry(header('proposal', meta, options.target), { sig, text, v: 1 }, { reader } as never);
}

/** A software approval passkey for the RP ID `rpId` and origin `origin`: `get()` signs the challenge as an
 *  authenticator does, for its own credential only. `refuse` makes the next ceremony fail with that error name. */
export async function approvalAuthenticator(rpId: string, origin: string) {
  const params = { name: 'ECDSA', namedCurve: 'P-256' };
  const keys: { id: Uint8Array; pair: CryptoKeyPair; point: Uint8Array; counter: number }[] = [];
  const state = {
    refuse: null as string | null,
    lastGet: null as PublicKeyCredentialRequestOptions | null,
    /** The `get()` ceremonies so far, each one gesture of the person. */
    gestures: 0,
    /** Answer with another credential's ID than the one asked for. */
    wrongId: false,
  };
  const add = async (id: Uint8Array) => {
    const pair = (await crypto.subtle.generateKey(params, true, ['sign', 'verify'])) as CryptoKeyPair;
    const point = new Uint8Array(await crypto.subtle.exportKey('raw', pair.publicKey));
    keys.push({ id, pair, point, counter: 0 });
    return { id: b64uEncode(id), point: b64uEncode(point) };
  };
  const credentials: Credentials = {
    create: async () => {
      throw new Error('not here');
    },
    get: async ({ publicKey }) => {
      state.lastGet = publicKey;
      state.gestures += 1;
      if (state.refuse !== null) {
        const error = new Error('refused');
        error.name = state.refuse;
        state.refuse = null;
        throw error;
      }
      const wanted = b64uEncode(publicKey.allowCredentials![0]!.id as Uint8Array);
      const key = keys.find((item) => b64uEncode(item.id) === wanted)!;
      key.counter += 1;
      const challenge = new Uint8Array(publicKey.challenge as Uint8Array);
      const clientDataJSON = concat(clientDataPrefix(challenge, origin), utf8('}'));
      const authenticatorData = concat(await sha256(utf8(rpId)), new Uint8Array([0x05, 0, 0, 0, key.counter]));
      const signed = concat(authenticatorData, await sha256(clientDataJSON));
      const raw = new Uint8Array(
        await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, key.pair.privateKey, signed),
      );
      return {
        rawId: state.wrongId ? new Uint8Array([9, 9]) : key.id,
        response: { clientDataJSON, authenticatorData, signature: der(raw) },
        getClientExtensionResults: () => ({}),
      };
    },
  };
  return { credentials, add, state };
}

function derInteger(raw: Uint8Array): Uint8Array {
  let at = 0;
  while (at < raw.length - 1 && raw[at] === 0) at++;
  const value = raw[at]! & 0x80 ? concat(new Uint8Array([0]), raw.subarray(at)) : raw.subarray(at);
  return concat(new Uint8Array([0x02, value.length]), value);
}

/** A raw `r || s` P-256 signature as DER. */
export function der(raw: Uint8Array): Uint8Array {
  const body = concat(derInteger(raw.subarray(0, 32)), derInteger(raw.subarray(32)));
  return concat(new Uint8Array([0x30, body.length]), body);
}
