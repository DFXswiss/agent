// Registration through an invitation (04-crypto.md section 5.1 steps 1, 3 and 4; 03-api.md section 4.1): the lookup
// of the code's `invite_id` with the proof `lookup_sig`, then `register/begin` (ES256 only, checked by `creationOptions`), gesture 1
// (`create()` with PRF) and `register/finish` with the identity created in this browser, the (unset) recovery slot,
// the self-wrap of the user's credential key `CK_1`, signed by the new identity, and the invitation
// proof `inv_sig` (ADR-043: `sk_inv` of the code signs the ceremony challenge, so that only the code's holder can
// register through an invitation whose `invite_id` others can read). The code, the recovery code, PRF outputs and
// private keys never leave the browser: the hub receives only `invite_id`, `recovery_id`, public keys, signatures and
// ciphertext.
//
// PRF is required (KOR-22, ADR-055): the recovery slot of a new user is always the **unset** one (no code exists; the
// user may create one in the settings). Whether the new passkey delivers PRF is known for sure only at gesture 2; if it
// does not, the browser withdraws the registration (`abandonRegistration`, `DELETE /v1/me/registration`), so neither
// an account nor a bound invitation remains.
import { isUuid7 } from '../encoding/ids';
import { fail } from '../crypto/errors';
import { type InviteSecrets, inviteSecrets, parseCode, signLookup, signRegister } from '../crypto/invite';
import { Identity } from '../crypto/keys';
import { unsetRecoverySlot } from '../crypto/recovery';
import { Secret } from '../crypto/secret';
import { signWrap, wrapKey } from '../crypto/wrap';
import { creationOptions } from '../passkey/options';
import { prfEnabled } from '../passkey/prf';
import { attestationJson } from '../passkey/response';
import { isRecord } from '../registry';
import type { AnonRequest } from './anon';
import { createCredential, type Credentials } from './ceremony';
import type { SignedRequest } from './recover';

/** The answer of `POST /v1/invites/lookup` (fields the flows read). */
export interface Lookup {
  readonly inviteId: string;
  readonly kind: string;
  readonly scope: 'platform' | 'org';
  readonly expiresAt: string;
  readonly registered: boolean;
  /** The whole answer, for the org path (package, log). */
  readonly raw: Readonly<Record<string, unknown>>;
}

/**
 * Parses the code text of the fragment (`invite_code_length`, `invite_code_invalid`) and derives its secrets
 * (`invite_id`, `sk_inv`).
 */
export async function codeToSecrets(text: string): Promise<InviteSecrets> {
  return inviteSecrets(parseCode(text));
}

/**
 * `POST /v1/invites/lookup` with the proof of the code (`lookup_sig`, which an org invitation requires); unknown, used,
 * revoked and expired invitations and a refused proof are `invite_unknown` (HubError).
 */
export async function lookupInvite(anon: AnonRequest, secrets: InviteSecrets): Promise<Lookup> {
  const body = await anon('POST', '/v1/invites/lookup', {
    invite_id: secrets.inviteId,
    lookup_sig: await signLookup(secrets),
  });
  if (!isRecord(body) || (body.scope !== 'platform' && body.scope !== 'org')) fail('header_invalid');
  return {
    inviteId: secrets.inviteId,
    kind: String(body.kind),
    scope: body.scope,
    expiresAt: String(body.expires_at),
    registered: body.registered === true,
    raw: body,
  };
}

/** A user registered by this browser: the identity exists only here, in memory. */
export interface Registration {
  readonly userId: string;
  /** b64u credential ID of the new passkey. */
  readonly credentialId: string;
  readonly identity: Identity;
  /** Whether the authenticator reported PRF support at `create()` (informational; gesture 2 decides). */
  readonly prfAtCreate: boolean;
}

/**
 * Withdraws the signed-in user's unfinished registration (`DELETE /v1/me/registration`): the new passkey gave no PRF
 * output, so the account could never unlock. True if the hub deleted it and freed the invitation now; false if it
 * could not (an older hub without the endpoint, or a failure) – its job frees the invitation after 24 h.
 */
export async function abandonRegistration(request: SignedRequest): Promise<boolean> {
  try {
    await request('DELETE', '/v1/me/registration');
    return true;
  } catch {
    return false;
  }
}

function text(value: unknown): string {
  if (typeof value !== 'string' || value === '') fail('header_invalid');
  return value;
}

/**
 * Registers a new user through the invitation of the code text `inviteCode`: begin, gesture 1, keys, finish. A cancelled
 * gesture rejects with `CeremonyCancelled` (the hub forgets the abandoned ceremony; the next attempt starts with a new
 * begin).
 */
export async function register(anon: AnonRequest, credentials: Credentials, inviteCode: string): Promise<Registration> {
  const secrets = await inviteSecrets(parseCode(inviteCode));
  const begun = await anon('POST', '/v1/passkeys/register/begin', { invite_id: secrets.inviteId });
  if (!isRecord(begun)) fail('header_invalid');
  const userId = text(begun.user_id);
  if (!isUuid7(userId)) fail('header_invalid');
  const ceremonyId = text(begun.ceremony_id);
  const options = await creationOptions(begun.options);
  if (options.user.name !== userId) fail('header_invalid');
  const attestation = await createCredential(credentials, options);
  const credential = attestationJson(attestation);
  // the identity, the (unset) recovery slot and CK_1 (04-crypto.md section 5.1 step 4)
  const identity = await Identity.generate();
  const recovery = await unsetRecoverySlot(userId, identity);
  const credentialKey = Secret.random(32);
  const target = { scope: 'cred', scope_id: userId, epoch: 1, recipient: userId };
  const wrap = await wrapKey(identity.kemPublic(), target, credentialKey);
  const sig = await signWrap(identity.sig.privateKey, target, wrap);
  const identityPub = identity.public();
  const invSig = await signRegister(secrets, userId, options.challenge as Uint8Array);
  const finished = await anon('POST', '/v1/passkeys/register/finish', {
    ceremony_id: ceremonyId,
    credential,
    identity: { kem_pub: identityPub.kem, sig_pub: identityPub.sig },
    recovery,
    cred_wrap: { epoch: 1, wrap, sig },
    inv_sig: invSig,
  });
  if (!isRecord(finished) || finished.user_id !== userId || finished.credential_id !== credential.id) {
    fail('header_invalid');
  }
  return {
    userId,
    credentialId: credential.id,
    identity,
    prfAtCreate: prfEnabled(attestation.getClientExtensionResults()),
  };
}
