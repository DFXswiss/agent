// A browser signed in with a passkey, as the renewal of an agent's full access needs one (ADR-4880): its session key with
// the certificate a real authenticator would make for it, and the passkey as a verifier pins it.
import { copy, concat, utf8 } from '../../src/core/encoding/bytes';
import { b64uEncode } from '../../src/core/encoding/b64u';
import { generateSessionKey, p256SignRaw } from '../../src/core/crypto/keys';
import type { Passkeys, SessionSigner } from '../../src/core/crypto/session-proof';
import { random, sha256 } from '../../src/core/crypto/subtle';
import { certificateJson } from '../../src/core/passkey/response';
import { buildStatement, statementChallenge } from '../../src/core/passkey/statement';

const ORIGIN = 'https://agent.example';
const RP_ID = 'agent.example';

/** One INTEGER of a DER signature. */
function integer(raw: Uint8Array): Uint8Array {
  let at = 0;
  while (at < raw.length - 1 && raw[at] === 0) at += 1;
  const value = raw.subarray(at);
  const padded = value[0]! & 0x80 ? concat(new Uint8Array(1), value) : value;
  return concat(new Uint8Array([0x02, padded.length]), padded);
}

/** The DER form of a raw `r || s` signature, as an authenticator returns it. */
export function derOf(raw: Uint8Array): Uint8Array<ArrayBuffer> {
  const body = concat(integer(raw.subarray(0, 32)), integer(raw.subarray(32)));
  return concat(new Uint8Array([0x30, body.length]), body);
}

/** A signed-in browser whose session ends at `end` (Unix ms), and its passkey in a verifier's own list. */
export async function signedInBrowser(end: number): Promise<{ signer: SessionSigner; passkeys: Passkeys }> {
  const [passkey, session, rawId] = [await generateSessionKey(), await generateSessionKey(), random(16)];
  const statement = await buildStatement({
    origin: ORIGIN,
    sessionPublicKey: session.publicKey,
    hubValue: random(32),
    expires: Math.floor(end / 1000),
  });
  const challenge = b64uEncode(await statementChallenge(statement));
  const clientDataJSON = utf8(JSON.stringify({ type: 'webauthn.get', challenge, origin: ORIGIN, crossOrigin: false }));
  const authenticatorData = concat(await sha256(utf8(RP_ID)), new Uint8Array([0x05, 0, 0, 0, 1]));
  const signed = concat(authenticatorData, await sha256(clientDataJSON));
  const signature = derOf(await p256SignRaw(passkey.privateKey, signed));
  const certificate = certificateJson(statement, {
    rawId,
    response: { clientDataJSON, authenticatorData, signature },
  });
  return {
    signer: { privateKey: session.privateKey, certificate },
    passkeys: { points: new Map([[b64uEncode(rawId), copy(passkey.publicKey)]]), origin: ORIGIN, rpId: RP_ID },
  };
}
