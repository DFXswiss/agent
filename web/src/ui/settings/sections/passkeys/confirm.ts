// The confirmation of an added passkey (04-crypto.md section 5.6, 06-web.md section 3.6): one sign-in restricted to
// it (`get()` with PRF); with PRF output this browser continues with the session of that passkey (the previous one
// ends) and uploads its slot, so the passkey opens the keys on its own. Used right after "Add passkey" and from the
// list for an added passkey whose confirmation was skipped (it has no slot yet: `prf_seen` false).
import type { Credentials } from '../../../../core/account/ceremony';
import { signIn } from '../../../../core/account/login';
import { credentialBytes } from '../../../../core/account/passkeys';
import type { AppSession } from '../../../../core/account/session';
import type { Identity } from '../../../../core/crypto/keys';

/** What the confirmation found: another passkey answered, the passkey gave no PRF output, or its slot is uploaded. */
export type ConfirmOutcome = 'other' | 'no_prf' | 'done';

/** Confirms `credentialId` of the signed-in user; a cancelled gesture rejects with `CeremonyCancelled`. */
export async function confirmPasskey(
  app: AppSession,
  credentials: Credentials,
  origin: string,
  credentialId: string,
  identity: Identity,
): Promise<ConfirmOutcome> {
  const result = await signIn({ anon: app.anon, credentials, origin, allowCredential: credentialBytes(credentialId) });
  if (result.userId !== app.userId || result.credentialId !== credentialId) return 'other';
  if (result.prf === null) return 'no_prf';
  // this browser continues with the session of the confirmed passkey; the previous one ends
  await app.client.request('POST', '/v1/session/end', { body: {} }).catch(() => null);
  await app.begin(result);
  await app.uploadPasskeySlot(result, identity);
  await app.loadMe();
  return 'done';
}
