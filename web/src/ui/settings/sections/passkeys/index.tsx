// Settings section "Passkeys" (06-web.md sections 3.2, 3.3 and 3.6): the passkeys of the account with
// "Add passkey" and "Remove" - the design's card "Passkeys". Staying signed in, the recovery code and the account code
// are the card "Sign-in and recovery" below it (`sections/recovery`).
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { passkeysOf } from '../../../../core/account/passkeys';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { SettingsSection } from '../../../registries/settings-sections';
import { Sheet } from '../../../responsive/Sheet';
import { useAppEnv } from '../../../shell/context';
import { QUIET } from '../../../screens/task/look';
import { AddPasskey } from './AddPasskey';
import { PasskeyList } from './PasskeyList';

export function PasskeysSection() {
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PasskeyList />
    </div>
  );
}

/** The number of passkeys beside the card's title (nothing before the profile is read). */
export function PasskeyCount() {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  return profile === null ? null : <>{passkeysOf(profile).length}</>;
}

/** The tools of the card: "Recover account" and "Add a passkey", which opens the adding in the one dialog. */
export function PasskeyTools() {
  const { t } = useI18n();
  const [adding, setAdding] = useState(false);
  return (
    <>
      <Link className={QUIET} to="/recover" data-testid="passkeys.recover">
        {t('passkeys.recover')}
      </Link>
      <button type="button" className={QUIET} onClick={() => setAdding(true)} data-testid="passkeys.add.open">
        {t('passkeys.add.open')}
      </button>
      {adding && (
        <Sheet
          title={t('passkeys.add.title')}
          testId="passkeys.add.dialog"
          onClose={() => setAdding(false)}
          dismiss={t('passkeys.add.close')}
          dismissTestId="passkeys.add.close"
        >
          <AddPasskey />
        </Sheet>
      )}
    </>
  );
}

export const section: SettingsSection = {
  id: 'passkeys',
  page: 'account',
  order: 10,
  titleKey: 'passkeys.title',
  Component: PasskeysSection,
  Count: PasskeyCount,
  Tools: PasskeyTools,
};
