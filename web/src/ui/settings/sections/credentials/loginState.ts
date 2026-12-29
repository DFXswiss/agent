// The one control of a subscription's login in the section "Credentials" (06-web.md section 8.2), the same for both
// providers: "Connect subscription" without a login, "Connect again" with one, "Log in again" once the stored one ended.
import type { Summary } from '../../../../core/credentials/records';
import type { CredentialEntry } from '../../../../core/store/slices/credentials';
import type { SubscriptionKind } from '../../../../core/subscriptions/kinds';

export interface LoginState {
  /** A verified login is stored. */
  readonly stored: boolean;
  /** The stored login has ended; one without a known end has not. */
  readonly ended: boolean;
}

/** The summary of a subscription's login, of either provider. */
export type LoginSummary = Extract<Summary, { readonly origin: unknown }>;

/** The login's token has expired at `now` (Unix ms). */
export const loginExpired = ({ expiresAt }: LoginSummary, now: number): boolean =>
  expiresAt !== null && Date.parse(expiresAt) <= now;

/** The login has ended: its token has expired, or its record says why it needs a login. */
export const loginEnded = (summary: LoginSummary, now: number): boolean =>
  summary.relogin !== null || loginExpired(summary, now);

/** The summary of the own login of `kind`, absent without one that opened. */
const ownLogin = (entries: readonly CredentialEntry[], kind: SubscriptionKind): LoginSummary | undefined =>
  entries
    .map(({ summary }) => summary)
    .find((summary): summary is LoginSummary => summary !== null && 'origin' in summary && summary.kind === kind);

/** The address of the account of the own login of `kind`, null without one. */
export const loginEmail = (entries: readonly CredentialEntry[], kind: SubscriptionKind): string | null =>
  ownLogin(entries, kind)?.email ?? null;

/** The state of the own login of `kind` at `now` (Unix ms); `mailbox`: its opened record holds a mailbox of its own that
 *  a device can sign in with (`mailboxSignsIn`); `unused`: its stored use leaves the own sessions out. */
export function loginState(
  entries: readonly CredentialEntry[],
  kind: SubscriptionKind,
  now: number,
): LoginState & { readonly mailbox: boolean; readonly unused: boolean } {
  return {
    unused: ownLogin(entries, kind)?.ownSessions === false,
    mailbox: entries.some(({ summary }) => summary?.kind === kind && 'mailbox' in summary && summary.mailbox === true),
    stored: entries.some((entry) => entry.kind === kind && entry.status === 'verified'),
    ended: entries.some(
      ({ summary }) => summary !== null && 'origin' in summary && summary.kind === kind && loginEnded(summary, now),
    ),
  };
}

/** The key of the control's label. */
export const loginLabel = ({ stored, ended }: LoginState) =>
  ended ? 'credentials.claude.renew' : stored ? 'credentials.claude.reconnect' : 'credentials.claude.connect';
