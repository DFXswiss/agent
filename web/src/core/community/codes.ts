// The error code of a failure of the community (14-community.md section 6) and the bound of the hub's count of the mutes,
// a module of its own: the views that only name them need nothing of the engine.
import { CryptoError } from '../crypto/errors';
import { HubError } from '../net/signedFetch';

/** Up to which number the hub counts the mutes (14-community.md section 4.1); one more says "more than" that. */
export const MUTES_COUNTED = 1_000;

/** The `HubError`/`CryptoError` code of a failure, `unavailable` for anything else. */
export function codeOf(error: unknown): string {
  return error instanceof HubError || error instanceof CryptoError ? error.code : 'unavailable';
}
