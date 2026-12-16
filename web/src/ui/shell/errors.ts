// The catalog code of anything a flow throws: protocol errors carry their code, and so do the client's own refusals
// (`OrgActionError` of a write to an org whose log is blocked or not verified, `RequestError`) – everything else is
// `unavailable` (network, unexpected). A client refusal is never said as "the platform is not reachable". The screens
// show the catalog text, never an exception message.
import { CryptoError } from '../../core/crypto/errors';
import { HubError } from '../../core/net/signedFetch';

export function errorCode(error: unknown): string {
  if (error instanceof CryptoError || error instanceof HubError) return error.code;
  const code = error instanceof Error ? (error as { code?: unknown }).code : undefined;
  return typeof code === 'string' && code !== '' ? code : 'unavailable';
}
