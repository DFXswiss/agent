// Settings section "Push notifications": the entry of the settings registry. The section itself (`PushView`) and the
// push code are loaded on demand when the settings show it, so the first load of the app stays within its budget
// (06-web.md section 12.2).
import { lazy, Suspense } from 'react';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useI18n } from '../../../i18n';
import { ChunkBoundary } from '../../../lazy/ChunkBoundary';
import { CARD_BODY } from '../../../screens/task/look';
import { SectionHead } from '../../SectionHead';

const PushView = lazy(() => import('./PushView'));

export function LazyPushSection() {
  const { t } = useI18n();
  return (
    <ChunkBoundary
      fallback={
        <>
          <SectionHead id="push" title={t('push.title')} />
          <p className={`${CARD_BODY} text-sm text-gray-700`} data-testid="push.unavailable">
            {t('app.screen-unavailable.title')}
          </p>
        </>
      }
    >
      <Suspense
        fallback={
          <>
            <SectionHead id="push" title={t('push.title')} />
            <p className={`${CARD_BODY} text-sm text-gray-700`} data-testid="push.loading">
              {t('app.loading')}
            </p>
          </>
        }
      >
        <PushView />
      </Suspense>
    </ChunkBoundary>
  );
}

export const section: SettingsSection = {
  id: 'push',
  page: 'preferences',
  order: 26,
  titleKey: 'push.title',
  ownHead: true,
  Component: LazyPushSection,
};
