// U-WEB-credentials (WEB-10): the owner decision of 2026-12-14 gives the second agent program's API key and
// subscription login every protection of the first program's - sealed in the browser under the user's CK, never in a
// request, the hub's copy or the browser's state, opened by the user's CK only - proven by the same checks for the
// model-access records of both programs.
import { describe, expect, it } from 'vitest';
import { openCredential } from '../../../src/core/crypto/credential';
import { parseJson } from '../../../src/core/encoding/json';
import { loadCredentials, putCredential } from '../../../src/core/credentials/records';
import { HubError } from '../../../src/core/net/signedFetch';
import { API_KEY, credWorld, type CredWorld, SUBSCRIPTION } from './world';

/** The second agent program's API key and subscription login (contracts/credentials/openai_*.json). */
const PROGRAM_KEY = { key: 'test-program-key-not-real-0101' };
const PROGRAM_LOGIN = {
  token: 'test-program-login-not-real-0102',
  email: 'program@example.com',
  expires_at: '2026-12-31T12:00:00.000Z',
};

/** The routes of the record of `kind` on the world's hub, as the world has them for the first program's records. */
function routeRecord(t: CredWorld, kind: string): void {
  t.client.on(`GET /v1/me/credentials/${kind}`, () => {
    const found = t.hub.records.get(kind);
    if (found === undefined) throw new HubError('not_found', 404);
    return { record: found.record };
  });
  t.client.on(`PUT /v1/me/credentials/${kind}`, (sent) => t.hub.put(kind, sent as never));
}

describe('the model-access records of both agent programs', () => {
  it.each([
    ['anthropic_api_key', API_KEY, API_KEY.key],
    ['claude_subscription', SUBSCRIPTION, SUBSCRIPTION.token],
    ['openai_api_key', PROGRAM_KEY, PROGRAM_KEY.key],
    ['openai_subscription', PROGRAM_LOGIN, PROGRAM_LOGIN.token],
  ] as const)('keep the secret of %s out of every request, the hub and the state', async (kind, body, secret) => {
    const t = await credWorld();
    routeRecord(t, kind);
    expect(await putCredential(t.context, kind, body)).toBe(1);
    const stored = t.hub.records.get(kind)!;
    expect(stored.record.header).toMatchObject({ owner: t.me.id, author: t.me.id, kind, epoch: 1 });
    expect(JSON.stringify(t.client.calls)).not.toContain(secret);
    expect(JSON.stringify(stored)).not.toContain(secret);
    expect(parseJson(await openCredential(t.credKey, stored.record, t.me.identity.sigPublic()))).toEqual(body);
    const [entry] = await loadCredentials(t.context);
    expect(entry).toMatchObject({ kind, status: 'verified' });
    expect(JSON.stringify(t.store.getState())).not.toContain(secret);
  });
});
