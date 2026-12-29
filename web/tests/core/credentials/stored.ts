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
interface Stored {
  readonly body: object;
  readonly email: string;
  /** A body from before that names no address. */
  readonly unnamed: object;
  /** The login of another account that replaces it, and its address. */
  readonly next: { readonly body: object; readonly email: string };
}

/** The address of the account a second login confirms. */
const NEXT = 'next@example.com';

/** A stored login of every registered kind: its body and the address a page names it by. A further kind does not
 *  compile without its entry. */
export const STORED: Readonly<Record<SubscriptionKind, Stored>> = {
  claude_subscription: {
    body: SUBSCRIPTION,
    email: SUBSCRIPTION.email,
    unnamed: { ...SUBSCRIPTION, email: null },
    next: { body: { ...SUBSCRIPTION, email: NEXT }, email: NEXT },
  },
  openai_subscription: {
    body: PROGRAM_LOGIN,
    email: 'program@example.com',
    unnamed: { token: 'program-login-not-real' },
    next: {
      body: { ...PROGRAM_LOGIN, token: `${part({})}.${part({ [PROFILE_CLAIM]: { email: NEXT } })}.not-real-0006` },
      email: NEXT,
    },
  },
};
