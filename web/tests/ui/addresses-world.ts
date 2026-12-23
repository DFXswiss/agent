// The address of a subscription as the hub returns it with a row (ADR-1892 section 6c as amended on 2026-12-23): sealed
// for the members of one organization with that organization's member key, which the reader of the test world holds
// (a fixed key is put into its key ring when it holds none), or the reason why there is none. Every address is
// invented.
import { Secret } from '../../src/core/crypto/secret';
import { sealAddress } from '../../src/core/crypto/subaddress';
import { epochKey, ORG } from '../../src/core/log/state';
import type { Store } from '../../src/core/store';
import { addKeys, orgEntry } from '../../src/core/store/slices/orgs';
import type { HubMissing } from '../../src/core/subscriptions/addresses';

/** The hub's `address` of a row. */
export type WireAddress =
  | {
      readonly sealed: { readonly org_id: string; readonly epoch: number; readonly sealed: string };
      readonly missing: null;
    }
  | { readonly sealed: null; readonly missing: HubMissing };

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
  return { sealed: { org_id: org, epoch, sealed }, missing: null };
}

/** No address, with the hub's reason. */
export const missingAddress = (reason: HubMissing): WireAddress => ({ sealed: null, missing: reason });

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
