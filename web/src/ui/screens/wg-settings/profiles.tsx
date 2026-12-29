// The rights profiles of a workgroup as the section of its settings and their list page show them (ADR-094 section 2):
// the hub's list by name, read again after every change, and the row menu that deletes a profile the reader may delete.
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  type AgentProfile,
  deleteProfile,
  type ListedProfile,
  listProfiles,
  type ProfileList,
  saveProfile,
} from '../../../core/profiles/profiles';
import { sendErrorCode } from '../../../core/tasks/send';
import '../../../core/i18n/lazy/profiles';
import { ListFailed } from '../../calm/ReadState';
import { RowMenu } from '../../calm/RowMenu';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

export interface ProfileRights {
  readonly writer: boolean;
  readonly admin: boolean;
}

export const profileKey = (item: ListedProfile): string => `${item.scope} ${item.name}`;
export const profileAttributes = (item: ListedProfile) => ({
  'data-testid': 'wg-settings.profile',
  'data-name': item.name,
  'data-scope': item.scope,
});

/** The profiles usable in the workgroup by name (the first `limit` with the hub's number of them all, or every one),
 *  and the two changes. */
export function useProfiles(org: string, wg: string, limit?: number) {
  const { app } = useAppEnv();
  const [list, setList] = useState<ProfileList | null>(null);
  // why the last change failed, and why the last read did: only a read is tried again
  const [failed, setFailed] = useState<string | null>(null);
  const [unread, setUnread] = useState<string | null>(null);
  // answers can arrive out of order (a slow read, then one after a change): only the newest read's outcome counts
  const latest = useRef(0);
  const reload = useCallback(() => {
    latest.current += 1;
    const read = latest.current;
    listProfiles(app.tasks, wg, limit).then(
      (found) => {
        if (read !== latest.current) return;
        setList(found);
        setUnread(null);
      },
      (caught: unknown) => {
        if (read === latest.current) setUnread(sendErrorCode(caught));
      },
    );
  }, [app, wg, limit]);
  useEffect(reload, [reload]);
  const run = useCallback(
    (work: Promise<void>) => {
      setFailed(null);
      work.then(reload, (caught: unknown) => setFailed(sendErrorCode(caught)));
    },
    [reload],
  );
  const save = useCallback(
    (scope: 'wg' | 'org', profile: AgentProfile) =>
      run(saveProfile(app.tasks, scope, scope === 'wg' ? wg : org, profile)),
    [app, org, wg, run],
  );
  const remove = useCallback(
    (item: ListedProfile) => {
      // a built-in role has no menu
      const scope = item.scope as 'wg' | 'org';
      run(deleteProfile(app.tasks, scope, scope === 'wg' ? wg : org, item.name));
    },
    [app, org, wg, run],
  );
  return { list, failed, unread, reload, save, remove };
}

/** What the section and the list page say of a change that failed and of a read that failed, the latter with "Try
 *  again". */
export function ProfilesFailed({
  profiles,
}: {
  readonly profiles: Pick<ReturnType<typeof useProfiles>, 'failed' | 'unread' | 'reload'>;
}) {
  const { error } = useI18n();
  const { failed, unread, reload } = profiles;
  return (
    <>
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="wg-settings.profiles.error">
          {error(failed).title}
        </p>
      )}
      <ListFailed code={unread} reload={reload} testId="wg-settings.profiles.failed" />
    </>
  );
}

/** The menu of a profile the reader may delete: one of the workgroup (writers) or of the organization (admins). */
export function ProfileMenu(props: {
  readonly item: ListedProfile;
  readonly rights: ProfileRights;
  readonly onDelete: (item: ListedProfile) => void;
}) {
  const { item, rights, onDelete } = props;
  const { t } = useI18n();
  if (!((item.scope === 'wg' && rights.writer) || (item.scope === 'org' && rights.admin))) return null;
  return (
    <RowMenu
      name={item.name}
      items={[
        {
          id: 'delete',
          label: t('profiles.delete'),
          danger: true,
          onSelect: () => onDelete(item),
          testId: 'wg-settings.profile.delete',
        },
      ]}
      testId="wg-settings.profile.menu"
    />
  );
}
