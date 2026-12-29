// Settings section "Notifications of tasks" on the page "Preferences" (ADR-906 section 9; work package WM-17): one
// switch per preference key of the hub's notification kinds (`core/notifications/work-kinds.ts` `PREFERENCES`, the
// extension point a later package adds its kind to), stored in the person's settings at the hub
// (`core/work/preferences.ts`). A section of the feature `work_management`: while the hub has it off the page does not
// show it and nothing is read or sent. A switch shows the hub's stored value, never the click: while the hub has not
// answered it keeps its state with the pending mark; a refusal is said in words and the switch keeps the focus. One
// change is saved at a time: a click on another switch meanwhile waits in line with the mark "Waits to be saved", is
// said, and is saved when its turn comes. Once the line is saved, the switch of the last change takes the focus only
// where it would otherwise sit on the body; a person who moved on to another control keeps it there. A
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

/** A change the person asked for: the switch `key` to `on`. */
interface Wanted {
  readonly key: string;
  readonly on: boolean;
}

export function WorkNotificationsSection() {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const preferences = useStore(selectPreferences, app.store);
  const config = useStore((state) => state.config.config, app.store);
  // one change is saved at a time (each reads the hub's settings right before its write); a change asked for meanwhile
  // waits in line with its mark and is said, never dropped
  const [saving, setSaving] = useState<string | null>(null);
  const [waiting, setWaiting] = useState<readonly string[]>([]);
  const [failures, setFailures] = useState<Readonly<Record<string, string>>>({});
  const line = useRef<Wanted[]>([]);
  const busy = useRef(false);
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

  /** Saves the changes of the line one after the other; the switch of the last one takes the focus only from the
   *  body. */
  const run = async () => {
    busy.current = true;
    let first = true;
    for (let next = line.current.shift(); next !== undefined; next = line.current.shift()) {
      const { key, on } = next;
      setWaiting(line.current.map((wanted) => wanted.key));
      setSaving(key);
      setFailures(({ [key]: _gone, ...rest }) => rest);
      const label = t(`watching.preference.${key}`);
      // a change that waited was said when it joined the line: the answer of the one before stays to be heard
      if (first) say(t('watching.preferences.pending'));
      first = false;
      try {
        await savePreference({ client: app.tasks.client, store: app.store }, key, on);
        say(`${label}: ${t('watching.preferences.saved')}`);
      } catch (caught) {
        const code = errorCode(caught);
        setFailures((was) => ({ ...was, [key]: code }));
        say(`${label}: ${error(code).title}`);
      }
      if (line.current.length === 0 && document.activeElement === document.body) buttons.current.get(key)?.focus();
    }
    setSaving(null);
    busy.current = false;
  };

  const change = (key: string, on: boolean) => {
    // the switch that is saved or waits takes no second change until its turn ended
    if (key === saving || line.current.some((wanted) => wanted.key === key)) return;
    line.current.push({ key, on });
    if (busy.current) {
      setWaiting(line.current.map((wanted) => wanted.key));
      say(`${t(`watching.preference.${key}`)}: ${t('watching.preferences.queued')}`);
      return;
    }
    void run();
  };

  return (
    <div className="flex flex-col gap-2" data-testid="settings.work-notifications.switches">
      {/* two columns from `md`, as the card "Interface" beside it: half the height for the same switches (ADR-796 C2) */}
      <ul className="grid min-w-0 grid-cols-1 items-start gap-x-6 gap-y-1 md:grid-cols-2">
        {shown.map(({ key }) => {
          const on = preferenceOn(preferences, key);
          const now = saving === key;
          const queued = waiting.includes(key);
          const failed = failures[key] ?? null;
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
                aria-disabled={now || queued || undefined}
                className="inline-flex min-h-11 flex-1 items-center justify-between gap-4 rounded-lg border border-theme-border px-4 text-left text-sm text-theme-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-8"
                onClick={() => change(key, !on)}
                data-testid={`settings.work-notifications.${key}.switch`}
                data-on={String(on)}
              >
                <span>{t(`watching.preference.${key}`)}</span>
                <span className="text-xs font-medium text-theme-text-subtle" aria-hidden="true">
                  {on ? t('watching.preferences.on') : t('watching.preferences.off')}
                </span>
              </button>
              {now && (
                <span
                  className="text-xs font-medium text-theme-accent-text"
                  data-testid={`settings.work-notifications.${key}.pending`}
                >
                  {t('watching.preferences.pending')}
                </span>
              )}
              {queued && (
                <span
                  className="text-xs font-medium text-theme-text-subtle"
                  data-testid={`settings.work-notifications.${key}.queued`}
                >
                  {t('watching.preferences.queued')}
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
