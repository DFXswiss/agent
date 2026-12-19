// Settings section "Agent vault" (ADR-101 decision 5, ADR-904 stage S1e): the entry of the settings registry, on the
// page "Vault" of the category "Account", its one place (ADR-642), a tab of its own as the DFX Work design has it. The view (`VaultView`) and its core module are loaded on demand when the page shows it, so the
// first load of the app stays within its budget (06-web.md section 12.2).
import { lazy, Suspense } from 'react';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useI18n } from '../../../i18n';
import { ChunkBoundary } from '../../../lazy/ChunkBoundary';

const VaultView = lazy(() => import('./VaultView'));

export function LazyVaultSection() {
  const { t } = useI18n();
  return (
    <ChunkBoundary fallback={<p data-testid="vault.unavailable">{t('app.screen-unavailable.title')}</p>}>
      <Suspense fallback={<p data-testid="vault.loading">{t('app.loading')}</p>}>
        <VaultView />
      </Suspense>
    </ChunkBoundary>
  );
}

export const section: SettingsSection = {
  id: 'vault',
  page: 'vault',
  order: 68,
  titleKey: 'vault.title',
  Component: LazyVaultSection,
};
