// Every rights profile usable in a workgroup, the list page `/o/:org/w/:wg/settings/profiles` below its settings
// (ADR-094 section 2, 06-web.md section 8.0): by name, also from Z to A, each with where it is defined, what it reads
// and its operation types, and "Delete" for one the reader may delete.
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import type { ListedProfile } from '../../../core/profiles/profiles';
import '../../../core/i18n/lazy/profiles';
import '../../../core/i18n/lazy/wg-settings';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useListSorts } from '../task/work/sorts';
import { useOrgView } from '../tasks/hooks';
import { wgSettingsPath } from './paths';
import {
  profileAttributes,
  profileKey,
  ProfileMenu,
  type ProfileRights,
  ProfilesFailed,
  useProfiles,
} from './profiles';

const SCOPES = ['builtin', 'org', 'wg'] as const;

interface Entry {
  readonly profile: ListedProfile;
  readonly rights: ProfileRights;
  readonly onDelete: (item: ListedProfile) => void;
}

const entryKey = (entry: Entry): string => profileKey(entry.profile);
const attributesOf = (entry: Entry) => profileAttributes(entry.profile);
const textOf = ({ profile }: Entry): string => [profile.name, ...profile.operations].join(' ');
const matches = (entry: Entry, values: Readonly<Record<string, string>>): boolean =>
  values.scope === '' || values.scope === entry.profile.scope;

function ProfileRow({ item }: RowProps<Entry>) {
  const { t } = useI18n();
  const { profile, rights, onDelete } = item;
  return (
    <div className="flex min-w-0 items-start gap-2">
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <span className="font-semibold [overflow-wrap:anywhere]">{profile.name}</span>
        <span className="text-sm text-gray-600">
          {`${t(`profiles.scope.${profile.scope}`)} · ${t('profiles.reads')}: ${t(`profiles.reads.${profile.reads}`)}`}
        </span>
        <span
          className="block truncate text-sm text-gray-600"
          title={profile.operations.join(', ')}
          data-testid="wg-settings.profile.operations"
        >
          {profile.operations.join(', ')}
        </span>
      </div>
      <ProfileMenu item={profile} rights={rights} onDelete={onDelete} />
    </div>
  );
}

export function ProfilesScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const profiles = useProfiles(org, wg);
  const { list, failed, unread, remove } = profiles;
  const writer = state !== null && userId !== null && state.canWriteWg(userId, wg);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const items = useMemo(
    () => (list?.profiles ?? []).map((profile): Entry => ({ profile, rights: { writer, admin }, onDelete: remove })),
    [list, writer, admin, remove],
  );
  // the hub answers the whole list by name
  const sorts = useListSorts(items, entryKey, {
    given: { label: t('calm.list.sort.name') },
    back: { label: t('calm.list.sort.name.back') },
  });
  const filters = useMemo(
    (): readonly FilterDef[] => [
      {
        key: 'scope',
        label: t('profiles.scope'),
        options: SCOPES.map((scope) => ({ value: scope, label: t(`profiles.scope.${scope}`) })),
      },
    ],
    [t],
  );
  return (
    <FullListPage<Entry>
      listId="wg-settings.profiles"
      title={t('profiles.title')}
      back={{ to: wgSettingsPath(org, wg), label: t('wg-settings.title') }}
      {...((failed !== null || unread !== null) && { intro: <ProfilesFailed profiles={profiles} /> })}
      filters={filters}
      matches={matches}
      items={items}
      getKey={entryKey}
      Row={ProfileRow}
      rowAttributes={attributesOf}
      text={textOf}
      sorts={sorts}
      ready={list !== null}
      empty={
        list === null
          ? unread === null && <p data-testid="wg-settings.profiles.loading">{t('profiles.loading')}</p>
          : null
      }
      testId="wg-settings.profiles.all"
    />
  );
}
