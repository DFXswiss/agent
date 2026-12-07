// Settings section "Push notifications": the entry of the settings registry. The section itself (`PushView`) and the
// push code are loaded on demand when the settings show it, so the first load of the app stays within its budget
// (06-web.md section 12.2).
import { lazy, Suspense } from 'react';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useI18n } from '../../../i18n';
import { ChunkBoundary } from '../../../lazy/ChunkBoundary';

const PushView = lazy(() => import('./PushView'));

export function LazyPushSection() {
  const { t } = useI18n();
  return (
    <ChunkBoundary fallback={<p data-testid="push.unavailable">{t('app.screen-unavailable.title')}</p>}>
      <Suspense fallback={<p data-testid="push.loading">{t('app.loading')}</p>}>
        <PushView />
      </Suspense>
    </ChunkBoundary>
  );
}

export const section: SettingsSection = {
  id: 'push',
  page: 'preferences',
  order: 85,
  titleKey: 'push.title',
  Component: LazyPushSection,
};
