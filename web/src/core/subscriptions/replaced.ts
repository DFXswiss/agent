// Whether a subscription read again after a refused write is still the login the write was made for. The hub refuses a
// write over another record than the one it names (`expected_version`, `expected_sig`) as `version_conflict`, whether
// the login was renewed or renamed meanwhile, or removed and logged in again under the same ID. Every write that tries
// once more therefore keeps what it read first and goes on only over a demonstrated continuation of it (`continues`);
// anything else is `subscription_replaced`, and nothing is written. No kind of subscription differs here. The twin of
// `continues` in `agent_platform.subscriptions`: both decide by what the opened bodies themselves name.
import { bodyEmail, programAccount } from '../credentials/address';
import { ED25519_SIGNATURE_BYTES } from '../crypto/keys';
import { sha256 } from '../crypto/subtle';
import { b64uDecode } from '../encoding/b64u';
import { fromUtf8, toHex, utf8 } from '../encoding/bytes';
import { bodyJson } from '../encoding/json';
import { formatTime, parseTime } from '../encoding/time';
import { RequestError } from '../requests/client';
import { isSubscriptionKind } from './kinds';

/** What tells two logins of one provider apart: the address in lower case and the account the login names
 *  (`accountOf`). */
export interface ProgramAccount {
  readonly email: string | null;
  readonly account: string | null;
}

/** Whether two logins are of one account, which has one quota (ADR-1882, "One account, one record"): the same address,
 *  and no two different accounts. The account alone says nothing: the members of a team share it, each with a quota of
 *  their own; a login that names no address is compared with none. */
export const sameAccount = (one: ProgramAccount, other: ProgramAccount): boolean =>
  one.email !== null &&
  one.email === other.email &&
  (one.account === null || other.account === null || one.account === other.account);

/** The body fields that are no part of the login: its owner's name, note, use and mailbox. */
export const OWNERS_WORDS: readonly string[] = ['name', 'note', 'use', 'mailbox'];

/** The login of a body without its owner's words, in one form whatever the order of its fields. It holds the token. */
export const loginOf = (body: Readonly<Record<string, unknown>>): string =>
  fromUtf8(bodyJson(Object.fromEntries(Object.entries(body).filter(([name]) => !OWNERS_WORDS.includes(name)))));

/** A subscription as a write read and opened it, nothing secret: `login` is a digest of its login (`loginOf`), null for
 *  one that names neither a token nor an address. */
export interface Held extends ProgramAccount {
  readonly kind: string;
  readonly version: number;
  readonly sig: string;
  readonly login: string | null;
}

/** The opened record as `Held`. */
export async function heldOf(
  { kind, version, sig }: Pick<Held, 'kind' | 'version' | 'sig'>,
  body: Readonly<Record<string, unknown>>,
): Promise<Held> {
  const email = bodyEmail(kind, body)?.toLowerCase() ?? null;
  const known = email !== null || (typeof body.token === 'string' && body.token !== '');
  const login = known ? toHex(await sha256(utf8(loginOf(body)))) : null;
  return { kind, version, sig, login, email, account: programAccount(body) };
}

/** Whether `now` is the very record `before`: the same version with the same signature. */
export const unchanged = (before: Pick<Held, 'version' | 'sig'>, now: Pick<Held, 'version' | 'sig'>): boolean =>
  before.version === now.version && before.sig === now.sig;

/** Whether `now` continues `before`: it is unchanged, or a later version of the same kind with the same login (its
 *  owner's words changed) or of the same account (a renewal, a login again). An equal version with another signature
 *  and a lower version are a record created anew. */
export const continues = (before: Held, now: Held): boolean =>
  unchanged(before, now) ||
  (now.version > before.version &&
    now.kind === before.kind &&
    ((before.login !== null && now.login === before.login) || sameAccount(before, now)));

/** The refusal of a write whose subscription was replaced since it was read. */
export const SUBSCRIPTION_REPLACED = 'subscription_replaced';

/** The refusals of a change of a stored subscription that this client can read and not write back whole (`wholeRefusal`
 *  of `credentials/records.ts`), which would drop what its owner set elsewhere: its own mailbox alone holds more, so the
 *  owner can remove that one here, or a newer version stored fields beside it, which nothing here can remove. */
export const NOT_WRITTEN_WHOLE = 'not_written_whole';
export const NEWER_RECORD = 'newer_record';

/** `subscription_replaced` unless `now` continues `before`. */
export function checkContinues(before: Held, now: Held): void {
  if (!continues(before, now)) throw new RequestError(SUBSCRIPTION_REPLACED);
}

/** The time the next version of a record of `kind` is signed at: the own one (`now`), for a subscription never one
 *  before the version it replaces (`replaced`, its signed `ts`; null for a new record). A device refuses every version
 *  signed before the login that was stored again, so one that a clock running ahead signed would keep each later one
 *  out, also the one that withdraws a release. A record of another kind takes the own time. */
export const signedAt = (kind: string, now: number, replaced: unknown): string =>
  formatTime(isSubscriptionKind(kind) && replaced !== null ? Math.max(now, parseTime(replaced)) : now);

/** Whether a stored record names a signature the hub can compare: without one a write would name none (JSON drops it)
 *  and replace whatever is there. Its form alone: a record that does not verify can still be replaced by a new login. */
export function hasSignature(record: unknown): record is { readonly sig: string } {
  try {
    b64uDecode((record as { sig?: unknown } | null)?.sig, ED25519_SIGNATURE_BYTES);
    return true;
  } catch {
    return false;
  }
}
