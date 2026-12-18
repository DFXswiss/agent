// Settings section "Profile" (14-community.md section 6): the user ID with a copy button – the operator needs it to
// grant the community moderator role (`agent-hub community moderator grant --user ID`). The ID is not secret.
import '../../../../core/i18n/lazy/account';
import { useState } from 'react';
import type { SettingsSection } from '../../../registries/settings-sections';
import { CopyButton, type CopyState } from '../../../calm/CopyButton';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { QUIET } from '../../../screens/task/look';

export function AccountSection() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const userId = useStore((state) => state.me.userId, app.store);
  // the outcome is said below the explanation of the ID, where it always stood: the shared control reports it
  const [copy, setCopy] = useState<CopyState>('idle');
  if (userId === null) return null;
  return (
    // the profile's facts as the design's fact list: the label above its value, the ID in mono with a quiet "Copy"
    <dl className="flex min-w-0 flex-col gap-2">
      <dt className="text-xs text-gray-500">{t('account.user-id')}</dt>
      <dd className="flex min-w-0 flex-col gap-2">
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <code className="select-all break-all font-mono text-sm text-gray-700" data-testid="settings.account.user-id">
            {userId}
          </code>
          <CopyButton
            text={userId}
            label={t('account.copy')}
            className={QUIET}
            onResult={setCopy}
            testId="settings.account.copy"
          />
        </span>
        <span className="text-xs text-gray-500">{t('account.user-id.help')}</span>
        {copy !== 'idle' && (
          <span role="status" className="text-sm text-gray-700" data-testid={`settings.account.${copy}`}>
            {t(copy === 'copied' ? 'account.copied' : 'account.copy-failed')}
          </span>
        )}
      </dd>
    </dl>
  );
}

export const section: SettingsSection = {
  id: 'account',
  page: 'account',
  order: 5,
  titleKey: 'account.title',
  Component: AccountSection,
};
