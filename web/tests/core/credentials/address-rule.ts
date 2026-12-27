// The hub's rule that no subscription is stored without its address (ADR-1892 section 6e, `agent_hub.credentials.given`,
// `subscriptions.addresses.with_record`), as the test hubs apply it to a write: `address` of the epoch of the record
// with a new record, an upload and a move, `addresses` with an entry of every organization that reads it from now on;
// else `400 request_invalid` with the reason `address_required`. `stored` is what a hub answers for the record then.
import type { Sealed } from '../../../src/core/crypto/signed';
import { HubError } from '../../../src/core/net/signedFetch';

export interface OwnerAddress {
  readonly epoch: number;
  readonly sealed: string;
}

export interface OrgAddress {
  readonly org_id: string;
  readonly epoch: number;
  readonly sealed: string;
}

/** The body of a write of a record. */
export interface AddressedWrite {
  readonly record: Sealed;
  readonly address?: OwnerAddress;
  readonly addresses?: readonly OrgAddress[];
}

const SEALED_RE = /^[A-Za-z0-9_-]{496}$/;

const refused = (pointer: string) =>
  new HubError('request_invalid', 400, { pointers: [pointer], reason: 'address_required' });

/** Checks the addresses of a write (module comment): `named` whether it must name the account, `readers` the
 *  organizations it must name. */
export function checkAddresses(sent: AddressedWrite, named: boolean, readers: readonly string[]): void {
  const { epoch } = sent.record.header as { epoch: number };
  if (named && sent.address === undefined) throw refused('/address');
  if (sent.address !== undefined && (sent.address.epoch !== epoch || !SEALED_RE.test(sent.address.sealed)))
    throw new HubError('request_invalid', 400, { pointers: ['/address'] });
  const orgs = (sent.addresses ?? []).map((item) => item.org_id);
  if (new Set(orgs).size !== orgs.length || (sent.addresses ?? []).some((item) => !SEALED_RE.test(item.sealed)))
    throw new HubError('request_invalid', 400, { pointers: ['/addresses'] });
  if (readers.some((org) => !orgs.includes(org))) throw refused('/addresses');
}
