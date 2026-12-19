// Settings section "Sign-in and recovery" (06-web.md sections 3.2, 3.3 and 3.6): whether this browser can unlock
// without passkey PRF ("Forget"), the recovery code - create one, or a new one, at any time (KOR-01, KOR-22) - and the
// account code others use to admit the account (ADR-060), each a part of the card below a hairline. The card stands
// below "Passkeys" on the page "Account" (the DFX Work design keeps the passkeys card to its table).
import type { SettingsSection } from '../../../registries/settings-sections';
import { PART } from '../../../screens/task/look';
import { AccountCode } from '../passkeys/AccountCode';
import { RecoveryCode } from '../passkeys/RecoveryCode';
import { ThisBrowser } from '../passkeys/ThisBrowser';

export function RecoverySection() {
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="recovery.section">
      <div className={PART}>
        <ThisBrowser />
      </div>
      <div className={PART}>
        <RecoveryCode />
      </div>
      {/* without an account code the part is left out, with its hairline */}
      <div className={`${PART} empty:hidden`}>
        <AccountCode />
      </div>
    </div>
  );
}

export const section: SettingsSection = {
  id: 'recovery',
  page: 'account',
  order: 12,
  titleKey: 'passkeys.recovery-card.title',
  Component: RecoverySection,
};
