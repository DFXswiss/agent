// A stored login of every registered kind of subscription (ADR-3383), for the tests that run over all of them.
import { PROFILE_CLAIM } from '../../../src/core/credentials/address';
import type { SubscriptionKind } from '../../../src/core/subscriptions/kinds';
import { SUBSCRIPTION } from './world';

const part = (value: unknown) => btoa(JSON.stringify(value)).replace(/=+$/, '');
/** The login of the second provider a device made; its token names the address of its account. */
export const PROGRAM_LOGIN = {
  token: `${part({})}.${part({ [PROFILE_CLAIM]: { email: 'program@example.com' } })}.not-real-0004`,
  refresh_token: 'test-program-refresh-not-real-0005',
  account_id: 'acc-1',
  // never reached: an ended login has another label
  expires_at: '2999-01-01T00:00:00.000Z',
  kind: 'oauth_login',
};
/** A stored login of every registered kind: its body, the address a page names it by, and a body from before that
 *  names none. A further kind does not compile without its entry. */
export const STORED: Readonly<
  Record<SubscriptionKind, { readonly body: object; readonly email: string; readonly unnamed: object }>
> = {
  claude_subscription: {
    body: SUBSCRIPTION,
    email: SUBSCRIPTION.email,
    unnamed: { ...SUBSCRIPTION, email: null },
  },
  openai_subscription: {
    body: PROGRAM_LOGIN,
    email: 'program@example.com',
    unnamed: { token: 'program-login-not-real' },
  },
};
