// The confirmation of an added passkey (04-crypto.md section 5.6, 06-web.md section 3.6): one sign-in restricted to
// it (`get()` with PRF); with PRF output this browser continues with the session of that passkey (the previous one
// ends) and uploads its slot, so the passkey opens the keys on its own. Without PRF output, right after "Add passkey"
// (`remove`) the new passkey is not accepted (KOR-22): the previous session removes it, which also ends its new session.
// From the list (`keep`: a passkey without slot, which may also be an older one that gives PRF in another browser) it
// stays. A sign-in this browser does not continue with (another passkey answered, no PRF output kept, or the removal
// was refused) is ended at the hub.
import type { Credentials } from '../../../../core/account/ceremony';
import { signIn } from '../../../../core/account/login';
import { credentialBytes } from '../../../../core/account/passkeys';
import type { AppSession } from '../../../../core/account/session';
import type { Identity } from '../../../../core/crypto/keys';
import { rejectPasskey } from '../../../prf-missing/device';

/**
 * What the confirmation found: another passkey answered; no PRF output and the passkey was removed (`rejected`), the
 * hub refused its removal (`not_removed`) or it was kept (`kept`); or its slot is uploaded (`done`).
 */
export type ConfirmOutcome = 'other' | 'rejected' | 'not_removed' | 'kept' | 'done';

/** What happens to the passkey without PRF output: removed (a new passkey, KOR-22) or kept (a listed one). */
export type WithoutPrf = 'remove' | 'keep';

/** Confirms `credentialId` of the signed-in user; a cancelled gesture rejects with `CeremonyCancelled`. */
export async function confirmPasskey(
  app: AppSession,
  credentials: Credentials,
  origin: string,
  credentialId: string,
  identity: Identity,
  withoutPrf: 'remove',
): Promise<'other' | 'rejected' | 'not_removed' | 'done'>;
export async function confirmPasskey(
  app: AppSession,
  credentials: Credentials,
  origin: string,
  credentialId: string,
  identity: Identity,
  withoutPrf: 'keep',
): Promise<'other' | 'kept' | 'done'>;
export async function confirmPasskey(
  app: AppSession,
  credentials: Credentials,
  origin: string,
  credentialId: string,
  identity: Identity,
  withoutPrf: WithoutPrf,
): Promise<ConfirmOutcome> {
  const result = await signIn({ anon: app.anon, credentials, origin, allowCredential: credentialBytes(credentialId) });
  if (result.userId !== app.userId || result.credentialId !== credentialId) {
    await app.endSignIn(result);
    return 'other';
  }
  if (result.prf === null && withoutPrf === 'keep') {
    await app.endSignIn(result);
    return 'kept';
  }
  if (result.prf === null) {
    const removed = await rejectPasskey(app, credentialId);
    if (!removed) await app.endSignIn(result);
    await app.loadMe();
    return removed ? 'rejected' : 'not_removed';
  }
  // this browser continues with the session of the confirmed passkey; the previous one ends
  await app.client.request('POST', '/v1/session/end', { body: {} }).catch(() => null);
  await app.begin(result);
  await app.uploadPasskeySlot(result, identity);
  await app.loadMe();
  return 'done';
}
