// Settings section "Passkeys" (06-web.md sections 3.2, 3.3 and 3.6): the passkeys of the account with
// "Add passkey" and "Remove" - the design's card "Passkeys". Staying signed in, the recovery code and the account code
// are the card "Sign-in and recovery" below it (`sections/recovery`).
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../../core/i18n';
import { useI18n } from '../../../i18n';
import type { SettingsSection } from '../../../registries/settings-sections';
import { Sheet } from '../../../responsive/Sheet';
import { QUIET } from '../../../screens/task/look';
import { AddPasskey } from './AddPasskey';
import { PasskeyList } from './PasskeyList';
import { usePasskeyPages } from './rows';

export function PasskeysSection() {
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <PasskeyList />
    </div>
  );
}

/** The hub's number of passkeys beside the card's title (nothing before it is read). */
export function PasskeyCount() {
  const { locale } = useI18n();
  const { total } = usePasskeyPages(1);
  return total === null ? null : <>{formatNumber(total, locale)}</>;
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
