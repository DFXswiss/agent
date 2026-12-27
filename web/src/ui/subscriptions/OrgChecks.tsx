// The organizations a subscription serves, as check boxes in the shared searchable picker: of a new subscription
// (`OrgChoice`) and of the use of a further one (`UseEditor`).
import '../../core/i18n/lazy/lists';
import { useI18n } from '../i18n';
import { CheckPicker } from '../lists/CheckPicker';
import { useOrgNames } from './orgNames';

export function OrgChecks({
  id,
  orgs,
  chosen,
  onToggle,
}: {
  /** The test id of one organization is `<id>.<org>`. */
  readonly id: string;
  readonly orgs: readonly string[];
  readonly chosen: readonly string[];
  readonly onToggle: (org: string) => void;
}) {
  const { t } = useI18n();
  const names = useOrgNames(orgs);
  return (
    <CheckPicker
      // never an ID as visible text (ADR-796 C9): an organization without a known name is named by its kind
      options={names.map(([org, name]) => ({ id: org, name: name === '' ? t('orgs.unnamed') : name }))}
      chosen={chosen}
      onToggle={onToggle}
      attributes={(org) => ({ 'data-testid': `${id}.${org}` })}
      testId={`${id}.choices`}
      label={t('lists.picker.orgs')}
    />
  );
}
