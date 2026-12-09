// Settings section "Telegram": the entry of the settings registry on the page "Connections". The section itself
// (`TelegramView`) and its core module are loaded on demand when the settings show it, so the first load of the app
// stays within its budget (06-web.md section 12.2). It is the one place of the user's Telegram bot (rule E-61).
import { lazy, Suspense } from 'react';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useI18n } from '../../../i18n';
import { ChunkBoundary } from '../../../lazy/ChunkBoundary';

const TelegramView = lazy(() => import('./TelegramView'));

export function LazyTelegramSection() {
  const { t } = useI18n();
  return (
    <ChunkBoundary fallback={<p data-testid="telegram.unavailable">{t('app.screen-unavailable.title')}</p>}>
      <Suspense fallback={<p data-testid="telegram.loading">{t('app.loading')}</p>}>
        <TelegramView />
      </Suspense>
    </ChunkBoundary>
  );
}

export const section: SettingsSection = {
  id: 'telegram',
  page: 'connections',
  order: 64,
  titleKey: 'settings.telegram.title',
  Component: LazyTelegramSection,
};
