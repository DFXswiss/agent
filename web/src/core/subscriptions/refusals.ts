// The refusals of adding, moving and changing a subscription that have words of their own on "Manage subscriptions"
// (ADR-1882 as amended on 2026-12-25; the twin of the reasons `agent_platform.errors.NEXT_FOR_REASON` names for the
// commands). The hub answers them as a catalog code with a `detail` (`reason`, `pointers`); `refusalOf` turns such an
// answer into a `RequestError` with the refusal as its code, so the page says what to do and never only "conflict".
// Every other error stays as it is.
import { ADDRESS_KEY_MISSING, ADDRESS_REQUIRED } from '../credentials/address';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { RequestError } from '../requests/client';
import { NEWER_RECORD, NOT_WRITTEN_WHOLE, SUBSCRIPTION_REPLACED } from './replaced';

export const REFUSALS = [
  /** The organization already holds a login of the same account, which has one quota. */
  'same_account',
  /** One of two compared logins names no address, so whether both are of one account is unknown: no refusal of a move,
   *  but the reason a subscription was not compared (`NotCompared`). */
  'no_address',
  /** The platform renews the login within the next minutes, so it does not move now. */
  'renewal_due',
  /** The person holds a login of the second provider already, and the hub is from before 2026-12-27. */
  'program_exists',
  /** A further subscription of the second provider is switched off (`org_program_subscriptions`). */
  'program_further_off',
  /** The chosen device cannot store a subscription of the second provider by its ID yet. */
  'program_device_outdated',
  'first_program_full',
  'second_program_full',
  /** Another unfinished move holds the subscription. */
  'transfer_pending',
  /** A login of the subscription runs now. */
  'in_use',
  /** Only the person whose move brought it to the organization moves it back. */
  'not_moved_by_you',
  /** No subscription is stored without its account's address (ADR-1892 section 6e): the hub's reason and this client's. */
  ADDRESS_REQUIRED,
  /** This browser does not hold the current key of an organization whose members must read the address. */
  ADDRESS_KEY_MISSING,
  /** A hub before the one list would remove whatever login of the second provider is there (`onelist.ts`). */
  'removal_hub_outdated',
  /** The first name or note of the own login, while a device of the person has a runner that would then take it for a
   *  further one (`checkOwnWords`). */
  'own_words_device_outdated',
  /** A hub that does not compare the signature could replace a record created again under the same ID (`newer.ts`). */
  'signature_hub_outdated',
  /** Another login took the place of the one a change was made for (`replaced.ts`). */
  SUBSCRIPTION_REPLACED,
  /** "Only measure" was chosen while another device released the subscription further (`setSubscriptionUse`). */
  'use_changed',
  /** The own mailbox of the stored subscription holds more than this client can write back whole (`wholeRefusal`). */
  NOT_WRITTEN_WHOLE,
  /** The stored subscription holds fields of a newer version beside its mailbox, which no change here can keep. */
  NEWER_RECORD,
] as const;
export type Refusal = (typeof REFUSALS)[number];

export const isRefusal = (code: string): code is Refusal => (REFUSALS as readonly string[]).includes(code);

/** The `detail` of a hub's refusal, `{}` without one. */
export const detailOf = (error: HubError): Record<string, unknown> => (isRecord(error.detail) ? error.detail : {});

const names = (error: HubError, pointer: string): boolean => {
  const { pointers } = detailOf(error);
  return Array.isArray(pointers) && pointers.includes(pointer);
};

/** The refusal a hub's answer to a login or a move is (module comment), null for any other error. */
function refusal(error: unknown): Refusal | null {
  if (!(error instanceof HubError)) return null;
  const { reason } = detailOf(error);
  if (error.code === 'size_exceeded' && (reason === 'first_program_full' || reason === 'second_program_full'))
    return reason;
  if (error.code === 'request_invalid' && reason === ADDRESS_REQUIRED) return ADDRESS_REQUIRED;
  if (error.code === 'conflict' && reason === 'in_use') return 'in_use';
  if (error.code === 'conflict' && reason === 'duplicate') return 'transfer_pending';
  return null;
}

/** `error` as the page words it (module comment). */
export function refusalOf(error: unknown): unknown {
  const found = refusal(error);
  return found === null ? error : new RequestError(found);
}

/** `refusalOf` for the start of a move back to the user: the hub names the subscription another person moved. At the
 *  start of a move to an organization the same pointer says something else, so it stays the hub's code there. */
export function moveBackRefusal(error: unknown): unknown {
  if (error instanceof HubError && error.code === 'request_invalid' && names(error, '/subscriptions'))
    return new RequestError('not_moved_by_you');
  return refusalOf(error);
}

/** `refusalOf` for a login of the second provider, which names its record as the request's slot: a device that keeps no
 *  records by their ID, or a new record while the switch is off. */
export function programLoginRefusal(error: unknown): unknown {
  if (error instanceof HubError && error.code === 'peer_outdated') return new RequestError('program_device_outdated');
  if (error instanceof HubError && error.code === 'request_invalid' && names(error, '/slot'))
    return new RequestError('program_further_off');
  return refusalOf(error);
}
