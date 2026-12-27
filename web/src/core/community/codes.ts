// The error code of a failure of the community (14-community.md section 6), a module of its own: the views that only
// name a failure need nothing of the engine.
import { CryptoError } from '../crypto/errors';
import { HubError } from '../net/signedFetch';

/** The `HubError`/`CryptoError` code of a failure, `unavailable` for anything else. */
export function codeOf(error: unknown): string {
  return error instanceof HubError || error instanceof CryptoError ? error.code : 'unavailable';
}
