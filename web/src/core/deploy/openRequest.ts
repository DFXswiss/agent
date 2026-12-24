// The open deploy request of a target, for the link from the workgroup's deploy targets to the approval page
// `/deploy/<target>/<request ID>` (ADR-849 section 7): the request appears on the platform as soon as the device
// proposed it, without a notification and without a session.
//
// Only the headers the hub keeps in the clear are read here (`checkHeader`): the newest proposal's `meta.request` and
// `meta.not_after`, and the newest status's `meta.deployed`. Nothing here is trusted: the approval page opens the
// proposal, checks the device's signature, parses the text with the gate's rules and refuses signing on its own; this
// module only decides whether to show the link.
//
// - `openRequestOf`: from the entries of one read, `open` with the newest proposal whose `not_after` has not passed and
//   that no later status names deployed, else `none`; `cut` when the read stopped before the newest entries, where a
//   newer proposal or status may be among those not read, so nothing is decided.
// - `loadOpenRequest`: one read of the mailbox (`readEntries`, the Agent API only) and `openRequestOf`.
// - `approvalPath`: the address of the approval page.
import { CryptoError } from '../crypto/errors';
import type { RequestsContext } from '../requests/client';
import { checkHeader, type EntryHeader, type Listed, readEntries } from './mailbox';

/** The open request of a target: its ID, until when the device's proposal is valid, and its place in the mailbox. */
export interface OpenRequest {
  readonly request: string;
  readonly notAfter: string;
  readonly seq: number;
}

/** What one read of a target's mailbox says (module comment). */
export type OpenState =
  ({ readonly kind: 'open' } & OpenRequest) | { readonly kind: 'none' } | { readonly kind: 'cut' };

/** The header of a listed entry when it has the hub's form, else null (such an entry is skipped). */
function headerOf(item: Listed): EntryHeader | null {
  const value = item.entry;
  if (typeof value !== 'object' || value === null || !('header' in value)) return null;
  try {
    return checkHeader((value as { header: unknown }).header);
  } catch (caught) {
    if (caught instanceof CryptoError) return null;
    throw caught;
  }
}

/** The newest proposal that is still valid at `now` and that no later status names deployed (module comment). */
export function openRequestOf(entries: readonly Listed[], cut: boolean, now: number): OpenState {
  if (cut) return { kind: 'cut' };
  let proposal: OpenRequest | null = null;
  let deployed: { readonly request: string; readonly seq: number } | null = null;
  for (const item of entries) {
    const header = headerOf(item);
    if (header === null) continue;
    if (header.kind === 'proposal' && (proposal === null || item.seq > proposal.seq)) {
      proposal = { request: header.meta.request!, notAfter: header.meta.not_after!, seq: item.seq };
    }
    if (header.kind === 'status' && (deployed === null || item.seq > deployed.seq)) {
      deployed = { request: header.meta.deployed!, seq: item.seq };
    }
  }
  if (proposal === null || Date.parse(proposal.notAfter) <= now) return { kind: 'none' };
  if (deployed !== null && deployed.seq > proposal.seq && deployed.request === proposal.request) {
    return { kind: 'none' };
  }
  return { kind: 'open', ...proposal };
}

/** One read of the target's mailbox and what it says (module comment). */
export async function loadOpenRequest(
  context: Pick<RequestsContext, 'client'>,
  target: string,
  now: number,
): Promise<OpenState> {
  const { entries, cut } = await readEntries(context, target);
  return openRequestOf(entries, cut, now);
}

/** The address of the approval page of one request. */
export function approvalPath(target: string, request: string): string {
  return `/deploy/${encodeURIComponent(target)}/${request}`;
}
