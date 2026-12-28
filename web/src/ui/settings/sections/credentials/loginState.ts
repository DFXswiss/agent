// The one control of a subscription's login in the section "Credentials" (06-web.md section 8.2), the same for both
// providers: "Connect subscription" without a login, "Connect again" with one, "Log in again" once the stored one ended.
import type { CredentialEntry } from '../../../../core/store/slices/credentials';

export interface LoginState {
  /** A verified login is stored. */
  readonly stored: boolean;
  /** The stored login has ended; one without a known end has not. */
  readonly ended: boolean;
}

/** The state of the own login of `kind` at `now` (Unix ms); `mailbox`: its opened record holds a mailbox of its own. */
export function loginState(
  entries: readonly CredentialEntry[],
  kind: 'claude_subscription' | 'openai_subscription',
  now: number,
): LoginState & { readonly mailbox: boolean } {
  return {
    mailbox: entries.some(({ summary }) => summary?.kind === kind && 'mailbox' in summary && summary.mailbox === true),
    stored: entries.some((entry) => entry.kind === kind && entry.status === 'verified'),
    ended: entries.some(({ summary }) => {
      if (summary?.kind !== 'claude_subscription' && summary?.kind !== 'openai_subscription') return false;
      return summary.kind === kind && summary.expiresAt !== null && Date.parse(summary.expiresAt) <= now;
    }),
  };
}

/** The key of the control's label. */
export const loginLabel = ({ stored, ended }: LoginState) =>
  ended ? 'credentials.claude.renew' : stored ? 'credentials.claude.reconnect' : 'credentials.claude.connect';
