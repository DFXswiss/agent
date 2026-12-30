// The hub's push subscriptions (rule E-50: they live centrally on the hub, only the browser's consent is per device):
//
// - `fetchPushKey`: `GET /v1/push/key` – the hub's VAPID public key, an uncompressed P-256 point (65 bytes).
// - `postSubscription`: `POST /v1/me/push-subscriptions {endpoint, keys, lang}` – upsert by endpoint; posted again on
//   every resync, so the language of the notifications follows the interface language.
// - `listSubscriptions`: `GET /v1/me/push-subscriptions` – every push device of the account; `listDevices` the newest
//   `limit` in the hub's order (the newest first) with the hub's total and the row it names as this browser's own.
// - `deleteSubscription`: `DELETE /v1/me/push-subscriptions/{id}`; an ID the hub no longer knows (`not_found`) is gone
//   already.
// - `deleteByEndpoint`: the row of an endpoint, found by the SHA-256 of the endpoint the hub lists, deleted.
//
// A malformed answer is `unavailable`, like the other clients of src/core.
import { b64uDecode } from '../encoding/b64u';
import { parseTime } from '../encoding/time';
import { type HubView, readViewed } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';

/** The part of the signed client the push code needs (`SignedClient`). */
export interface PushClient {
  request(method: string, target: string, options?: { readonly body?: unknown }): Promise<unknown>;
}

export type PushLang = 'de' | 'en';

/** Endpoint and keys of a browser subscription, as the hub takes them. */
export interface SubscriptionBody {
  readonly endpoint: string;
  readonly keys: { readonly p256dh: string; readonly auth: string };
}

/** One push device of the account. */
export interface PushDevice {
  readonly id: string;
  /** `apple`, `google`, `mozilla` or `microsoft`. */
  readonly service: string;
  readonly createdAt: number;
  readonly lastUsedAt: number | null;
  /** Lower-case hex SHA-256 of the endpoint. */
  readonly endpointSha256: string;
}

const KEY_BYTES = 65;

function malformed(): never {
  throw new HubError('unavailable', 200);
}

/** `GET /v1/push/key`: the key bytes for `pushManager.subscribe`. */
export async function fetchPushKey(client: PushClient): Promise<Uint8Array<ArrayBuffer>> {
  const body = await client.request('GET', '/v1/push/key');
  if (!isRecord(body)) malformed();
  let key: Uint8Array<ArrayBuffer>;
  try {
    key = b64uDecode(body.public_key, KEY_BYTES);
  } catch {
    malformed();
  }
  if (key[0] !== 4) malformed();
  return key;
}

/** `POST /v1/me/push-subscriptions`; returns the subscription ID. */
export async function postSubscription(client: PushClient, body: SubscriptionBody, lang: PushLang): Promise<string> {
  const answer = await client.request('POST', '/v1/me/push-subscriptions', { body: { ...body, lang } });
  if (!isRecord(answer) || typeof answer.subscription_id !== 'string') malformed();
  return answer.subscription_id;
}

function parseDevice(value: unknown): PushDevice {
  if (
    !isRecord(value) ||
    typeof value.subscription_id !== 'string' ||
    typeof value.service !== 'string' ||
    typeof value.endpoint_sha256 !== 'string' ||
    !/^[0-9a-f]{64}$/.test(value.endpoint_sha256)
  ) {
    malformed();
  }
  try {
    return {
      id: value.subscription_id,
      service: value.service,
      createdAt: parseTime(value.created_at),
      lastUsedAt: value.last_used_at === null ? null : parseTime(value.last_used_at),
      endpointSha256: value.endpoint_sha256,
    };
  } catch {
    malformed();
  }
}

/** `GET /v1/me/push-subscriptions`, newest first. */
export async function listSubscriptions(client: PushClient): Promise<PushDevice[]> {
  const body = await client.request('GET', '/v1/me/push-subscriptions');
  if (!isRecord(body) || !Array.isArray(body.subscriptions)) malformed();
  return body.subscriptions.map(parseDevice).sort((a, b) => b.createdAt - a.createdAt);
}

/** The most push devices of one account: the hub drops the one renewed longest ago beyond it, so its answer has no
 *  cursor and a page of this size is the whole list. */
export const DEVICES_MAX = 20;

/** The newest push devices of the account and how many there are, as the hub counts them. */
export interface DeviceList {
  readonly items: readonly PushDevice[];
  readonly total: number;
  /** The ID of this browser's own row, also when it is none of `items`; null without one. */
  readonly own: string | null;
  /** Whether the hub took the order asked for (`core/lists/view.ts`); absent for a read without one. */
  readonly viewed?: boolean;
}

const DEVICES = '/v1/me/push-subscriptions';

/** `GET /v1/me/push-subscriptions` with `limit` (at most `DEVICES_MAX`): the newest ones, newest first, or in the
 *  order of `view`; `endpoint` the SHA-256 of this browser's endpoint, by which the hub names its row (null without a
 *  subscription). */
export const listDevices = (
  client: PushClient,
  limit: number,
  endpoint: string | null,
  view?: HubView,
): Promise<DeviceList> =>
  readViewed(client, DEVICES, view, null, async (asked) => {
    const query = new URLSearchParams({
      limit: String(limit),
      ...(endpoint !== null && { endpoint_sha256: endpoint }),
      ...(asked !== null && { sort: asked.sort }),
    });
    const body = await client.request('GET', `${DEVICES}?${query.toString()}`);
    if (!isRecord(body) || !Array.isArray(body.subscriptions) || !Number.isSafeInteger(body.total)) malformed();
    return {
      items: body.subscriptions.map(parseDevice),
      total: body.total as number,
      own: body.own === null ? null : parseDevice(body.own).id,
    };
  });

/** `DELETE /v1/me/push-subscriptions/{id}`; `not_found` counts as deleted. */
export async function deleteSubscription(client: PushClient, id: string): Promise<void> {
  try {
    await client.request('DELETE', `/v1/me/push-subscriptions/${encodeURIComponent(id)}`);
  } catch (error) {
    if (!(error instanceof HubError && error.code === 'not_found')) throw error;
  }
}

/** Lower-case hex SHA-256 of the endpoint text (UTF-8), as the hub lists it. */
export async function endpointSha256(subtle: Pick<SubtleCrypto, 'digest'>, endpoint: string): Promise<string> {
  const digest = new Uint8Array(await subtle.digest('SHA-256', new TextEncoder().encode(endpoint)));
  return Array.from(digest, (byte) => byte.toString(16).padStart(2, '0')).join('');
}

/** Deletes the hub's row of `endpoint`; nothing when the hub lists none. */
export async function deleteByEndpoint(
  client: PushClient,
  subtle: Pick<SubtleCrypto, 'digest'>,
  endpoint: string,
): Promise<void> {
  const hash = await endpointSha256(subtle, endpoint);
  const found = (await listSubscriptions(client)).find((device) => device.endpointSha256 === hash);
  if (found !== undefined) await deleteSubscription(client, found.id);
}
