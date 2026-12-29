// Shared parts of the GitHub identity views (ADR-078, 06-web.md section 8.1): `useIdentities` loads the user's
// identities whenever a view that shows them opens and after a change made here (the `githubIdentities` slice,
// `core/github/identities.ts`) and offers a reload;
// `useIdentityText` names an identity – an own account by its login (and display name), a company account that holds a
// GitHub App as "GitHub App <slug>[bot] of <org> · connected <date>" (ADR-681), any other company account as "Company
// account of <org> · connected <date>" (company records are sealed to the organization's devices, KM-35) – and
// `IdentityName` renders the name of an identity of a task (an App by its bot login). Texts from GitHub (login, name)
// are rendered as text only.
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  botLogin,
  type GithubIdentity,
  identityName,
  type ListedIdentity,
  loadIdentities,
} from '../../../../core/github/identities';
import type { GithubIdentitiesState } from '../../../../core/store/slices/githubIdentities';
import { requestErrorCode } from '../../../../core/requests/client';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import '../../../../core/i18n/lazy/identities';

export interface IdentitiesView {
  readonly state: GithubIdentitiesState;
  /** The code of the last failed load, null otherwise. */
  readonly error: string | null;
  readonly reload: () => void;
}

/** Every identity of the user, for the choices and names of tasks (a list of accounts reads pages: `own.tsx`,
 * `screens/github-accounts/company.tsx`), loaded again whenever a view that shows them opens (another member or admin
 * may have changed them meanwhile; there is no live frame for identity records) and after a change made here. */
export function useIdentities(): IdentitiesView {
  const { app } = useAppEnv();
  const state = useStore((current) => current.githubIdentities, app.store);
  const [error, setError] = useState<string | null>(null);
  // a load may end after the view closed: its outcome then sets no state of the closed view
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const reload = useCallback(() => {
    void loadIdentities(app.tasks)
      .then(() => null, requestErrorCode)
      .then((code) => {
        if (live.current) setError(code);
      });
  }, [app]);
  useEffect(reload, [reload, state.changes]);
  return { state, error, reload };
}

/** The accounts a list page reads at once: more than the 20 one owner may have (`agent_hub.credentials.records`), so
 * the search and the order cover them all. */
export const ACCOUNTS_PAGE = 25;

/** The key of a row of a page of identities (`readIdentityPage`) and of a row shown for one. */
export const identityKey = ({ identity }: Pick<ListedIdentity, 'identity'>): string => identity.id;

/** The date of a time in the active locale. */
export function useDate(): (at: string) => string {
  const { locale } = useI18n();
  return (at) => new Intl.DateTimeFormat(locale, { dateStyle: 'medium' }).format(Date.parse(at));
}

/** The text of an identity (module comment); `orgName` names the organization of a company account. */
export function useIdentityText(orgName: string | null): (identity: GithubIdentity) => string {
  const { t } = useI18n();
  const date = useDate();
  return (identity) => {
    if (identity.status === 'verified') {
      const { login, name } = identity.account;
      return name === null ? login : t('identities.named', { login, name });
    }
    if (identity.status === 'unverifiable') return t('identities.unverifiable', { code: identity.code });
    const org = orgName ?? t('identities.org.unknown');
    if (identity.app !== null)
      return t('identities.company.app', { login: botLogin(identity.app), org, date: date(identity.createdAt) });
    return t('identities.company', { org, date: date(identity.createdAt) });
  };
}

/** The name of identity `id` in a task of an organization named `orgName` ("another account" when not readable). */
export function IdentityName({ id, orgName }: { readonly id: string; readonly orgName: string | null }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const state = useStore((current) => current.githubIdentities, app.store);
  const name = identityName(state.identities, id);
  const org = orgName ?? t('identities.org.unknown');
  let text: string;
  if (name.kind === 'login') text = name.login;
  else if (name.kind === 'company' && name.login !== null)
    text = t('identities.as-company.login', { org, login: name.login });
  else if (name.kind === 'company') text = t('identities.as-company', { org });
  else text = t('identities.other');
  return (
    <span data-testid="identities.name" data-kind={name.kind}>
      {text}
    </span>
  );
}
