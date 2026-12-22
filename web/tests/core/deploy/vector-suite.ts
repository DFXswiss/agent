// CON-02 for the deploy mailbox of ADR-849 section 3 (`contracts/vectors/deploy-mailbox.json`, written by
// `agent_hub.deploy.vectors`): what the web client of a deploy target takes part in, reproduced by `src/core/deploy`.
// The browser seals a person's signature entry, opens the proposals and statuses of the device as the target's reader
// and verifies the device's signatures over their texts; the device's signed requests to the hub (section 3.6) and the
// hub's admission window of a proposal are no browser's (`HUB_ONLY_OPS`, `HUB_ONLY_CASES`, each with its reason).
//
// Positive vectors are reproduced, not only opened: every box is sealed again with the vector's ephemeral key and must
// give the identical bytes. Negative vectors are replayed through `DEPLOY_OPS` - the TypeScript twin of
// `agent_hub.deploy.vectors.OPS` for the browser's part - and must fail with exactly the stated code.
import { x25519KeyPair } from '../../../src/core/crypto/keys';
import * as hpke from '../../../src/core/crypto/hpke';
import { fail } from '../../../src/core/crypto/errors';
import { sha256 } from '../../../src/core/crypto/subtle';
import * as mailbox from '../../../src/core/deploy/mailbox';
import {
  ed25519KeyBlob,
  fingerprint,
  NS_PRD,
  NS_PROPOSAL,
  NS_STATUS,
  parseEd25519Line,
  parseSshsig,
  verifyDeviceSignature,
  x25519Fingerprint,
} from '../../../src/core/deploy/sshsig';
import { b64uDecode, b64uEncode } from '../../../src/core/encoding/b64u';
import { fromUtf8, toHex, utf8 } from '../../../src/core/encoding/bytes';
import { bodyJson, canonicalText, parseJson } from '../../../src/core/encoding/json';
import { Mismatch, same, VECTOR_FILES } from '../crypto/vector-suite';

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- vector files are untyped JSON
type Any = any;

/** The vector files of the deploy mailbox this suite consumes. */
export const DEPLOY_CONSUMED = ['deploy-mailbox'];

/** The operations of the vector file no browser performs, each with who does. */
export const HUB_ONLY_OPS: Readonly<Record<string, string>> = {
  deploy_verify_device_request:
    "signed by the device's hub client in the namespace dfx-deploy-hub and verified by the hub (ADR-849 section 3.6); " +
    'no browser signs or verifies a request of a device',
};

/** The negative cases of a browser operation that only the hub refuses, each with why the browser does not. */
export const HUB_ONLY_CASES: Readonly<Record<string, string>> = {
  proposal_expired:
    "the hub's admission window of a new proposal (its `now`); the browser shows an expired proposal as invalid from " +
    'the not-after line of its text (ADR-1821 section 6), never refused at reading',
  proposal_valid_too_long:
    "the hub's admission window of a new proposal (its `now`); the browser reads a proposal the hub already admitted",
};

const b = (value: string): Uint8Array => b64uDecode(value);
const NAMESPACE: Readonly<Record<string, string>> = { proposal: NS_PROPOSAL, status: NS_STATUS };

/** The request ID of a gate text: the lower-case hex SHA-256 of its bytes. */
const requestId = async (text: string): Promise<string> => toHex(await sha256(utf8(text)));

/** A device's proposal or status opened as the reader and its signature checked, as the release card does. */
async function deviceBody(args: Any): Promise<string> {
  const header = args.entry.header;
  const reader = await x25519KeyPair(b(args.reader_kem_sk));
  const { body } = await mailbox.openEntry(args.entry, header.kind, header.target, 'reader', reader);
  if (header.kind !== 'proposal' && header.kind !== 'status') fail('header_invalid');
  await verifyDeviceSignature(body.sig, utf8(body.text!), NAMESPACE[header.kind]!, b(args.device_sig_pk));
  if (header.kind === 'proposal' && header.meta.request !== (await requestId(body.text!))) fail('signature_invalid');
  return body.text!;
}

/** The browser's operations of the vector file, by the name `agent_hub.deploy.vectors.OPS` gives them. */
export const DEPLOY_OPS: Readonly<Record<string, (args: Any) => unknown>> = {
  deploy_check_entry: (args) => mailbox.checkEntry(args.entry, args.kind, args.target),
  deploy_open_entry: async (args) =>
    mailbox.openEntry(
      args.entry,
      args.entry.header.kind,
      args.entry.header.target,
      args.recipient,
      await x25519KeyPair(b(args.kem_sk)),
    ),
  deploy_verify_device_body: deviceBody,
};

/** The keys of the vector file by recipient: the X25519 key pair of the reader and of the device. */
function recipientKeys(keys: Any, name: string): { sk: string; pk: string } {
  return name === 'reader'
    ? { sk: keys.reader_kem_sk, pk: keys.reader_kem_pk }
    : { sk: keys.device_kem_sk, pk: keys.device_kem_pk };
}

/** Every positive vector of one file reproduced byte for byte; throws `Mismatch` at the first difference. */
export async function deployPositive(v: Any): Promise<void> {
  const { keys, signed } = v;
  // the keys and their fingerprints as the hub and the device write them
  same(b64uEncode(parseEd25519Line(keys.device_key_line)), keys.device_sig_pk, 'device_key_line');
  same(await fingerprint(ed25519KeyBlob(b(keys.device_sig_pk))), keys.device_sig_fingerprint, 'device_sig_fingerprint');
  same(await x25519Fingerprint(b(keys.device_kem_pk)), keys.device_kem_fingerprint, 'device_kem_fingerprint');
  same(await x25519Fingerprint(b(keys.reader_kem_pk)), keys.reader_kem_fingerprint, 'reader_kem_fingerprint');
  for (const name of ['reader', 'device']) {
    const { sk, pk } = recipientKeys(keys, name);
    same(b64uEncode((await x25519KeyPair(b(sk))).publicKey), pk, `${name}_kem_pk`);
  }
  // the device's signatures over the request and the status, the request ID and the approver's key in the approval
  same(await requestId(v.request_text), v.request_id, 'request_id');
  await verifyDeviceSignature(signed.proposal, utf8(v.request_text), NS_PROPOSAL, b(keys.device_sig_pk));
  await verifyDeviceSignature(signed.status, utf8(v.status_text), NS_STATUS, b(keys.device_sig_pk));
  const approval = parseSshsig(signed.approval);
  same(approval.namespace, NS_PRD, 'approval namespace');
  same(
    await fingerprint(approval.keyBlob),
    await fingerprint(ed25519KeyBlob(parseEd25519Line(keys.approver_key_line))),
    'approver',
  );
  // one entry of each kind: its header, every box sealed again and opened, its body
  for (const kind of mailbox.KINDS) {
    const vector = v.entries[kind];
    const { header } = mailbox.checkEntry(vector.entry, kind, v.target);
    same(canonicalText(header), vector.header_canonical, `${kind} header`);
    const parsed = parseJson(utf8(vector.body_json)) as Any;
    same(fromUtf8(bodyJson(parsed)), vector.body_json, `${kind} body`);
    const names = Object.keys(vector.boxes).sort();
    same(names.join(), Object.keys(vector.entry.boxes).sort().join(), `${kind} boxes`);
    for (const name of names as mailbox.Recipient[]) {
      const box = vector.boxes[name];
      const { sk, pk } = recipientKeys(keys, name);
      const info = mailbox.boxInfo(name, header);
      same(b64uEncode(info), box.info, `${kind} ${name} info`);
      const setup = await hpke.setupValues(b(box.ephemeral_sk), b(pk), info);
      same(b64uEncode(setup.shared_secret), box.shared_secret, `${kind} ${name} shared_secret`);
      same(b64uEncode(setup.key), box.key, `${kind} ${name} key`);
      same(b64uEncode(setup.base_nonce), box.base_nonce, `${kind} ${name} base_nonce`);
      const sealed = await hpke.seal(b(pk), info, utf8(vector.body_json), b(box.ephemeral_sk));
      same(b64uEncode(sealed), vector.entry.boxes[name], `${kind} ${name} box`);
      const opened = await mailbox.openEntry(vector.entry, kind, v.target, name, await x25519KeyPair(b(sk)));
      same(opened.body.sig, parsed.sig, `${kind} ${name} sig`);
      same(opened.body.text, parsed.text ?? null, `${kind} ${name} text`);
    }
    if (kind !== 'signature') {
      same(
        await deviceBody({ entry: vector.entry, reader_kem_sk: keys.reader_kem_sk, device_sig_pk: keys.device_sig_pk }),
        parsed.text,
        `${kind} device body`,
      );
    }
  }
  const proposal = v.entries.proposal.entry.header;
  same(proposal.meta.request, v.request_id, 'proposal request');
  const signature = v.entries.signature.entry.header;
  same(signature.meta.fingerprint, await fingerprint(approval.keyBlob), 'signature fingerprint');
  if (signature.meta.request !== v.request_id) throw new Mismatch('signature request');
}

/** The negative cases the browser replays: every case of a browser operation except `HUB_ONLY_CASES`. */
export function deployNegative(v: Any): { name: string; op: string; args: Any; error: string }[] {
  return v.invalid.filter(
    (item: Any) => !Object.hasOwn(HUB_ONLY_OPS, item.op) && !Object.hasOwn(HUB_ONLY_CASES, item.name),
  );
}

export const deployFile = (name: string): Any => VECTOR_FILES[name];
