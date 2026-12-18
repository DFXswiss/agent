// The merge criteria and the separation of duties of a workgroup (ADR-094 sections 5 and 6; part of the settings
// form): passed verdicts of review sessions on the head, their profile, green checks, approving GitHub reviews and
// separate duties. Every field is optional and off by default: without them only GitHub's own rules decide (E-11).
import { useId } from 'react';
import { mergeValues, type SettingsInput } from '../../../core/wg-settings/settings';
import { FORM_FIELD, FORM_LABEL } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { useI18n } from '../../i18n';
import '../../../core/i18n/lazy/wg-settings';

const FIELD = FORM_FIELD;

export function MergeFields({
  input,
  edit,
}: {
  readonly input: SettingsInput;
  readonly edit: (next: Partial<SettingsInput>) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  const values = mergeValues(input);
  const count = (value: string): number => (value.trim() === '' ? 0 : Number(value));
  return (
    <fieldset className="flex min-w-0 flex-col gap-4" data-testid="wg-settings.merge">
      {/* the explanation of the merge rules beside their legend, on demand (calm pages: no sentence under it) */}
      <legend className="mb-2 flex items-center gap-x-1 text-sm font-medium text-gray-900">
        <span>{t('wg-settings.merge.legend')}</span>
        <Info topic={t('wg-settings.merge.legend')} testId="wg-settings.merge.info">
          {t('wg-settings.merge.hint')}
        </Info>
      </legend>
      {/* the merge rules stacked, each field at the form's full width with its label above (the design) */}
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-verdicts`}>{t('wg-settings.merge.verdicts')}</label>
        <input
          id={`${id}-verdicts`}
          type="number"
          min={0}
          className={FIELD}
          value={values.verdicts}
          onChange={(event) => edit({ mergeVerdicts: count(event.target.value) })}
          data-testid="wg-settings.merge.verdicts"
        />
      </div>
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-profile`}>{t('wg-settings.merge.profile')}</label>
        <input
          id={`${id}-profile`}
          className={FORM_FIELD}
          value={values.profile}
          onChange={(event) => edit({ mergeVerdictProfile: event.target.value })}
          spellCheck={false}
          data-testid="wg-settings.merge.profile"
        />
      </div>
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-approvals`}>{t('wg-settings.merge.approvals')}</label>
        <input
          id={`${id}-approvals`}
          type="number"
          min={0}
          className={FIELD}
          value={values.approvals}
          onChange={(event) => edit({ mergeApprovals: count(event.target.value) })}
          data-testid="wg-settings.merge.approvals"
        />
      </div>
      <div className="flex min-h-11 items-center gap-2">
        <input
          id={`${id}-green`}
          type="checkbox"
          className="h-5 w-5"
          checked={values.green}
          onChange={(event) => edit({ mergeChecksGreen: event.target.checked })}
          data-testid="wg-settings.merge.green"
        />
        <label htmlFor={`${id}-green`} className="flex min-h-11 items-center">
          {t('wg-settings.merge.green')}
        </label>
      </div>
      <div className="flex min-h-11 items-center gap-2">
        <input
          id={`${id}-separate`}
          type="checkbox"
          className="h-5 w-5"
          checked={values.separate}
          onChange={(event) => edit({ separateDuties: event.target.checked })}
          data-testid="wg-settings.merge.separate"
        />
        <label htmlFor={`${id}-separate`} className="flex min-h-11 items-center">
          {t('wg-settings.merge.separate')}
        </label>
      </div>
    </fieldset>
  );
}
