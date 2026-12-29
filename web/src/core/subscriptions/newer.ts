// The write of a record at a hub of any age: the fields a hub may not know yet, and what it is asked without them.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';

/** Whether a hub does not know a field of the request: it names the object that holds the field, here the whole body
 *  (`''`), and nothing else, never the field's name. */
export const unknownField = (error: unknown): boolean =>
  error instanceof HubError &&
  error.code === 'request_invalid' &&
  isRecord(error.detail) &&
  Array.isArray(error.detail.pointers) &&
  error.detail.pointers.length === 1 &&
  error.detail.pointers[0] === '';

/** The fields of a write by its kind an older hub may not know and that may be left out, the newest one first (`NEWER`
 *  of `agent_platform.sublist`). */
const NEWER: readonly string[] = ['logout', 'compared', 'same_login'];

/** `PUT` with every field of `newer` the hub knows: one that does not know a field refuses the write and is asked once
 *  more without it, the newest field first. `expected_version` holds in every case. A write over a stored record names
 *  its signature in `expected_sig`, which is never left out: a record deleted and created again has the same ID and may
 *  have the same version. A hub that does not know that field stores nothing and the write ends
 *  `signature_hub_outdated` (`put_over` of `agent_platform.sublist`). */
export async function putKnown(
  context: Pick<RequestsContext, 'client'>,
  target: string,
  body: Readonly<Record<string, unknown>>,
  newer: readonly string[] = NEWER,
): Promise<unknown> {
  let put = body;
  for (const field of newer) {
    if (put[field] === undefined) continue;
    try {
      return await context.client.request('PUT', target, { body: put });
    } catch (error) {
      if (!unknownField(error)) throw error;
    }
    const { [field]: _unknown, ...known } = put;
    put = known;
  }
  try {
    return await context.client.request('PUT', target, { body: put });
  } catch (error) {
    if (put.expected_sig === undefined || !unknownField(error)) throw error;
    throw new RequestError('signature_hub_outdated');
  }
}
