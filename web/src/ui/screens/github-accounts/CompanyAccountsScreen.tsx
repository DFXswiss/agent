// Company GitHub accounts of an organization (ADR-078 sections 1 and 3, key model KM-35, route `/o/:org/github`): the
// organization's accounts by metadata – "Company account of <org> · connected <date>", the login only where this
// browser stored the record – since no browser can open them (they are sealed to the organization's devices), and
// which one is the organization's default. Admins connect a company account (`github.connect` with `org_id` to a
// device of the organization; the final answer's body is sealed and stored by `storeCompanyIdentity`), reconnect one
// (same record, version + 1), remove one (confirmation, `DELETE /v1/github-identities/{id}`), set or clear the
// organization's default (`PUT /v1/github-defaults/org/{org}`; `409 peer_outdated` names the devices to update) and
// choose the workgroups each account is enabled for (ADR-113, `PUT /v1/github-identities/{id}/workgroups`; only there
// can a task choose it, a workgroup make it its default and the organization's default act). Members see the list
// and the enabled workgroups without controls. In a private organization the screen says that every GitHub action
// uses the person's own account and offers no company account. An organization whose log is not verified yet shows
// "being checked". An account whose newest version a revoked agent wrote (ADR-082 section 9.14) says "not verifiable":
// the devices refuse it until an admin connects it again into the same record ("Reconnect"), and it is not offered
// as the default (one that is the default can still be cleared). A company account that holds a GitHub App (ADR-681)
// is named "GitHub App <slug>[bot] of <org>" (`useIdentityText`); it is connected and gets a new key only through the
// agent tool (`github connect --org --app-id`), so admins see that command instead of "Reconnect" (a device flow would
// replace the App with a person's token).
import { useState } from 'react';
import { useParams } from 'react-router-dom';
import {
  type CompanyIdentity,
  companyBody,
  enabledWorkgroups,
  removeIdentity,
  setEnablement,
  setGithubDefault,
  storeCompanyIdentity,
} from '../../../core/github/identities';
import { RequestError, type RequestView } from '../../../core/requests/client';
import { useI18n } from '../../i18n';
import { Dialog } from '../members/Dialog';
import { useAppEnv } from '../../shell/context';
import { ConnectPanel } from '../../settings/sections/github/ConnectPanel';
import { useIdentities, useIdentityText } from '../../settings/sections/github/identities';
import { useReason } from '../../settings/sections/github/reason';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { ChangeFailed } from './Outdated';
import '../../../core/i18n/lazy/identities';

const BUTTON = 'min-h-11 rounded border border-gray-400 px-3 text-sm';

type Open =
  | { readonly kind: 'add' }
  | { readonly kind: 'reconnect'; readonly id: string }
  | { readonly kind: 'remove'; readonly identity: CompanyIdentity }
  | { readonly kind: 'workgroups'; readonly id: string; readonly chosen: readonly string[] }
  | null;

/** The active workgroups of the organization with their names (the ID while no name is known), sorted by name. */
function activeWorkgroups(
  workgroups: ReadonlyMap<string, { readonly id: string; readonly archivedSeq: number | null }>,
  names: ReadonlyMap<string, string>,
): { readonly id: string; readonly name: string }[] {
  return [...workgroups.values()]
    .filter((wg) => wg.archivedSeq === null)
    .map((wg) => ({ id: wg.id, name: names.get(wg.id) ?? wg.id }))
    .sort((a, b) => a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
}

export function CompanyAccountsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const { state: log, userId } = useOrgView(org);
  const directory = useDirectory(org, log !== null);
  const { state, error, reload } = useIdentities();
  const text = useIdentityText(state.knownLogins, directory.orgName);
  const [open, setOpen] = useState<Open>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<unknown>(null);
  if (log === null)
    return (
      <p className="p-4" data-testid="company-github.unverified">
        {t('identities.unverified')}
      </p>
    );
  if (log.private)
    return (
      <main className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4" data-testid="company-github.screen">
        <h1 className="text-xl font-semibold">{t('identities.company.title')}</h1>
        <p data-testid="company-github.private">{t('identities.company.private')}</p>
      </main>
    );
  const admin = userId !== null && log.isAdmin(userId);
  const workgroups = activeWorkgroups(log.workgroups, directory.workgroups);
  const accounts = state.identities.filter(
    (item): item is CompanyIdentity => item.status === 'company' && item.ownerId === org,
  );
  const orgDefault = state.defaults.find((item) => item.scope === 'org' && item.scopeId === org)?.identityId ?? null;
  const done = () => {
    setOpen(null);
    reload();
  };
  const act = async (action: () => Promise<void>) => {
    setBusy(true);
    setFailed(null);
    try {
      await action();
      done();
    } catch (caught) {
      setFailed(caught);
    } finally {
      setBusy(false);
    }
  };
  const complete = (reconnect: string | null) => async (view: RequestView) => {
    const body = companyBody(view);
    if (body === null) throw new RequestError('params_invalid');
    await storeCompanyIdentity(app.tasks, org, body, reconnect);
  };
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-4 p-4" data-testid="company-github.screen">
      <h1 className="text-xl font-semibold">
        {t('identities.company.title')}
        {directory.orgName !== null && <span className="block text-base font-normal">{directory.orgName}</span>}
      </h1>
      <p className="text-sm text-gray-700">{t('identities.company.intro')}</p>
      <p className="text-sm text-gray-700">{t('identities.company.signing-hint')}</p>
      {error !== null && (
        <div className="flex flex-col gap-2">
          <p role="alert" data-testid="company-github.load-failed">
            {t('identities.load-failed', { reason: reason(error) })}
          </p>
          <button type="button" className={`${BUTTON} self-start`} onClick={reload} data-testid="company-github.reload">
            {t('github.retry')}
          </button>
        </div>
      )}
      {state.status === 'unknown' && error === null && (
        <p data-testid="company-github.loading">{t('identities.loading')}</p>
      )}
      {state.status === 'loaded' && accounts.length === 0 && (
        <p data-testid="company-github.empty">{t('identities.company.none')}</p>
      )}
      {accounts.length > 0 && (
        <ul className="flex flex-col gap-2" data-testid="company-github.list">
          {accounts.map((identity) => {
            const isDefault = identity.id === orgDefault;
            const enabled = enabledWorkgroups(state.enablement, identity.id);
            const named = enabled === null ? [] : workgroups.filter((wg) => enabled.includes(wg.id));
            return (
              <li
                key={identity.id}
                className="flex flex-col gap-2 rounded border border-gray-200 p-3"
                data-testid="company-github.item"
                data-identity={identity.id}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="break-all font-medium" data-testid="company-github.label">
                    {text(identity)}
                  </span>
                  {isDefault && (
                    <span
                      className="rounded bg-blue-100 px-2 text-xs text-blue-900"
                      data-testid="company-github.default"
                    >
                      {t('identities.org-default')}
                    </span>
                  )}
                </div>
                {/* a revoked agent wrote it: the devices refuse it until it is connected again (ADR-082 §9.14) */}
                {identity.revokedAuthor === true && (
                  <p className="text-sm font-semibold text-red-800" data-testid="company-github.unverifiable">
                    {t('identities.company.unverifiable')}
                  </p>
                )}
                <p className="text-sm" data-testid="company-github.workgroups">
                  <span>{t('identities.company.workgroups')}: </span>
                  {enabled === null
                    ? t('identities.company.workgroups.all')
                    : named.length === 0
                      ? t('identities.company.workgroups.none')
                      : named.map((wg) => wg.name).join(', ')}
                </p>
                {admin && (
                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      className={BUTTON}
                      disabled={busy}
                      onClick={() =>
                        // only active workgroups: an archived one keeps its row but has no checkbox, and the hub
                        // refuses it in the list
                        setOpen({ kind: 'workgroups', id: identity.id, chosen: named.map((wg) => wg.id) })
                      }
                      data-testid="company-github.workgroups.edit"
                    >
                      {t('identities.company.workgroups.edit')}
                    </button>
                    {/* one that is not verifiable is never made the default; one that is the default can be cleared */}
                    {(isDefault || identity.revokedAuthor !== true) && (
                      <button
                        type="button"
                        className={BUTTON}
                        disabled={busy}
                        onClick={() =>
                          void act(() => setGithubDefault(app.tasks, 'org', org, isDefault ? null : identity.id))
                        }
                        data-testid={isDefault ? 'company-github.clear-default' : 'company-github.make-default'}
                      >
                        {t(isDefault ? 'identities.default.clear' : 'identities.default.set')}
                      </button>
                    )}
                    {/* a GitHub App gets a new key through the agent tool, not through a device flow (ADR-681) */}
                    {identity.app === null && (
                      <button
                        type="button"
                        className={BUTTON}
                        onClick={() => setOpen({ kind: 'reconnect', id: identity.id })}
                        data-testid="company-github.reconnect"
                      >
                        {t('identities.reconnect')}
                      </button>
                    )}
                    <button
                      type="button"
                      className={BUTTON}
                      onClick={() => setOpen({ kind: 'remove', identity })}
                      data-testid="company-github.remove"
                    >
                      {t('identities.remove')}
                    </button>
                  </div>
                )}
                {admin && identity.app !== null && (
                  <p className="break-all text-sm text-gray-700" data-testid="company-github.app-key">
                    {t('identities.company.app.reconnect', { org, appId: identity.app.appId, id: identity.id })}
                  </p>
                )}
                {open?.kind === 'workgroups' && open.id === identity.id && (
                  <fieldset className="flex flex-col gap-1" data-testid="company-github.workgroups.form">
                    <legend className="text-sm font-medium">{t('identities.company.workgroups.edit')}</legend>
                    {workgroups.map((wg) => (
                      <label key={wg.id} className="flex min-h-11 items-center gap-2">
                        <input
                          type="checkbox"
                          checked={open.chosen.includes(wg.id)}
                          onChange={(event) =>
                            setOpen({
                              ...open,
                              chosen: event.target.checked
                                ? [...open.chosen, wg.id]
                                : open.chosen.filter((item) => item !== wg.id),
                            })
                          }
                          data-testid="company-github.workgroups.option"
                          data-wg={wg.id}
                        />
                        <span className="break-all">{wg.name}</span>
                      </label>
                    ))}
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        className="min-h-11 rounded bg-blue-700 px-3 text-white"
                        disabled={busy}
                        onClick={() => void act(() => setEnablement(app.tasks, identity.id, open.chosen))}
                        data-testid="company-github.workgroups.save"
                      >
                        {t('identities.company.workgroups.save')}
                      </button>
                      <button
                        type="button"
                        className={BUTTON}
                        disabled={busy}
                        onClick={() => setOpen(null)}
                        data-testid="company-github.workgroups.cancel"
                      >
                        {t('github.cancel')}
                      </button>
                    </div>
                  </fieldset>
                )}
                {open?.kind === 'reconnect' && open.id === identity.id && (
                  <ConnectPanel
                    title={t('identities.reconnect.title', { label: text(identity) })}
                    options={{ orgId: org }}
                    complete={complete(identity.id)}
                    onConnected={done}
                    onClose={() => setOpen(null)}
                    testId="company-github.reconnect-panel"
                  />
                )}
              </li>
            );
          })}
        </ul>
      )}
      {failed !== null && open?.kind !== 'remove' && (
        <ChangeFailed org={org} error={failed} testId="company-github.failed" />
      )}
      {admin &&
        (open?.kind === 'add' ? (
          <ConnectPanel
            title={t('identities.company.add')}
            options={{ orgId: org }}
            complete={complete(null)}
            onConnected={done}
            onClose={() => setOpen(null)}
            testId="company-github.add-panel"
          />
        ) : (
          <button
            type="button"
            className={`${BUTTON} self-start`}
            onClick={() => setOpen({ kind: 'add' })}
            data-testid="company-github.add"
          >
            {t('identities.company.add')}
          </button>
        ))}
      {open?.kind === 'remove' && (
        <Dialog
          title={t('identities.remove.title', { label: text(open.identity) })}
          testId="company-github.remove.dialog"
          busy={busy}
          onClose={() => setOpen(null)}
        >
          <p>{t('identities.company.remove.body')}</p>
          {failed !== null && <ChangeFailed org={org} error={failed} testId="company-github.remove.failed" />}
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="min-h-11 rounded bg-red-700 px-4 text-white"
              disabled={busy}
              onClick={() => void act(() => removeIdentity(app.tasks, open.identity.id))}
              data-testid="company-github.remove.confirm"
            >
              {t('identities.remove')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => setOpen(null)}
              data-testid="company-github.remove.cancel"
            >
              {t('github.cancel')}
            </button>
          </div>
        </Dialog>
      )}
    </main>
  );
}
