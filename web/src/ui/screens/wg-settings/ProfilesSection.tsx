// Rights profiles of a workgroup (ADR-094 section 2): the built-in roles and the own profiles of the organization and
// the workgroup with their operation types and read reach; writers of the workgroup add or remove a workgroup
// profile, admins an organization profile. The table shows the first ten by name and leads to the list page of all of
// them (`ProfilesScreen.tsx`). A profile is a voluntary restriction a person assigns to a task; nothing
// here restricts anybody by itself (E-11).
import { useState } from 'react';
import { type ListedProfile, NAME_RE, REACHES, type Reach } from '../../../core/profiles/profiles';
import { useI18n } from '../../i18n';
import { CheckPicker } from '../../lists/CheckPicker';
import '../../../core/i18n/lazy/profiles';
import '../../../core/i18n/lazy/wg-settings';
import { PRIMARY } from '../members/ActionDialog';
import { CARD_FORM, CARD_SECTION, CARD_TITLE, FORM_FIELD, FORM_LABEL } from '../../calm/Card';
import { Info, InfoRow } from '../../calm/Info';
import { Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
import { wgProfilesPath } from './paths';
import { profileAttributes, profileKey, ProfileMenu, useProfiles } from './profiles';

export function ProfilesSection({
  org,
  wg,
  writer,
  admin,
}: {
  readonly org: string;
  readonly wg: string;
  readonly writer: boolean;
  readonly admin: boolean;
}) {
  const { t, error } = useI18n();
  const { list, failed, save, remove } = useProfiles(org, wg, OVERVIEW_LIMIT);
  const [name, setName] = useState('');
  const [operations, setOperations] = useState<readonly string[]>([]);
  const [reads, setReads] = useState<Reach>('all');
  const [scope, setScope] = useState<'wg' | 'org'>('wg');
  const types = Object.keys(list?.classes ?? {}).sort();
  const valid = NAME_RE.test(name) && (scope === 'wg' ? writer : admin);
  return (
    <section className={CARD_SECTION} data-testid="wg-settings.profiles">
      <InfoRow
        info={
          <Info topic={t('profiles.title')} testId="wg-settings.profiles.info">
            {t('profiles.hint')}
          </Info>
        }
      >
        <h2 className={CARD_TITLE}>{t('profiles.title')}</h2>
      </InfoRow>
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="wg-settings.profiles.error">
          {error(failed).title}
        </p>
      )}
      {/* the prototype's profiles table: name, where it is defined, what it reads, its operations, Delete in the menu */}
      {list !== null && list.profiles.length > 0 && (
        <Overview
          total={list.total ?? null}
          // a hub that names no total: a full page may have more behind it
          more={list.total === undefined && list.profiles.length >= OVERVIEW_LIMIT}
          allTo={wgProfilesPath(org, wg)}
          testId="wg-settings.profiles.first"
        >
          <div className="-mx-4 border-y border-gray-200">
            <ResponsiveTable<ListedProfile>
              label={t('profiles.title')}
              columns={[
                {
                  id: 'name',
                  header: t('profiles.name'),
                  kind: 'title',
                  // one line each: the short cells keep their words whole, the operations take the rest of the width
                  // and are cut with the whole list on hover
                  cell: (item) => <span className="whitespace-nowrap font-medium">{item.name}</span>,
                },
                {
                  id: 'scope',
                  header: t('profiles.scope'),
                  kind: 'status',
                  cell: (item) => (
                    <span className="whitespace-nowrap text-sm">{t(`profiles.scope.${item.scope}`)}</span>
                  ),
                },
                {
                  id: 'reads',
                  header: t('profiles.reads'),
                  kind: 'extra',
                  cell: (item) => (
                    <span className="whitespace-nowrap text-sm text-gray-600">{t(`profiles.reads.${item.reads}`)}</span>
                  ),
                },
                {
                  id: 'operations',
                  header: t('profiles.operations'),
                  kind: 'extra',
                  fill: true,
                  cell: (item) => (
                    <span
                      className="block truncate text-sm text-gray-600"
                      title={item.operations.join(', ')}
                      data-testid="wg-settings.profile.operations"
                    >
                      {item.operations.join(', ')}
                    </span>
                  ),
                },
                {
                  id: 'menu',
                  header: t('profiles.actions'),
                  kind: 'menu',
                  cell: (item) => <ProfileMenu item={item} rights={{ writer, admin }} onDelete={remove} />,
                },
              ]}
              rows={list.profiles}
              limit={OVERVIEW_LIMIT}
              getKey={profileKey}
              rowAttributes={profileAttributes}
              testId="wg-settings.profiles.table"
            />
          </div>
        </Overview>
      )}
      {(writer || admin) && (
        // the design's form below the table: fields one under the other, at most 560 px, Save left below them
        <div className={CARD_FORM} data-testid="wg-settings.profile.form">
          <div className="flex min-w-0 flex-col gap-4">
            <label className={FORM_LABEL}>
              {t('profiles.name')}
              <input
                className={FORM_FIELD}
                value={name}
                onChange={(event) => setName(event.target.value.trim())}
                spellCheck={false}
                data-testid="wg-settings.profile.name"
              />
            </label>
            <label className={FORM_LABEL}>
              {t('profiles.reads')}
              <select
                className={FORM_FIELD}
                value={reads}
                onChange={(event) => setReads(event.target.value as Reach)}
                data-testid="wg-settings.profile.reads"
              >
                {REACHES.map((reach) => (
                  <option key={reach} value={reach}>
                    {t(`profiles.reads.${reach}`)}
                  </option>
                ))}
              </select>
            </label>
            {admin && (
              <label className={FORM_LABEL}>
                {t('profiles.scope')}
                <select
                  className={FORM_FIELD}
                  value={scope}
                  onChange={(event) => setScope(event.target.value as 'wg' | 'org')}
                  data-testid="wg-settings.profile.scope"
                >
                  <option value="wg">{t('profiles.scope.wg')}</option>
                  <option value="org">{t('profiles.scope.org')}</option>
                </select>
              </label>
            )}
          </div>
          <fieldset className="flex min-w-0 flex-col gap-1 text-sm" data-testid="wg-settings.profile.types">
            <legend>{t('profiles.operations')}</legend>
            <CheckPicker
              options={types.map((type) => ({ id: type, name: type }))}
              chosen={operations}
              onToggle={(type) =>
                setOperations(
                  operations.includes(type) ? operations.filter((item) => item !== type) : [...operations, type],
                )
              }
              attributes={(type) => ({ 'data-testid': 'wg-settings.profile.type', 'data-type': type })}
              testId="wg-settings.profile.types.choices"
              label={t('profiles.operations.search')}
            />
          </fieldset>
          <button
            type="button"
            className={`${PRIMARY} self-start`}
            disabled={!valid}
            onClick={() => save(scope, { name, operations, reads })}
            data-testid="wg-settings.profile.save"
          >
            {t('profiles.save')}
          </button>
        </div>
      )}
    </section>
  );
}
