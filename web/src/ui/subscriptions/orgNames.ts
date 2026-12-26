// The names of the organizations a choice offers (the subscription pages, the KAS login, the header's switcher, the
// settings' organization): read once for all of them, so a search reaches every one.
import { useEffect, useMemo } from 'react';
import { orgEntry } from '../../core/store/slices/orgs';
import { adminOrgIds } from '../../core/subscriptions/orgs';
import { PROFILE_KINDS, selectDirectory } from '../../core/tasks/directory';
import { pullOnce } from '../../core/tasks/pull';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';

/** The organizations whose subscriptions the user manages (`adminOrgIds`), as a stable list (a new list of the same
 *  IDs is no new value). */
export function useAdminOrgs(): readonly string[] {
  const { app } = useAppEnv();
  const joined = useStore((state) => adminOrgIds(state).join(','), app.store);
  return useMemo(() => (joined === '' ? [] : joined.split(',')), [joined]);
}

/** Each of `orgs` with its name as the store's directories hold it (`selectDirectory`, '' while it is not known), in
 *  their order, as a stable value - for every one of them, not only the rows shown: the profiles of each are pulled once
 *  when its log is verified, so a search reaches every one. */
export function useOrgNames(orgs: readonly string[]): readonly (readonly [string, string])[] {
  const { app } = useAppEnv();
  const ready = useStore((state) => orgs.filter((org) => orgEntry(state.orgs, org).log !== null).join(','), app.store);
  useEffect(() => {
    for (const org of ready === '' ? [] : ready.split(',')) {
      pullOnce(app.tasks, org, org, { kinds: PROFILE_KINDS }).catch(() => 0);
    }
  }, [app, ready]);
  const joined = useStore(
    (state) => JSON.stringify(orgs.map((org) => [org, selectDirectory(org)(state).orgName ?? ''])),
    app.store,
  );
  return useMemo(() => JSON.parse(joined) as [string, string][], [joined]);
}

/** The name of an organization from its verified log, marked when it is the user's private one. */
export function useOrgLabel(org: string, own: boolean): string {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  // never an ID as visible text (ADR-796 C9): an organization without a verified name yet is named by its kind
  const name = useDirectory(org, verified).orgName ?? t('orgs.unnamed');
  return own ? `${name} (${t('orgs.private')})` : name;
}
