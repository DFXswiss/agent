// A subscription moved to its organization (ADR-1892) through the Agent API the agent tool uses for it
// (`agent_platform/orgsubs.py`, `agent-platform subscriptions transfer`), with the web core's crypto: the e2e helpers
// cannot run the tool, so this does its steps for one record - the organization's first credential key wrapped for
// every reader of its verified log (`POST /v1/orgs/{org}/credentials/rotate`), the job
// (`POST /v1/orgs/{org}/subscription-transfers`) and the record opened with the admin's own `CK` and sealed again for
// the organization with the same ID and the next version (`PUT .../items/{id}`). The address stays inside the sealed
// record; the hub never sees it.
import { b64uDecode } from '../../src/core/encoding/b64u';
import { uuid7 } from '../../src/core/encoding/ids';
import { bodyJson, parseJson } from '../../src/core/encoding/json';
import { formatTime } from '../../src/core/encoding/time';
import { newHeader, openCredential, sealCredential } from '../../src/core/crypto/credential';
import { Secret } from '../../src/core/crypto/secret';
import { unwrapKey } from '../../src/core/crypto/wrap';
import { buildWraps } from '../../src/core/log/catchup';
import { excludedFor } from '../../src/core/log/platform';
import { compareSlots, CRED, credReaders } from '../../src/core/log/wraps';
import type { PageUser } from './user.ts';

const KIND = 'claude_subscription';

interface StoredRecord {
  readonly record: { readonly header: { readonly epoch: number; readonly version: number; readonly author: string } };
}

/** The admin's own credential key of `epoch` (its self-wrap of `GET /v1/wraps`). */
async function ownKey(admin: PageUser, epoch: number): Promise<Secret> {
  const listed = (await admin.request('GET', '/v1/wraps')) as {
    wraps: { scope: string; scope_id: string; epoch: number; wrap: string }[];
  };
  const own = listed.wraps.find(
    (wrap) => wrap.scope === CRED && wrap.scope_id === admin.userId && wrap.epoch === epoch,
  );
  if (own === undefined) throw new Error(`no own credential key of epoch ${epoch}`);
  return unwrapKey(
    admin.identity.kem,
    { scope: CRED, scope_id: admin.userId, epoch, recipient: admin.userId },
    own.wrap,
  );
}

/**
 * Moves the admin's own subscription `record` to the organization `org` (a fresh organization without a credential
 * key yet, whose admin `admin` is), as `agent-platform subscriptions transfer` does: afterwards the hub lists it with
 * the organization as its owner, and only its admins open it.
 */
export async function transferToOrg(admin: PageUser, org: string, record: string): Promise<void> {
  const log = await admin.log(org);
  const platform = await admin.platform();
  // the organization's first credential key, wrapped for its assigned devices and its active admins (KM-35)
  const epoch = 1;
  const key = Secret.random(32);
  const slots = [...credReaders([log.state], org, excludedFor(platform, log.state))]
    .map((recipient) => ({ scope: CRED, scope_id: org, epoch, recipient }))
    .sort(compareSlots);
  const wraps = await buildWraps(admin.identity, slots, () => key, [log.state]);
  await admin.request('POST', `/v1/orgs/${org}/credentials/rotate`, { epoch, wraps, records: [] });
  // the record as its login stored it (written by a device of the admin), opened with the admin's own key
  const stored = (await admin.request('GET', `/v1/subscriptions/${record}`)) as StoredRecord;
  const { header } = stored.record;
  const writer = log.state.member(header.author);
  const authorSig = header.author === admin.userId ? admin.identity.sigPublic() : b64uDecode(writer?.sig ?? '');
  const body = parseJson(await openCredential(await ownKey(admin, header.epoch), stored.record, authorSig));
  // the job, then the one record sealed again for the organization
  const job = uuid7();
  await admin.request('POST', `/v1/orgs/${org}/subscription-transfers`, {
    id: job,
    direction: 'to_org',
    filter: 'e2e=org-owned',
    subscriptions: [record],
  });
  const fields = newHeader({
    id: record,
    owner: org,
    kind: KIND,
    version: header.version + 1,
    epoch,
    author: admin.userId,
    ts: formatTime(Date.now()),
  });
  const sealed = await sealCredential(key, fields, bodyJson(body), admin.identity.sig.privateKey);
  await admin.request('PUT', `/v1/orgs/${org}/subscription-transfers/${job}/items/${record}`, {
    record: sealed,
    expected_version: header.version,
  });
}
