// Settings section "Account" (14-community.md section 6): the user ID with a copy button – the operator needs it to
// grant the community moderator role (`agent-hub community moderator grant --user ID`). The ID is not secret.
import '../../../../core/i18n/lazy/account';
import { useState } from 'react';
import type { SettingsSection } from '../../../registries/settings-sections';
import { CopyButton, type CopyState } from '../../../calm/CopyButton';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';

export function AccountSection() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const userId = useStore((state) => state.me.userId, app.store);
  // the outcome is said below the explanation of the ID, where it always stood: the shared control reports it
  const [copy, setCopy] = useState<CopyState>('idle');
  if (userId === null) return null;
  return (
    <div className="flex flex-col gap-2">
      <p className="font-medium">{t('account.user-id')}</p>
      <div className="flex flex-wrap items-center gap-3">
        <code
          className="select-all break-all rounded bg-gray-100 px-2 py-1 font-mono text-sm"
          data-testid="settings.account.user-id"
        >
          {userId}
        </code>
        <CopyButton
          text={userId}
          label={t('account.copy')}
          className="min-h-11 rounded border border-gray-400 px-4"
          onResult={setCopy}
          testId="settings.account.copy"
        />
      </div>
      <p className="text-sm text-gray-700">{t('account.user-id.help')}</p>
      {copy !== 'idle' && (
        <p role="status" data-testid={`settings.account.${copy}`}>
          {t(copy === 'copied' ? 'account.copied' : 'account.copy-failed')}
        </p>
      )}
    </div>
  );
}

export const section: SettingsSection = {
  id: 'account',
  page: 'account',
  order: 5,
  titleKey: 'account.title',
  Component: AccountSection,
};
