// The organization a settings section of the active org works on (KOR-68): its name, and a choice in place when the
// user is a member of several. Choosing one makes it the active org (its live channel runs) and the last one used on
// this browser; on a page of an organization (`/o/:org/billing`, ADR-642) it also opens that page of the chosen one.
// Without any org the line says so instead of waiting for one.
import { useEffect, useId } from 'react';
import { matchPath, useLocation, useNavigate } from 'react-router-dom';
import { meOrgs } from '../../core/account/session';
import { orgEntry } from '../../core/store/slices/orgs';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { PickerSelect } from '../lists/PickerSelect';
import { useOrgNames } from '../subscriptions/orgNames';

export function ActiveOrg({ testId }: { readonly testId: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const profile = useStore((state) => state.me.profile, app.store);
  const active = useStore((state) => state.session.activeOrg, app.store);
  const orgs = meOrgs(profile);
  const names = new Map(useOrgNames(orgs.map((org) => org.org_id)));
  const missing = orgs.filter((org) => orgEntry(app.store.getState().orgs, org.org_id).log === null);
  const unread = missing.map((org) => org.org_id).join(' ');
  useEffect(() => {
    // the names come from the verified logs; a page opened directly has not read them yet
    for (const org of unread.split(' ').filter(Boolean)) app.tasks.refreshLog(org).catch(() => false);
  }, [app, unread]);
  if (orgs.length === 0)
    return (
      <p className="text-sm text-gray-600" data-testid={`${testId}.none`}>
        {t('settings.no-org')}
      </p>
    );
  const choose = (org: string) => {
    app.activate(org);
    app.rememberOrg(org);
    // on a page of an organization (`/o/:org/billing`, ADR-642) the address names the chosen one
    const page = matchPath('/o/:org/*', pathname);
    if (page !== null) navigate(`/o/${encodeURIComponent(org)}/${page.params['*']!}`);
  };
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid={testId}>
      <label htmlFor={id} className="font-medium">
        {t('settings.org.label')}
      </label>
      <PickerSelect
        id={id}
        className="min-h-11 rounded border border-gray-300 px-2"
        options={[
          ...(active === null ? [{ value: '', label: t('settings.org.choose') }] : []),
          ...orgs.map((org) => {
            const name = names.get(org.org_id) || t('orgs.unnamed');
            return { value: org.org_id, label: org.private ? `${name} (${t('orgs.private')})` : name };
          }),
        ]}
        value={active ?? ''}
        onChange={choose}
        testId={`${testId}.select`}
        overlay
      />
    </div>
  );
}
