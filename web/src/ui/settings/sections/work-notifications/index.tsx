// Settings section "Notifications of tasks" on the page "Preferences" (ADR-906 section 9; work package WM-17): one
// switch per preference key of the hub's notification kinds (`core/notifications/work-kinds.ts` `PREFERENCES`, the
// extension point a later package adds its kind to), stored in the person's settings at the hub
// (`core/work/preferences.ts`). A section of the feature `work_management`: while the hub has it off the page does not
// show it and nothing is read or sent. A switch shows the hub's stored value, never the click: while the hub has not
// answered it keeps its state with the pending mark; a refusal is said in words and the switch keeps the focus. A
// preference of another feature (`conflict_fixes` needs `auto_fix_conflicts`) is shown only while that feature is on.
import { useRef, useState } from 'react';
import { PREFERENCES } from '../../../../core/notifications/work-kinds';
import { featureOn, WORK_MANAGEMENT } from '../../../../core/work/features';
import { preferenceOn, savePreference, selectPreferences } from '../../../../core/work/preferences';
import { LiveRegion } from '../../../a11y/LiveRegion';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useAppEnv } from '../../../shell/context';
import { errorCode } from '../../../shell/errors';
import '../../../../core/i18n/lazy/watching';

/** What the section says: set anew for every event, so a repeated identical text is said again. */
function useSaid(): [{ readonly text: string; readonly round: number }, (text: string) => void] {
  const [said, setSaid] = useState({ text: '', round: 0 });
  return [said, (text: string) => setSaid((was) => ({ text, round: was.round + 1 }))];
}

type Status =
  { readonly key: string; readonly state: 'saving' } | { readonly key: string; readonly code: string } | null;

export function WorkNotificationsSection() {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const preferences = useStore(selectPreferences, app.store);
  const config = useStore((state) => state.config.config, app.store);
  const [status, setStatus] = useState<Status>(null);
  const [said, say] = useSaid();
  const buttons = useRef(new Map<string, HTMLButtonElement>());
  const shown = PREFERENCES.filter((item) => item.feature === null || featureOn(config, item.feature));

  if (preferences === null) {
    // the hub has not answered the choices (an older hub, a profile not read yet): no switch is shown as a value
    return (
      <p className="text-sm text-theme-text-muted" data-testid="settings.work-notifications.unread">
        {t('watching.preferences.unread')}
      </p>
    );
  }

  const change = async (key: string, on: boolean) => {
    if (status !== null && 'state' in status) return;
    setStatus({ key, state: 'saving' });
    const label = t(`watching.preference.${key}`);
    say(t('watching.preferences.pending'));
    try {
      await savePreference({ client: app.tasks.client, store: app.store }, key, on, locale);
      setStatus(null);
      say(`${label}: ${t('watching.preferences.saved')}`);
    } catch (caught) {
      const code = errorCode(caught);
      setStatus({ key, code });
      say(`${label}: ${error(code).title}`);
    } finally {
      buttons.current.get(key)?.focus();
    }
  };

  return (
    <div className="flex flex-col gap-2" data-testid="settings.work-notifications.switches">
      <p className="text-sm text-theme-text-muted">{t('watching.preferences.intro')}</p>
      <ul className="flex flex-col gap-1">
        {shown.map(({ key }) => {
          const on = preferenceOn(preferences, key);
          const saving = status !== null && status.key === key && 'state' in status;
          const failed = status !== null && status.key === key && 'code' in status ? status.code : null;
          return (
            <li
              key={key}
              className="flex flex-wrap items-center gap-2"
              data-testid={`settings.work-notifications.${key}`}
            >
              <button
                ref={(node) => {
                  if (node === null) buttons.current.delete(key);
                  else buttons.current.set(key, node);
                }}
                type="button"
                role="switch"
                aria-checked={on}
                aria-disabled={saving || undefined}
                className="inline-flex min-h-11 flex-1 items-center justify-between gap-4 rounded-lg border border-theme-border px-4 text-left text-sm text-theme-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-8"
                onClick={() => void change(key, !on)}
                data-testid={`settings.work-notifications.${key}.switch`}
                data-on={String(on)}
              >
                <span>{t(`watching.preference.${key}`)}</span>
                <span className="text-xs font-medium text-theme-text-subtle" aria-hidden="true">
                  {on ? t('watching.preferences.on') : t('watching.preferences.off')}
                </span>
              </button>
              {saving && (
                <span
                  className="text-xs font-medium text-theme-accent-text"
                  data-testid={`settings.work-notifications.${key}.pending`}
                >
                  {t('watching.preferences.pending')}
                </span>
              )}
              {failed !== null && (
                <p
                  className="w-full text-sm text-theme-danger-text"
                  data-testid={`settings.work-notifications.${key}.error`}
                >
                  {error(failed).title}
                </p>
              )}
            </li>
          );
        })}
      </ul>
      <LiveRegion text={said.text} round={said.round} testId="settings.work-notifications.live" />
    </div>
  );
}

export const section: SettingsSection = {
  id: 'work-notifications',
  page: 'preferences',
  order: 24,
  titleKey: 'settings.work-notifications.title',
  feature: WORK_MANAGEMENT,
  Component: WorkNotificationsSection,
};
