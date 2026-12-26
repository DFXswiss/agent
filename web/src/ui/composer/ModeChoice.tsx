// The working modes of a new task (ADR-098 sections 2 and 3): the field "Working modes" – empty, never taken over from
// an earlier task (E-32), and preselected only with `coordinator` while the hub has `coordinator_default` on (ADR-1417
// addendum "The chosen default", `Composer.defaultModes`), which the person sees and may untick – lists the hub's
// catalogue with the titles in the user's language and
// the summary behind the (i) beside it. A mode whose needed modes are not chosen says so and offers to choose them together in one
// click (E-05); nothing is added without that click. Shown only when the hub offers modes.
import '../../core/i18n/lazy/modes';
import { useId } from 'react';
import { missingNeeds, modeTitle, withNeeds } from '../../core/modes/modes';
import { Info, InfoRow } from '../calm/Info';
import { useI18n } from '../i18n';
import { useModeCatalogue } from '../modes/catalogue';

export function ModeChoice({
  value,
  onChange,
  disabled,
}: {
  readonly value: readonly string[];
  readonly onChange: (value: readonly string[]) => void;
  readonly disabled: boolean;
}) {
  const { t, locale } = useI18n();
  const label = useId();
  const { catalogue } = useModeCatalogue(true, true);
  if (catalogue.length === 0) return null;
  const toggle = (name: string, checked: boolean) =>
    onChange(checked ? [...value, name] : value.filter((item) => item !== name));
  return (
    <fieldset className="flex flex-col gap-1" aria-labelledby={label} data-testid="composer.modes">
      <legend className="flex items-center gap-x-1 text-sm">
        <span id={label}>{t('modes.field.label')}</span>
        <Info topic={t('modes.field.label')} testId="composer.modes.info">
          {t('modes.field.hint')}
        </Info>
      </legend>
      <ul className="flex flex-col gap-1">
        {catalogue.map((entry) => {
          const missing = missingNeeds(catalogue, value, entry.name);
          const names = missing.map((name) => modeTitle(catalogue, name, locale)).join(', ');
          return (
            <li key={entry.name} className="flex flex-col" data-testid="composer.mode" data-mode={entry.name}>
              <InfoRow
                info={
                  <Info topic={entry.title[locale]} testId="composer.mode.info">
                    {entry.summary[locale]}
                  </Info>
                }
              >
                <label className="flex min-h-11 items-center gap-2">
                  <input
                    type="checkbox"
                    className="h-5 w-5"
                    checked={value.includes(entry.name)}
                    disabled={disabled}
                    onChange={(event) => toggle(entry.name, event.target.checked)}
                    data-testid="composer.mode.check"
                  />
                  <span>{entry.title[locale]}</span>
                </label>
              </InfoRow>
              {missing.length > 0 && (
                <p className="flex flex-wrap items-center gap-2 pl-8 text-sm" data-testid="composer.mode.needs">
                  <span>{t('modes.needs', { modes: names })}</span>
                  <button
                    type="button"
                    className="min-h-11 rounded border border-gray-300 px-4"
                    disabled={disabled}
                    onClick={() => onChange(withNeeds(catalogue, value, entry.name))}
                    data-testid="composer.mode.with-needs"
                  >
                    {t('modes.needs.add', { modes: names })}
                  </button>
                </p>
              )}
            </li>
          );
        })}
      </ul>
    </fieldset>
  );
}
