// The addresses of a subscription as the hub returns them (ADR-1892 section 6e): with a row of another owner sealed for
// the members of one organization with that organization's member key, which the reader of the test world holds (a fixed
// key is put into its key ring when it holds none), and in the owner's list sealed under the owner's credential key.
// Every address is invented.
import { Secret } from '../../src/core/crypto/secret';
import { sealAddress, sealOwnerAddress } from '../../src/core/crypto/subaddress';
import { epochKey, ORG } from '../../src/core/log/state';
import type { Store } from '../../src/core/store';
import { addKeys, orgEntry } from '../../src/core/store/slices/orgs';

/** The hub's `address` of a row. */
export interface WireAddress {
  readonly sealed: { readonly org_id: string; readonly epoch: number; readonly sealed: string };
}

/** The member key of `org` at its current epoch the reader holds; a fixed key of the test world when it holds none. */
export function memberKey(store: Store, org: string): { readonly epoch: number; readonly key: Secret } {
  const entry = orgEntry(store.getState().orgs, org);
  const epoch = entry.log?.state.epoch(ORG, org) ?? 1;
  const known = entry.keys.get(epochKey(ORG, org, epoch));
  if (known !== undefined) return { epoch, key: known };
  const key = Secret.of(Uint8Array.from({ length: 32 }, (_, index) => (index * 7 + 3) & 255));
  addKeys(store, org, new Map([[epochKey(ORG, org, epoch), key]]));
  return { epoch, key };
}

/** `email` sealed for the members of `org` as the address of the record `record`. */
export async function sealedAddress(store: Store, org: string, record: string, email: string): Promise<WireAddress> {
  const { epoch, key } = memberKey(store, org);
  const sealed = await sealAddress(key, { orgId: org, epoch, recordId: record }, email);
  return { sealed: { org_id: org, epoch, sealed } };
}

/** An address no reader opens: sealed for a record nobody asks for. */
export const strangeAddress = (store: Store, org: string): Promise<WireAddress> =>
  sealedAddress(store, org, '0190f000-0000-7000-8000-00000000fffe', 'strange@example.com');

/** The entry of `email` in its owner's list (`own_addresses`, `addresses`), sealed under the owner's credential key of
 *  the epoch; null (a record from before) without one. */
export async function ownedEntry(
  owner: string,
  key: Secret,
  record: string,
  email: string | null,
  { version = 1, epoch = 1, kind = 'claude_subscription' } = {},
) {
  const slot = { ownerId: owner, epoch, recordId: record };
  const sealed = email === null ? null : await sealOwnerAddress(key, slot, email);
  return {
    id: record,
    kind,
    version,
    sealed: [],
    due: [],
    address: sealed === null ? null : { epoch, sealed },
    owner_due: sealed === null,
  };
}

/** The addresses `byRef` (record ID → address) sealed for `org`, as the hub returns them with the rows. */
export async function addresses(
  store: Store,
  org: string,
  byRef: Readonly<Record<string, string>>,
): Promise<Record<string, WireAddress>> {
  const found: Record<string, WireAddress> = {};
  for (const [record, email] of Object.entries(byRef)) found[record] = await sealedAddress(store, org, record, email);
  return found;
}
