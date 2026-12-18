// Settings section "Appearance" (in the card "Interface" with the language) (06-web.md section 12.3a; ADR-906 section 10, work package WM-04): the theme of the
// interface - follow the device, light or dark -, saved in the person's settings at the hub (`PUT /v1/me/settings`,
// `theme`), so it follows the person to every browser. The section belongs to work management (`feature`): on a hub
// that has it switched off the page "Preferences" does not show it. The chosen button is the hub's stored value, not
// the click: while the hub has not answered, and when it refuses, the choice stays what it was.
import { useState } from 'react';
import type { ThemeChoice } from '../../../../core/theme/theme';
import { WORK_MANAGEMENT } from '../../../../core/work/features';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { SettingsSection } from '../../../registries/settings-sections';
import { ToggleGroup } from '../../../responsive/ToggleGroup';
import { useAppEnv } from '../../../shell/context';
import { errorCode } from '../../../shell/errors';

/** The choices in the prototype's order and words: Light, Dark, System. */
const ORDER: readonly ThemeChoice[] = ['light', 'dark', 'system'];

type Status = 'idle' | 'saving' | 'saved' | { readonly code: string };

export function AppearanceSection() {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const stored = useStore((state) => state.session.theme, app.store);
  const [status, setStatus] = useState<Status>('idle');
  const change = async (next: ThemeChoice) => {
    if (status === 'saving') return;
    setStatus('saving');
    try {
      await app.saveTheme(next, locale);
      setStatus('saved');
    } catch (caught) {
      setStatus({ code: errorCode(caught) });
    }
  };
  return (
    <div className="flex flex-col gap-2">
      <span className="text-xs text-gray-500" aria-hidden="true">
        {t('settings.appearance.theme')}
      </span>
      <ToggleGroup
        value={stored ?? 'system'}
        values={ORDER}
        label={t('settings.appearance.label')}
        text={(theme) => t(`settings.appearance.${theme}`)}
        onChange={(theme) => void change(theme)}
        testId="settings.appearance.theme"
        data={{ 'data-saving': String(status === 'saving') }}
      />
      {status === 'saved' && (
        <p role="status" className="text-sm text-gray-700" data-testid="settings.appearance.saved">
          {t('settings.appearance.saved')}
        </p>
      )}
      {typeof status === 'object' && (
        <p role="alert" className="text-sm text-red-800" data-testid="settings.appearance.error">
          {error(status.code).title}
        </p>
      )}
    </div>
  );
}

export const section: SettingsSection = {
  id: 'appearance',
  page: 'preferences',
  order: 22,
  titleKey: 'settings.appearance.title',
  card: 'settings.interface.title',
  feature: WORK_MANAGEMENT,
  Component: AppearanceSection,
};
