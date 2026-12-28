// The subscriptions of both programs with every field their contracts name, and the credential world that also answers
// for the record of the second program (WEB-10).
import { HubError } from '../../../src/core/net/signedFetch';
import { credWorld, type CredWorld, MAILBOX } from './world';

/** `credWorld` whose hub also hands out the person's record of the second program. */
export async function programWorld(): Promise<CredWorld> {
  const t = await credWorld();
  t.client.on('GET /v1/me/credentials/openai_subscription', () => {
    const found = t.hub.records.get('openai_subscription');
    if (found === undefined) throw new HubError('not_found', 404);
    return { record: found.record };
  });
  return t;
}

/** A subscription of the first program with every field its contract names but `relogin`. */
export const FULL_SUBSCRIPTION = {
  token: 'double-access-token',
  email: 'claude@example.com',
  kind: 'oauth_login',
  expires_at: '2026-11-23T20:00:00.000Z',
  refresh_token: 'refresh-token-of-a-test',
  scopes: ['user:inference', 'user:profile'],
  subscription_type: 'max',
  rate_limit_tier: 'default_max_20x',
  name: 'Mine',
  note: 'Kept',
  use: { pool: true, orgs: ['0190f0f0-0000-7000-8000-0000000000a1'] },
  own_sessions: true,
  mailbox: MAILBOX,
};

/** A subscription of the second program with every field its contract names but `relogin`. */
export const FULL_PROGRAM = {
  token: 'double-program-token-not-real',
  refresh_token: 'double-program-refresh-not-real',
  account_id: 'account-one',
  expires_at: '2026-11-23T20:00:00.000Z',
  kind: 'oauth_login',
  name: 'Second',
  note: 'For reviews',
  use: { pool: true, orgs: ['0190f0f0-0000-7000-8000-0000000000a1'] },
  own_sessions: true,
  email: 'second@example.com',
};
