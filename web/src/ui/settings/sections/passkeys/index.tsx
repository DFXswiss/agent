// Settings section "Passkeys and recovery" (06-web.md sections 3.2, 3.3 and 3.6): the passkeys of the account with
// "Add passkey" and "Remove", whether this browser can unlock without passkey PRF ("Forget"), and the recovery code:
// create one, or a new one, at any time (KOR-01, KOR-22); the account code others use to admit the account (ADR-060).
// In the card of the section the table comes first, then each further part below a hairline (the design's parts).
import type { SettingsSection } from '../../../registries/settings-sections';
import { PART } from '../../../screens/task/look';
import { AccountCode } from './AccountCode';
import { AddPasskey } from './AddPasskey';
import { PasskeyList } from './PasskeyList';
import { RecoveryCode } from './RecoveryCode';
import { ThisBrowser } from './ThisBrowser';

export function PasskeysSection() {
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PasskeyList />
      <div className={PART}>
        <AddPasskey />
      </div>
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
  id: 'passkeys',
  page: 'account',
  order: 10,
  titleKey: 'passkeys.title',
  Component: PasskeysSection,
};
