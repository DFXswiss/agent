// The AAGUID of a new credential (06-web.md section 3.3): authenticator data bytes 37-53, present when flag AT is set;
// it names the model of the credential manager. WebAuthn Level 3 no longer zeroes it for `attestation: 'none'`, but
// some browsers and managers still send zeros. It is the manager's own claim, unverified: it only selects a text
// (`passkey/place.ts`, kept apart so that its table loads with the screens that show the message, not with the first
// load). A browser without `getAuthenticatorData()`, malformed data or zeros give null.
import { bytesOf, toHex } from '../encoding/bytes';

/** Authenticator data: rpIdHash (32), flags (1), signCount (4), then the AAGUID (16) when flag AT is set. */
const AAGUID_START = 37;
const AAGUID_END = 53;
const FLAG_AT = 0x40;

/** The attestation response as far as this module reads it (structural, so test doubles fit). */
export interface AttestationData {
  readonly response: { getAuthenticatorData?(): ArrayBuffer | ArrayBufferView };
}

/** The AAGUID of a new credential as lower-case UUID text, or null (no method, no AT flag, too short, zeros). */
export function attestedAaguid(attestation: AttestationData): string | null {
  let data: Uint8Array;
  try {
    const raw = attestation.response.getAuthenticatorData?.();
    if (raw === undefined) return null;
    data = bytesOf(raw);
  } catch {
    return null;
  }
  if (data.length < AAGUID_END || (data[32]! & FLAG_AT) === 0) return null;
  const hex = toHex(data.subarray(AAGUID_START, AAGUID_END));
  if (/^0+$/.test(hex)) return null;
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
