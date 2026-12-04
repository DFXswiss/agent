// A fresh passkey assertion of the signed-in user (03-api.md section 4.1, KOR-01): the proof that a replacement of the
// recovery code (`rotateRecoveryCode`, `recover.ts`) and a further passkey (`registerPasskey`, `passkeys.ts`) need, so a
// session alone can do neither. Its own module, so that the passkey settings do not load the recovery flow.
import { b64uDecode } from '../encoding/b64u';
import { fail } from '../crypto/errors';
import { CHALLENGE_BYTES } from '../crypto/recovery';
import { requestOptions } from '../passkey/options';
import { certificateJson } from '../passkey/response';
import { isRecord } from '../registry';
import { type Credentials, getAssertion } from './ceremony';
import type { SignedRequest } from './recover';

/** The field `assertion` of the request the proof authorises. */
export interface FreshAssertion {
  readonly ceremony_id: string;
  readonly credential_id: string;
  readonly authenticator_data: string;
  readonly client_data_json: string;
  readonly signature: string;
}

/**
 * `POST /v1/me/recovery/begin` (a ceremony of this user) and one `get()` over its challenge (any passkey of the user,
 * or one of `allow`, the b64u IDs of the account's passkeys; a cancelled gesture rejects with `CeremonyCancelled`).
 */
export async function freshAssertion(
  request: SignedRequest,
  credentials: Credentials,
  allow: readonly string[] = [],
): Promise<FreshAssertion> {
  const begun = await request('POST', '/v1/me/recovery/begin', { body: {} });
  if (!isRecord(begun) || typeof begun.ceremony_id !== 'string') fail('header_invalid');
  const options = await requestOptions(begun.options, b64uDecode(begun.challenge, CHALLENGE_BYTES));
  if (allow.length > 0) options.allowCredentials = allow.map((id) => ({ type: 'public-key', id: b64uDecode(id) }));
  const signed = certificateJson(new Uint8Array(0), await getAssertion(credentials, options));
  return {
    ceremony_id: begun.ceremony_id,
    credential_id: signed.credential_id,
    authenticator_data: signed.authenticator_data,
    client_data_json: signed.client_data_json,
    signature: signed.signature,
  };
}
