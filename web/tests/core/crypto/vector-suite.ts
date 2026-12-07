// CON-02 (TypeScript side): the shared vectors of contracts/vectors/ (read directly from the repository) checked
// against src/core byte for byte. The suite is framework-free so that it runs unchanged in Vitest (Node WebCrypto,
// tests/core/crypto/vectors.test.ts) and in Chromium (browser WebCrypto, e2e/core-interop.spec.ts).
//
// Positive vectors are reproduced, not only opened: every seal is repeated with the vector's fixed nonce, salt or
// ephemeral key and must give the identical bytes. Negative vectors are replayed through `OPS` – the TypeScript twin
// of `agent_hub.crypto.vectors.OPS` – and must fail with exactly the stated code.
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { concat, fromHex, fromUtf8, toHex, utf8 } from '../../../src/core/encoding/bytes';
import { uuid7 } from '../../../src/core/encoding/ids';
import { bodyJson, canonical, canonicalText, parseJson } from '../../../src/core/encoding/json';
import { formatTime, parseTime } from '../../../src/core/encoding/time';
import { aesKey, seal as aeadSeal } from '../../../src/core/crypto/aead';
import * as agent from '../../../src/core/crypto/agent';
import * as attachment from '../../../src/core/crypto/attachment';
import * as browserframe from '../../../src/core/crypto/browserframe';
import * as bundle from '../../../src/core/crypto/bundle';
import * as context from '../../../src/core/crypto/context';
import * as runlog from '../../../src/core/crypto/runlog';
import * as credential from '../../../src/core/crypto/credential';
import * as dedupe from '../../../src/core/crypto/dedupe';
import * as enroll from '../../../src/core/crypto/enroll';
import { CryptoError } from '../../../src/core/crypto/errors';
import * as event from '../../../src/core/crypto/event';
import * as hpke from '../../../src/core/crypto/hpke';
import * as identityProof from '../../../src/core/crypto/identity';
import * as invite from '../../../src/core/crypto/invite';
import * as kdf from '../../../src/core/crypto/kdf';
import * as keys from '../../../src/core/crypto/keys';
import { PREFIX } from '../../../src/core/crypto/labels';
import * as recovery from '../../../src/core/crypto/recovery';
import * as request from '../../../src/core/crypto/request';
import { Secret } from '../../../src/core/crypto/secret';
import { subtle } from '../../../src/core/crypto/subtle';
import * as wrap from '../../../src/core/crypto/wrap';
import { deriveTitle } from '../../../src/core/tasks/title';

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- vector files are untyped JSON
type Any = any;

const TEXTS = import.meta.glob<string>('../../../../contracts/vectors/*.json', {
  eager: true,
  query: '?raw',
  import: 'default',
});

/**
 * Every vector file of the repository by name (`encoding`, `log-events`, …), read as text and parsed by the strict
 * `parseJson` of the core (unsafe integers allowed: `canonical_unsafe_integer` carries 2**53 on purpose).
 */
export const VECTOR_FILES: Record<string, Any> = Object.fromEntries(
  Object.entries(TEXTS).map(([path, text]) => [
    /([^/]+)\.json$/.exec(path)![1]!,
    parseJson(utf8(text), { unsafeIntegers: 'number' }),
  ]),
);

/** The task title cases (`contracts/tasks/title.json`, data shared with the runner, outside the crypto vectors). */
export const TITLE_CASES: Any = parseJson(
  utf8(
    import.meta.glob<string>('../../../../contracts/tasks/title.json', {
      eager: true,
      query: '?raw',
      import: 'default',
    })['../../../../contracts/tasks/title.json']!,
  ),
);

/** The vector files this package consumes (04-crypto.md sections 1-4); the title cases come on top. */
export const CONSUMED = [
  'agent',
  'attachment',
  'browserframe',
  'bundle',
  'context',
  'credential',
  'dedupe',
  'encoding',
  'enroll',
  'event',
  'identity',
  'invite',
  'kdf',
  'keys',
  'recovery',
  'request',
  'runlog',
  'wrap',
];

export interface Check {
  readonly name: string;
  readonly run: () => Promise<void>;
}

export class Mismatch extends Error {}

/** JSON with object keys sorted (by UTF-16 code unit; only for comparing values). */
export function stable(value: unknown): string {
  return JSON.stringify(value, (_key, item: unknown) =>
    item !== null && typeof item === 'object' && !Array.isArray(item) && !(item instanceof Uint8Array)
      ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)))
      : item,
  );
}

export function same(actual: unknown, expected: unknown, what: string): void {
  const normalise = (value: unknown) => (value instanceof Uint8Array ? b64uEncode(value) : value);
  const [left, right] = [stable(normalise(actual)), stable(normalise(expected))];
  if (left !== right) throw new Mismatch(`${what}: ${left.slice(0, 200)} != ${right.slice(0, 200)}`);
}

const b = (value: unknown) => b64uDecode(value);
const file = (name: string): Any => (name === 'title' ? TITLE_CASES : VECTOR_FILES[name]);
const PROBE_NONCE = new Uint8Array(12);
const PROBE = utf8('agent.dfx.swiss key probe');

/** Proves that a non-extractable AES-GCM key equals raw bytes: both encrypt a probe block identically. */
export async function sameAesKey(key: CryptoKey, raw: unknown, what: string): Promise<void> {
  same(
    await aeadSeal(key, PROBE_NONCE, PROBE, PROBE),
    await aeadSeal(await aesKey(b(raw)), PROBE_NONCE, PROBE, PROBE),
    what,
  );
}

/** Proves that a non-extractable HMAC key equals raw bytes: both sign a probe identically. */
export async function sameHmacKey(key: CryptoKey, raw: unknown, what: string): Promise<void> {
  const imported = await subtle.importKey('raw', b(raw), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  same(
    new Uint8Array(await subtle.sign('HMAC', key, PROBE)),
    new Uint8Array(await subtle.sign('HMAC', imported, PROBE)),
    what,
  );
}

/** A P-256 key from its scalar (PKCS#8 without the optional public key) and its 65-byte public point. */
export async function p256FromScalar(scalar: Uint8Array): Promise<keys.KeyPair> {
  const prefix = fromHex('3041020100301306072a8648ce3d020106082a8648ce3d0301070427302502010104' + '20');
  const pkcs8 = concat(prefix, scalar);
  const algorithm = { name: 'ECDSA', namedCurve: 'P-256' };
  const jwk = await subtle.exportKey('jwk', await subtle.importKey('pkcs8', pkcs8, algorithm, true, ['sign']));
  const privateKey = await subtle.importKey('pkcs8', pkcs8, algorithm, false, ['sign']);
  return { privateKey, publicKey: concat(new Uint8Array([4]), b(jwk.x), b(jwk.y)) };
}

const identity = (name: string) => {
  const actor = file('keys').identities[name];
  return keys.Identity.fromRaw(b(actor.kem_sk), b(actor.sig_sk));
};
const target = (a: Any): wrap.WrapTarget => ({
  scope: a.scope,
  scope_id: a.scope_id,
  epoch: a.epoch,
  recipient: a.recipient,
});
const saltNonce = (header: Any) => [b(header.salt), b(header.nonce)] as const;
const kem = (raw: unknown) => keys.x25519KeyPair(b(raw));
const accountFields = (a: Any): agent.AccountFields => ({
  agentId: a.agent_id,
  agentKem: b(a.agent_pub.kem),
  agentSig: b(a.agent_pub.sig),
  inviteId: a.invite_id,
  method: a.method,
  userId: a.user_id,
  userKem: b(a.pub.kem),
  userSig: b(a.pub.sig),
});
const recoverFields = (a: Any): agent.RecoverFields => ({
  agentId: a.agent_id,
  agentKem: b(a.agent_pub.kem),
  agentSig: b(a.agent_pub.sig),
  challenge: b(a.challenge),
  method: a.method,
  userId: a.user_id,
});

/** The TypeScript twin of `agent_hub.crypto.vectors.OPS` (the operations negative vectors name). */

/** The binding of a sealed pull-request link body from its snake_case vector fields. */
function prLinkBinding(a: Any): context.PrLinkBinding {
  return { wgId: a.wg_id, epoch: a.epoch, tag: a.tag, taskId: a.task_id, origin: a.origin };
}

export const OPS: Record<string, (a: Any) => Promise<unknown>> = {
  b64u_decode: async (a) => b64uDecode(a.text, a.length ?? undefined),
  canonical: async (a) => canonical(a.value),
  parse_time: async (a) => parseTime(a.text),
  kek_from_prf: async (a) => kdf.kekFromPrf(Secret.of(b(a.prf_output)), b(a.credential_id)),
  kek_from_recovery_code: async (a) => kdf.kekFromRecoveryCode(b(a.code)),
  recovery_id: async (a) => recovery.recoveryId(b(a.code)),
  invite_secrets: async (a) => invite.inviteSecrets(b(a.code)),
  ed25519_verify: async (a) => keys.ed25519Verify(b(a.public_key), b(a.signature), b(a.message)),
  p256_verify_raw: async (a) => keys.p256VerifyRaw(b(a.public_key), b(a.signature), b(a.message)),
  open_bundle: async (a) => bundle.openBundle(await aesKey(b(a.kek)), a.user_id, a.slot, a.sealed),
  hpke_open: async (a) => hpke.open(await kem(a.recipient_kem_sk), b(a.info), b(a.sealed)),
  unwrap_key: async (a) => wrap.unwrapKey(await kem(a.recipient_kem_sk), target(a), a.wrap),
  verify_wrap: async (a) => wrap.verifyWrap(b(a.wrapper_sig_pk), target(a), a.wrap, a.sig),
  verify_event: async (a) => event.verifyEvent(a.event, b(a.author_sig_pk)),
  open_event: async (a) => event.openEvent(Secret.of(b(a.scope_key)), a.event, b(a.author_sig_pk)),
  verify_credential: async (a) => credential.verifyCredential(a.record, b(a.author_sig_pk)),
  open_credential: async (a) => credential.openCredential(Secret.of(b(a.cred_key)), a.record, b(a.author_sig_pk)),
  verify_request: async (a) => request.verifyRequest(a.envelope, b(a.user_sig_pk)),
  open_request: async (a) => request.openRequest(await kem(a.device_kem_sk), a.envelope, b(a.user_sig_pk)),
  verify_response: async (a) => request.verifyResponse(a.envelope, b(a.device_sig_pk)),
  open_response: async (a) => request.openResponse(await kem(a.user_kem_sk), a.envelope, b(a.device_sig_pk)),
  parse_code: async (a) => invite.parseCode(a.text),
  parse_recovery_code: async (a) => recovery.parseRecoveryCode(a.text),
  open_package: async (a) => invite.openPackage(await invite.inviteSecrets(b(a.code)), a.sealed),
  verify_proof: async (a) => recovery.verifyProof(b(a.identity_sig_pk), a.user_id, b(a.challenge), a.proof),
  verify_enrollment: async (a) => enroll.verifyEnrollment(a.body, b(a.pk_inv)),
  verify_register: async (a) => invite.verifyRegister(b(a.pk_inv), a.user_id, b(a.challenge), a.inv_sig),
  verify_lookup: async (a) => invite.verifyLookup(b(a.pk_inv), a.invite_id, a.lookup_sig),
  dedupe_fields: async (a) => dedupe.dedupeFields(a.type, a.params),
  verify_pop: async (a) => agent.verifyPop(a.pairing_id, b(a.kem), b(a.sig), a.pop),
  open_identity: async (a) =>
    agent.openIdentity(await kem(a.agent_kem_sk), b(a.secret), a.agent_id, a.user_id, a.sealed),
  open_label: async (a) => agent.openLabel(await kem(a.user_kem_sk), a.agent_id, a.user_id, a.sealed),
  claim: async (a) => agent.claim(b(a.secret), a.agent_id, a.user_id),
  check_label: async (a) => agent.checkLabel(a.label),
  agent_code: async (a) => agent.agentCode(a.pairing_id, a.fp, b(a.nonce), a.origin),
  open_handover: async (a) => agent.openHandover(await kem(a.agent_kem_sk), a.agent_id, a.user_id, a.sealed),
  verify_account: async (a) => agent.verifyText(b(a.signer), a.signature, agent.accountText(accountFields(a))),
  verify_recover: async (a) => agent.verifyText(b(a.signer), a.signature, agent.recoverText(recoverFields(a))),
  verify_cert: async (a) =>
    agent.verifyCert(
      b(a.signer),
      a.cert,
      { agent: a.agent_id, pub: a.pub, user: a.user_id, gen: a.gen },
      a.versions ?? agent.CERT_VERSIONS,
    ),
  open_user: async (a) => agent.openUser(await kem(a.agent_kem_sk), b(a.secret), a.agent_id, a.user_id, a.sealed),
  verify_orchestrator_key: async (a) =>
    agent.verifyText(b(a.signer), a.signature, agent.orchestratorKeyText(a.fp, a.pairing_id, a.session_id)),
  verify_orchestrator_handover: async (a) =>
    agent.verifyText(b(a.signer), a.signature, agent.orchestratorHandoverText(a.ct, a.pairing_id, a.session_id)),
  verify_context_manifest: async (a) => context.verifyManifest(a.manifest, a.sig, b(a.author_sig_pk)),
  open_context: async (a) =>
    context.openContext(Secret.of(b(a.workgroup_key)), a.manifest, a.sig, b(a.author_sig_pk), a.chunks.map(b)),
  open_context_chunk: async (a) => context.openChunk(await aesKey(b(a.key)), a.object, a.index, b(a.sealed)),
  pr_link_tag: async (a) => context.prLinkTag(await context.prLinkKey(Secret.of(b(a.workgroup_key))), a.repo, a.number),
  verify_log_manifest: async (a) => runlog.verifyManifest(a.manifest, a.sig, b(a.author_sig_pk)),
  open_log: async (a) =>
    runlog.openLog(Secret.of(b(a.workgroup_key)), a.manifest, a.sig, b(a.author_sig_pk), a.chunks.map(b)),
  open_log_chunk: async (a) => runlog.openChunk(await aesKey(b(a.key)), a.object, a.index, b(a.sealed)),
  check_attachment_ref: async (a) => attachment.checkRef(a.ref),
  check_attachment_refs: async (a) => attachment.checkRefs(a.refs),
  open_attachment: async (a) => attachment.openAttachment(Secret.of(b(a.workgroup_key)), a.ref, a.chunks.map(b)),
  open_attachment_chunk: async (a) => attachment.openChunk(await aesKey(b(a.key)), a.object, a.index, b(a.sealed)),
  open_pr_link: async (a) =>
    context.openPrLink(
      await context.prLinkBodyKey(Secret.of(b(a.workgroup_key))),
      await context.prLinkKey(Secret.of(b(a.workgroup_key))),
      prLinkBinding(a),
      a.sealed,
    ),
  check_frame: async (a) => browserframe.checkFrame(a.frame),
  open_frame: async (a) =>
    browserframe.openFrame(Secret.of(b(a.workgroup_key)), a.frame, { session: a.session, wg: a.wg }),
};

/** Operations whose name one vector file uses for its own function (`agent.json` `parse_code`: the agent and return
 * codes of ADR-067, not the invitation code); the Python generator keeps one `OPS` per area. */
export const FILE_OPS: Record<string, Record<string, (a: Any) => Promise<unknown>>> = {
  agent: { parse_code: async (a) => agent.parseCode(a.text, a.length) },
};

/** Runs `op(args)` and returns the error code it fails with (`null` if it succeeds; other errors propagate). */
export async function refusal(op: string, args: unknown, name = ''): Promise<string | null> {
  try {
    await (FILE_OPS[name]?.[op] ?? OPS[op])!(args);
  } catch (error) {
    if (error instanceof CryptoError) return error.code;
    throw error;
  }
  return null;
}

/** One check per negative vector of every consumed file. */
export function negativeChecks(): Check[] {
  return [...CONSUMED, 'title'].flatMap((name) =>
    (file(name).invalid as Any[]).map((vector) => ({
      name: `${name}: invalid ${vector.op}:${vector.name}`,
      run: async () => {
        if (!Object.hasOwn(OPS, vector.op)) throw new Mismatch(`unknown op ${vector.op}`);
        same(await refusal(vector.op, vector.args, name), vector.error, `${vector.op}:${vector.name}`);
      },
    })),
  );
}

const POSITIVE: Record<string, (data: Any) => Promise<void>> = {
  agent: async (data) => {
    const ag = data.agent;
    const user = data.user;
    same(await agent.fingerprint(b(ag.kem), b(ag.sig)), data.fingerprint, 'fingerprint');
    same(agent.popText(ag.id, b(ag.kem), b(ag.sig)), data.pop.text, 'pop text');
    await agent.verifyPop(ag.id, b(ag.kem), b(ag.sig), data.pop.signature);
    const signer = await keys.ed25519KeyPair(b(ag.sig_sk));
    same(signer.publicKey, ag.sig, 'agent sig key');
    same(await keys.ed25519Sign(signer.privateKey, b(data.pop.text)), data.pop.signature, 'pop signature');
    const agentKem = await kem(ag.kem_sk);
    same(agentKem.publicKey, ag.kem, 'agent kem key');
    const sec = data.secret;
    await sameAesKey(await agent.bundleKey(b(sec.secret), ag.id, user.id), sec.bundle_key, 'bundle key');
    const claimed = await agent.claim(Secret.of(b(sec.secret)), ag.id, user.id);
    same(claimed, sec.claim, 'claim');
    same(await agent.claimHash(claimed), sec.claim_hash, 'claim hash');
    const id = data.identity;
    same(agent.identityInfo(ag.id, user.id), id.info, 'identity info');
    const plain = parseJson(utf8(id.plaintext)) as Any;
    const identityOf = await keys.Identity.fromRaw(b(plain.kem), b(plain.sig));
    same(identityOf.public(), { kem: user.kem, sig: user.sig }, 'user identity');
    same(fromUtf8(bundle.bundlePlaintext(identityOf)), id.plaintext, 'identity plaintext');
    const fixed = { nonce: b(id.nonce), ephemeral: b(id.ephemeral_sk) };
    same(await agent.sealIdentity(b(ag.kem), b(sec.secret), ag.id, user.id, identityOf, fixed), id.sealed, 'sealed');
    same(
      (await agent.openIdentity(agentKem, b(sec.secret), ag.id, user.id, id.sealed)).public(),
      identityOf.public(),
      'opened identity',
    );
    const lab = data.label;
    same(agent.labelInfo(ag.id, user.id), lab.info, 'label info');
    same(await agent.sealLabel(b(user.kem), ag.id, user.id, lab.value, b(lab.ephemeral_sk)), lab.sealed, 'label');
    same(await agent.openLabel(await kem(user.kem_sk), ag.id, user.id, lab.sealed), lab.value, 'opened label');
    const rem = data.remote;
    const nonce = b(rem.nonce);
    same(agent.codeInput(ag.id, data.fingerprint, nonce, rem.origin), rem.code_input, 'code input');
    same(await agent.agentCode(ag.id, data.fingerprint, nonce, rem.origin), rem.agent_code, 'agent code');
    same(agent.formatCode(rem.agent_code), rem.agent_code_shown, 'agent code shown');
    const ho = rem.handover;
    same(agent.handoverInfo(ag.id, user.id), ho.info, 'handover info');
    same(fromUtf8(agent.handoverPlaintext(b(sec.secret), ho.root_key)), ho.plaintext, 'handover plaintext');
    const sealedHandover = await agent.sealHandover(
      b(ag.kem),
      ag.id,
      user.id,
      b(sec.secret),
      ho.root_key,
      b(ho.ephemeral_sk),
    );
    same(sealedHandover, ho.sealed, 'handover');
    const handover = await agent.openHandover(agentKem, ag.id, user.id, ho.sealed);
    same({ k: handover.rootKey, r: b64uEncode(handover.secret) }, { k: ho.root_key, r: sec.secret }, 'opened handover');
    same(agent.returnInfo(ag.id, user.id), rem.return_info, 'return info');
    same(await agent.returnCode(b(sec.secret), ag.id, user.id), rem.return_code, 'return code');
    same(agent.formatCode(rem.return_code), rem.return_code_shown, 'return code shown');
    for (const item of rem.typed) same(agent.parseCode(item.text, item.length), item.code, `typed ${item.text}`);
    const own = data.own_account;
    same(agent.PROOF_METHODS, own.methods, 'proof methods');
    const acc = own.account;
    const secrets = await invite.inviteSecrets(b(acc.invite_code));
    same(secrets.inviteId, acc.invite_id, 'account invite_id');
    same(secrets.pkInv, acc.pk_inv, 'account pk_inv');
    same(acc.agent_pub, { kem: ag.kem, sig: ag.sig }, 'account agent keys');
    same(acc.pub, { kem: user.kem, sig: user.sig }, 'account user keys');
    const accountText = agent.accountText(accountFields(acc));
    same(accountText, acc.text, 'account text');
    const alice = await identity('alice');
    const accountSigners: [keys.KeyPair, string, string][] = [
      [secrets.signing, acc.inv_sig, 'inv_sig'],
      [alice.sig, acc.id_sig, 'id_sig'],
      [signer, acc.agent_sig, 'agent_sig'],
    ];
    for (const [pair, signature, what] of accountSigners) {
      await agent.verifyText(pair.publicKey, signature, accountText);
      same(await keys.ed25519Sign(pair.privateKey, accountText), signature, `account ${what}`);
    }
    const rec = own.recover;
    const recoverText = agent.recoverText(recoverFields(rec));
    same(recoverText, rec.text, 'recover text');
    const recoverSigners: [keys.KeyPair, string, string][] = [
      [alice.sig, rec.id_sig, 'id_sig'],
      [signer, rec.agent_sig, 'agent_sig'],
    ];
    for (const [pair, signature, what] of recoverSigners) {
      await agent.verifyText(pair.publicKey, signature, recoverText);
      same(await keys.ed25519Sign(pair.privateKey, recoverText), signature, `recover ${what}`);
    }
    // the agent's own identity (ADR-082): the delegation certificate and the user anchor sealed to the agent
    const cert = data.own_identity.cert;
    const certified = { agent: cert.agent_id, pub: cert.pub, user: cert.user_id, gen: cert.gen };
    same(certified, { agent: ag.id, pub: { kem: ag.kem, sig: ag.sig }, user: user.id, gen: cert.gen }, 'cert fields');
    same(agent.certText(certified), cert.text, 'cert text');
    same(await agent.signCert(alice.sig.privateKey, certified), cert.cert, 'cert');
    await agent.verifyCert(b(user.sig), cert.cert, certified);
    same(cert.v, agent.CERT_VERSION, 'cert version');
    same(await agent.certVersion(b(user.sig), cert.cert, certified), agent.CERT_VERSION, 'current form');
    // ADR-432: the form of ADR-082 is still verified
    const old = data.own_identity.cert_replacing;
    same(agent.certText(certified, old.v), old.text, 'replacing cert text');
    same(await agent.signCert(alice.sig.privateKey, certified, old.v), old.cert, 'replacing cert');
    same(await agent.certVersion(b(user.sig), old.cert, certified), agent.CERT_VERSION_REPLACING, 'replacing form');
    const anchorVector = data.own_identity.user_anchor;
    const anchor = { cert: cert.cert, kem: user.kem, sig: user.sig };
    same(agent.userInfo(ag.id, user.id), anchorVector.info, 'user info');
    same(fromUtf8(agent.userPlaintext(anchor)), anchorVector.plaintext, 'user plaintext');
    const anchorFixed = { nonce: b(anchorVector.nonce), ephemeral: b(anchorVector.ephemeral_sk) };
    const sealedUser = await agent.sealUser(b(ag.kem), b(sec.secret), ag.id, user.id, anchor, anchorFixed);
    same(sealedUser, anchorVector.sealed, 'sealed user anchor');
    same(await agent.openUser(agentKem, b(sec.secret), ag.id, user.id, anchorVector.sealed), anchor, 'opened anchor');
    const orchestrator = data.orchestrator;
    const orchKey = orchestrator.key;
    same(orchKey.fp, data.fingerprint, 'orchestrator fp');
    const keyText = agent.orchestratorKeyText(orchKey.fp, orchKey.pairing_id, orchestrator.session_id);
    same(keyText, orchKey.text, 'orchestrator key text');
    await agent.verifyText(b(orchestrator.device.sig), orchKey.signature, keyText);
    const orchHandover = orchestrator.handover;
    const handoverText = agent.orchestratorHandoverText(
      orchHandover.ct,
      orchHandover.pairing_id,
      orchestrator.session_id,
    );
    same(handoverText, orchHandover.text, 'orchestrator handover text');
    same(await agent.signText(alice.sig.privateKey, handoverText), orchHandover.signature, 'orchestrator handover sig');
    await agent.verifyText(b(user.sig), orchHandover.signature, handoverText);
  },
  encoding: async (data) => {
    for (const item of data.b64u) {
      same(b64uEncode(fromHex(item.hex)), item.b64u, 'b64u encode');
      same(toHex(b64uDecode(item.b64u)), item.hex, 'b64u decode');
    }
    for (const item of data.canonical) same(canonicalText(item.value), item.canonical, 'canonical');
    for (const item of data.body_json) {
      same(fromUtf8(bodyJson(item.value)), item.body_json, 'body JSON');
      same(parseJson(utf8(item.body_json)), item.value, 'body JSON parse');
    }
    for (const item of data.time) {
      same(formatTime(item.unix_ms), item.text, 'time format');
      same(parseTime(item.text), item.unix_ms, 'time parse');
    }
    for (const item of data.uuid7) same(uuid7(item.unix_ms, fromHex(item.random_hex)), item.uuid, 'uuid7');
  },
  kdf: async (data) => {
    same(PREFIX, data.prefix, 'prefix');
    same(await kdf.prfInput(), data.prf_input, 'prf input');
    const k = data.kek_from_prf;
    await sameAesKey(await kdf.kekFromPrf(Secret.of(b(k.prf_output)), b(k.credential_id)), k.kek, 'KEK_i');
    await sameAesKey(await kdf.kekFromRecoveryCode(b(data.recovery.code)), data.recovery.kek, 'KEK_rec');
    same(await recovery.recoveryId(b(data.recovery.code)), data.recovery.recovery_id, 'recovery_id');
    const inv = data.invite;
    const secrets = await invite.inviteSecrets(b(inv.code));
    same(secrets.inviteId, inv.invite_id, 'invite_id');
    same(secrets.pkInv, inv.pk_inv, 'pk_inv');
    await sameAesKey(secrets.packageKey, inv.package_key, 'package_key');
    same(
      (await kdf.inviteSignSeed(b(inv.code))).reveal((raw) => raw),
      inv.sk_inv_seed,
      'sk_inv seed',
    );
    const ev = data.event_key;
    await sameAesKey(await kdf.eventKey(Secret.of(b(ev.scope_key)), b(ev.salt)), ev.key, 'k_event');
    await sameHmacKey(await kdf.dedupeKey(Secret.of(b(data.dedupe_key.workgroup_key))), data.dedupe_key.key, 'dk');
    const ck = data.credential_key;
    await sameAesKey(await kdf.credentialKey(Secret.of(b(ck.credential_scope_key)), b(ck.salt)), ck.key, 'k_cred');
    const st = data.storage_key;
    await sameAesKey(await kdf.storageKey(Secret.of(b(st.device_sig_seed))), st.key, 'storage key');
  },
  keys: async (data) => {
    for (const [name, actor] of Object.entries<Any>(data.identities)) {
      same((await identity(name)).public(), { kem: actor.kem, sig: actor.sig }, `identity ${name}`);
    }
    const ed = data.ed25519;
    await keys.ed25519Verify(b(ed.public_key), b(ed.signature), b(ed.message));
    same(await (await identity('alice')).sign(b(ed.message)), ed.signature, 'Ed25519 signature');
    const p = data.p256;
    const session = await p256FromScalar(b(p.private_scalar));
    same(session.publicKey, p.public_key, 'P-256 public point');
    await keys.p256VerifyRaw(b(p.public_key), b(p.signature), b(p.message));
    await keys.p256VerifyRaw(session.publicKey, await keys.p256SignRaw(session.privateKey, b(p.message)), b(p.message));
  },
  bundle: async (data) => {
    const alice = await identity('alice');
    same(fromUtf8(bundle.bundlePlaintext(alice)), data.plaintext, 'bundle plaintext');
    const pk = data.passkey;
    same(bundle.passkeySlot(b(pk.credential_id)), pk.slot, 'slot');
    same(bundle.bundleAad(data.user_id, pk.slot), pk.aad, 'bundle AAD');
    const kek = await kdf.kekFromPrf(Secret.of(b(pk.prf_output)), b(pk.credential_id));
    same(await bundle.sealBundle(kek, data.user_id, pk.slot, alice, b(pk.nonce)), pk.sealed, 'passkey slot');
    same((await bundle.openBundle(kek, data.user_id, pk.slot, pk.sealed)).public(), alice.public(), 'open passkey');
    const rec = data.recovery;
    const kekRec = await kdf.kekFromRecoveryCode(b(rec.code));
    same(await bundle.sealBundle(kekRec, data.user_id, rec.slot, alice, b(rec.nonce)), rec.sealed, 'recovery slot');
    same(
      (await bundle.openBundle(kekRec, data.user_id, rec.slot, rec.sealed)).public(),
      alice.public(),
      'open recovery',
    );
  },
  wrap: async (data) => {
    const key = Secret.of(b(data.scope_key));
    const alice = await identity('alice');
    for (const w of data.wraps) {
      same(wrap.wrapInfo(target(w)), w.info, 'wrap info');
      same(await wrap.wrapKey(b(w.recipient_kem_pk), target(w), key, b(w.ephemeral_sk)), w.wrap, 'wrap');
      const setup = await hpke.setupValues(b(w.ephemeral_sk), b(w.recipient_kem_pk), b(w.info));
      same(
        [setup.shared_secret, setup.key, setup.base_nonce].map(b64uEncode),
        [w.shared_secret, w.key, w.base_nonce],
        'HPKE setup',
      );
      const opened = await wrap.unwrapKey(await kem(w.recipient_kem_sk), target(w), w.wrap);
      same(
        opened.reveal((raw) => raw),
        data.scope_key,
        'unwrap',
      );
      same(w.wrapper_sig_pk, alice.public().sig, 'wrapper');
      same(await wrap.signWrap(alice.sig.privateKey, target(w), w.wrap), w.sig, 'wrap signature');
      await wrap.verifyWrap(b(w.wrapper_sig_pk), target(w), w.wrap, w.sig);
    }
  },
  event: async (data) => {
    const alice = await identity('alice');
    for (const item of data.events) {
      const sealed = item.event;
      const key = Secret.of(b(item.scope_key));
      same(fromUtf8(canonical(sealed.header)), item.aad, 'event AAD');
      await sameAesKey(await kdf.eventKey(key, b(sealed.header.salt)), item.k_event, 'k_event');
      const { salt: _salt, nonce: _nonce, ...fields } = sealed.header;
      same(event.newHeader(fields), fields, 'event header fields');
      const mine = await event.sealEvent(
        key,
        fields,
        utf8(item.body_json),
        alice.sig.privateKey,
        saltNonce(sealed.header),
      );
      same(mine, sealed, 'sealed event');
      same(fromUtf8(await event.openEvent(key, sealed, b(item.author_sig_pk))), item.body_json, 'event body');
      same(await event.verifyEvent(sealed, b(item.author_sig_pk)), sealed.header, 'verified header');
    }
    // one limit for every kind (KONZEPT E-46: no terminal limit any more)
    same(data.limits, { ct_max: event.MAX_CT_BYTES }, 'E8');
  },
  credential: async (data) => {
    const alice = await identity('alice');
    const record = data.record;
    const key = Secret.of(b(data.cred_key));
    await sameAesKey(await kdf.credentialKey(key, b(record.header.salt)), data.k_cred, 'k_cred');
    const { salt: _salt, nonce: _nonce, ...fields } = record.header;
    same(credential.newHeader(fields), fields, 'credential header fields');
    const mine = await credential.sealCredential(
      key,
      fields,
      utf8(data.body_json),
      alice.sig.privateKey,
      saltNonce(record.header),
    );
    same(mine, record, 'sealed credential');
    same(
      fromUtf8(await credential.openCredential(key, record, b(data.author_sig_pk))),
      data.body_json,
      'credential body',
    );
  },
  request: async (data) => {
    const alice = await identity('alice');
    const device = await identity('device');
    same([alice.public().kem, alice.public().sig], [data.user.kem_pk, data.user.sig_pk], 'user keys');
    same([device.public().kem, device.public().sig], [data.device.kem_pk, data.device.sig_pk], 'device keys');
    for (const item of data.requests) {
      const env = item.envelope;
      const mine = await request.sealRequest(
        env.header,
        device.kemPublic(),
        utf8(item.body_json),
        alice.sig.privateKey,
        b(item.ephemeral_sk),
      );
      same(mine, env, 'request envelope');
      same(fromUtf8(await request.openRequest(device.kem, env, alice.sigPublic())), item.body_json, 'request body');
    }
    for (const item of data.responses) {
      const env = item.envelope;
      const mine = await request.sealResponse(
        env.header,
        alice.kemPublic(),
        utf8(item.body_json),
        device.sig.privateKey,
        b(item.ephemeral_sk),
      );
      same(mine, env, 'response envelope');
      same(fromUtf8(await request.openResponse(alice.kem, env, device.sigPublic())), item.body_json, 'response body');
    }
  },
  invite: async (data) => {
    const code = b(data.code);
    same(invite.formatCode(code), data.text, 'code text');
    for (const item of data.parse) same(invite.parseCode(item.text), item.code, `parse ${item.text}`);
    const secrets = await invite.inviteSecrets(code);
    same([secrets.inviteId, secrets.pkInv], [data.invite_id, data.pk_inv], 'invite secrets');
    await sameAesKey(secrets.packageKey, data.package_key, 'package key');
    same(fromUtf8(bodyJson(data.package)), data.package_body_json, 'package body JSON');
    same(invite.packageAad(secrets.inviteId), data.package_aad, 'package AAD');
    same(await invite.sealPackage(secrets, data.package, b(data.nonce)), data.sealed, 'sealed package');
    same(await invite.openPackage(secrets, data.sealed), data.package, 'opened package');
    const withMessage = data.with_message;
    same(await invite.sealPackage(secrets, withMessage.package, b(data.nonce)), withMessage.sealed, 'package+message');
    same(await invite.openPackage(secrets, withMessage.sealed), withMessage.package, 'opened package+message');
    const proof = data.register;
    same(invite.registerText(proof.user_id, b(proof.challenge)), proof.text, 'register text');
    same(await invite.signRegister(secrets, proof.user_id, b(proof.challenge)), proof.inv_sig, 'inv_sig');
    await invite.verifyRegister(b(proof.pk_inv), proof.user_id, b(proof.challenge), proof.inv_sig);
    const lookup = data.lookup;
    same(invite.lookupText(lookup.invite_id), lookup.text, 'lookup text');
    same(await invite.signLookup(secrets), lookup.lookup_sig, 'lookup_sig');
    await invite.verifyLookup(b(lookup.pk_inv), lookup.invite_id, lookup.lookup_sig);
  },
  identity: async (data) => {
    const secrets = await invite.inviteSecrets(b(data.invite.code));
    same([secrets.inviteId, secrets.pkInv], [data.invite.invite_id, data.invite.pk_inv], 'invite secrets');
    same(await identityProof.invitedUserId(secrets.inviteId, data.invite.ts), data.user_id, 'invited user ID');
    same(identityProof.identityText(data.user_id, data.pub), data.text, 'identity text');
    const idSig = await identityProof.signIdentity(secrets.signing.privateKey, data.user_id, data.pub);
    same(idSig, data.id_sig, 'id_sig');
    same(await identityProof.identityValid(secrets.pkInv, data.user_id, data.pub, idSig), true, 'id_sig valid');
    same(
      await identityProof.identityValid(secrets.pkInv, data.user_id, data.other_pub, idSig),
      data.id_sig_other_keys_valid,
      'id_sig under other keys',
    );
    same(await identityProof.accountCode(data.user_id, data.pub), data.account_code, 'account code');
    same(identityProof.formatAccountCode(data.account_code), data.account_code_text, 'account code text');
    same(await identityProof.accountCode(data.user_id, data.other_pub), data.account_code_other_keys, 'other keys');
    for (const item of data.parse) {
      let outcome: Any;
      try {
        outcome = { code: identityProof.parseAccountCode(item.text) };
      } catch (error) {
        if (!(error instanceof CryptoError)) throw error;
        outcome = { error: error.code };
      }
      same({ text: item.text, ...outcome }, item, `parse ${item.text}`);
    }
  },
  recovery: async (data) => {
    const code = b(data.code);
    same(recovery.formatRecoveryCode(code), data.text, 'recovery text');
    same(recovery.parseRecoveryCode(data.text), data.code, 'recovery parse');
    same(await recovery.recoveryId(code), data.recovery_id, 'recovery_id');
    await sameAesKey(await kdf.kekFromRecoveryCode(code), data.kek, 'KEK_rec');
    const proof = data.proof;
    same(recovery.proofText(proof.user_id, b(proof.challenge)), proof.text, 'proof text');
    const alice = await identity('alice');
    same(await recovery.signProof(alice.sig.privateKey, proof.user_id, b(proof.challenge)), proof.proof, 'proof');
    await recovery.verifyProof(b(proof.identity_sig_pk), proof.user_id, b(proof.challenge), proof.proof);
  },
  enroll: async (data) => {
    same(fromUtf8(enroll.enrollmentText(data.body)), data.text, 'enrollment text');
    const secrets = await invite.inviteSecrets(b(data.invite_code));
    same(secrets.pkInv, data.pk_inv, 'pk_inv');
    const device = await identity('device');
    same(await enroll.signEnrollment(data.body, device.sig, secrets.signing), data.body, 'signed enrollment');
    await enroll.verifyEnrollment(data.body, b(data.pk_inv));
  },
  dedupe: async (data) => {
    const dk = await kdf.dedupeKey(Secret.of(b(data.workgroup_key)));
    await sameHmacKey(dk, data.dedupe_key, 'dedupe key');
    same(
      dedupe.DEDUPE_TYPES,
      [...new Set(data.tags.filter((t: Any) => t.params).map((t: Any) => t.type))].sort(),
      'types',
    );
    for (const tag of data.tags) {
      const fields = tag.params
        ? await dedupe.dedupeFields(tag.type, tag.params)
        : await dedupe.idempotencyFields(tag.idempotency_key, tag.task);
      same(fields, tag.fields, `fields ${tag.type}`);
      same(await dedupe.dedupeTag(dk, tag.type, fields), tag.tag, `tag ${tag.type}`);
    }
  },
  context: async (data) => {
    const wk = Secret.of(b(data.workgroup_key));
    const manifest = data.manifest;
    const key = await context.contextKey(wk, b(data.salt), manifest.object);
    await sameAesKey(key, data.k_ctx, 'k_ctx');
    same(
      [data.limits.chunk_bytes, data.limits.chunk_ct_bytes],
      [context.CHUNK_BYTES, context.CHUNK_CT_BYTES],
      'chunk limits',
    );
    same(
      await context.sealChunk(key, manifest.object, 0, b(data.compressed), b(data.nonces[0])),
      data.chunks[0],
      'chunk',
    );
    same(fromUtf8(context.manifestText(context.checkManifest(manifest))), data.manifest_text, 'manifest text');
    same(await context.digest(data.chunks.map(b)), manifest.digest, 'digest');
    same(await context.verifyManifest(manifest, data.sig, b(data.author_sig_pk)), manifest, 'verified manifest');
    same(
      await context.openContext(wk, manifest, data.sig, b(data.author_sig_pk), data.chunks.map(b)),
      data.compressed,
      'opened context',
    );
    for (const part of data.parts.chunks) {
      same(fromUtf8(context.chunkAad(manifest.object, part.index)), part.aad, `chunk AAD ${part.index}`);
      const sealed = await context.sealChunk(key, manifest.object, part.index, b(part.plaintext), b(part.nonce));
      same(sealed, part.sealed, `sealed chunk ${part.index}`);
      same(await context.openChunk(key, manifest.object, part.index, sealed), part.plaintext, `chunk ${part.index}`);
    }
    same(await context.digest(data.parts.chunks.map((part: Any) => b(part.sealed))), data.parts.digest, 'parts digest');
    const links = data.pr_links;
    const linkKey = await context.prLinkKey(wk);
    await sameHmacKey(linkKey, links.link_key, 'pr-link key');
    for (const link of links.links) {
      same(fromUtf8(context.prLinkText(link.repo, link.number)), link.text, `pr-link text ${link.repo}`);
      same(await context.prLinkTag(linkKey, link.repo, link.number), link.tag, `pr-link tag ${link.repo}`);
    }
    const bodies = data.pr_link_bodies;
    const bodyKey = await context.prLinkBodyKey(wk);
    await sameAesKey(bodyKey, bodies.body_key, 'pr-link body key');
    same(bodies.body_bytes, context.PR_LINK_BODY_BYTES, 'pr-link body bytes');
    for (const body of bodies.bodies) {
      const binding = prLinkBinding(body);
      same(fromUtf8(context.prLinkBodyAad(binding)), body.aad, `pr-link body AAD ${body.repo}`);
      const adopted = body.adopted === true;
      same(
        fromUtf8(context.prLinkBodyText(body.repo, body.number, adopted)),
        body.plaintext,
        `pr-link body ${body.repo}`,
      );
      const link = { ...binding, repo: body.repo, number: body.number, adopted };
      same(await context.sealPrLink(bodyKey, link, b(body.nonce)), body.sealed, `sealed pr-link ${body.repo}`);
      same(
        await context.openPrLink(bodyKey, linkKey, binding, body.sealed),
        { repo: body.repo, number: body.number },
        `opened pr-link ${body.repo}`,
      );
    }
  },
  runlog: async (data) => {
    const wk = Secret.of(b(data.workgroup_key));
    const manifest = data.manifest;
    const key = await runlog.logKey(wk, b(data.salt), manifest.object);
    await sameAesKey(key, data.k_log, 'k_log');
    same([data.limits.chunk_bytes, data.limits.chunk_ct_bytes], [runlog.CHUNK_BYTES, runlog.CHUNK_CT_BYTES], 'limits');
    const output = b(data.output);
    const pieces = [output.subarray(0, runlog.CHUNK_BYTES), output.subarray(runlog.CHUNK_BYTES)];
    for (const [index, piece] of pieces.entries()) {
      same(
        await runlog.sealChunk(key, manifest.object, index, piece, b(data.nonces[index])),
        data.chunks[index],
        `chunk ${index}`,
      );
    }
    same(fromUtf8(runlog.manifestText(runlog.checkManifest(manifest))), data.manifest_text, 'manifest text');
    same(await runlog.digest(data.chunks.map(b)), manifest.digest, 'digest');
    same(await runlog.verifyManifest(manifest, data.sig, b(data.author_sig_pk)), manifest, 'verified manifest');
    same(await runlog.openLog(wk, manifest, data.sig, b(data.author_sig_pk), data.chunks.map(b)), output, 'opened log');
    const part = data.part;
    same(fromUtf8(runlog.chunkAad(manifest.object, part.index)), part.aad, 'chunk AAD');
    const sealed = await runlog.sealChunk(key, manifest.object, part.index, b(part.plaintext), b(part.nonce));
    same(sealed, part.sealed, 'sealed part');
    same(await runlog.openChunk(key, manifest.object, part.index, sealed), part.plaintext, 'opened part');
  },
  attachment: async (data) => {
    const wk = Secret.of(b(data.workgroup_key));
    const ref = data.ref;
    const key = await attachment.attachmentKey(wk, b(data.salt), ref.object);
    await sameAesKey(key, data.k_att, 'k_att');
    same(
      [data.limits.chunk_bytes, data.limits.chunk_ct_bytes, data.limits.max_bytes, data.limits.max_attachments],
      [attachment.CHUNK_BYTES, attachment.CHUNK_CT_BYTES, attachment.MAX_BYTES, attachment.MAX_ATTACHMENTS],
      'limits',
    );
    const sealed = await attachment.sealAttachment(wk, {
      objectId: ref.object,
      name: ref.name,
      type: ref.type,
      epoch: ref.epoch,
      data: b(data.file),
      salt: b(data.salt),
      nonces: data.nonces.map(b),
    });
    same(sealed.ref, ref, 'reference');
    same(sealed.chunks, data.chunks.map(b), 'chunks');
    same(await attachment.openAttachment(wk, ref, data.chunks.map(b)), data.file, 'opened file');
    const part = data.part;
    same(fromUtf8(attachment.chunkAad(ref.object, part.index)), part.aad, 'chunk AAD');
    const one = await attachment.sealChunk(key, ref.object, part.index, b(part.plaintext), b(part.nonce));
    same(one, part.sealed, 'sealed part');
    same(await attachment.openChunk(key, ref.object, part.index, one), part.plaintext, 'opened part');
  },
  browserframe: async (data) => {
    const wk = Secret.of(b(data.workgroup_key));
    const header = {
      browser: data.browser,
      session: data.session,
      wg: data.wg,
      epoch: data.epoch,
      seq: data.seq,
      ts: data.ts,
    };
    same(
      [data.limits.frame_bytes, data.limits.frame_ct_min, data.limits.frame_ct_max],
      [browserframe.FRAME_BYTES, browserframe.FRAME_CT_MIN, browserframe.FRAME_CT_MAX],
      'limits',
    );
    await sameAesKey(await browserframe.frameKey(wk, b(data.salt), data.browser), data.k_frame, 'k_frame');
    same(fromUtf8(browserframe.frameAad(header)), data.aad, 'frame AAD');
    const jpeg = b(data.jpeg);
    same(await browserframe.sealFrame(wk, header, jpeg, b(data.salt), b(data.nonce)), data.frame, 'sealed frame');
    same(browserframe.checkFrame(data.frame), data.frame, 'checked frame');
    same(await browserframe.openFrame(wk, data.frame, { session: data.session, wg: data.wg }), jpeg, 'opened frame');
  },
  title: async (data) => {
    for (const item of data.cases) same(deriveTitle(item.prompt), item.title, `title ${item.name}`);
  },
};

/** One check per consumed file (all positive vectors of that file). */
export function positiveChecks(): Check[] {
  return [...CONSUMED, 'title'].map((name) => ({
    name: `${name}: positive vectors`,
    run: () => POSITIVE[name]!(file(name)),
  }));
}

export interface Outcome {
  readonly name: string;
  readonly error: string | null;
}

/** Runs the checks one after the other and reports each outcome. */
export async function runChecks(checks: readonly Check[]): Promise<Outcome[]> {
  const outcomes: Outcome[] = [];
  for (const check of checks) {
    try {
      await check.run();
      outcomes.push({ name: check.name, error: null });
    } catch (error) {
      outcomes.push({ name: check.name, error: String(error) });
    }
  }
  return outcomes;
}

/** Runs every check and reports each outcome (the browser entry point of e2e/core-interop.spec.ts). */
export async function runAll(): Promise<Outcome[]> {
  return runChecks([...positiveChecks(), ...negativeChecks()]);
}
