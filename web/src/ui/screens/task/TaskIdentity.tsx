// The GitHub identity of a task (ADR-078 section 3, ADR-113): which account acts for it – its chosen identity, or for
// "Automatic" the account that applies (the workgroup's or organization's company account when it is enabled for the
// workgroup, else "the task owner's own account", where released, ADR-636); "another account" when the browser
// cannot name it. A company account comes with the line that it commits and opens the pull requests and names the
// person who gave the instruction as co-author (when that person has an own GitHub account; for text typed into the
// window the task owner, ADR-636); a private organization with the line that every GitHub action uses the task owner's
// released own account; a company account whose newest version a replaced or disconnected agent wrote with the line
// "Not verifiable (author_not_writer)" and its reconnect (ADR-082 section 9.14). Writers of the workgroup may
// "Change" it to "Automatic" or an identity the task may use (ADR-636: the owner is offered their own accounts and the
// enabled company accounts; another writer, whose browser lists only the writer's own records, the enabled company
// accounts; with a chosen identity always "Automatic"; no "Change" when there is nothing to choose) – saved with `PUT /v1/tasks/{task}/github-identity`
// (`409 peer_outdated` names the devices to update, `403 identity_forbidden` is refused by the hub).
import { useState } from 'react';
import {
  automaticIdentity,
  setTaskIdentity,
  usableIdentities,
  type GithubIdentity,
} from '../../../core/github/identities';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { AUTOMATIC, IdentityChoice } from '../../composer/IdentityChoice';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { IdentityName, useIdentities } from '../../settings/sections/github/identities';
import { ChangeFailed } from '../github-accounts/Outdated';
import { useOrgView } from '../tasks/hooks';
import '../../../core/i18n/lazy/identities';

const BUTTON = 'min-h-11 rounded border border-gray-300 px-3 text-sm';

export function TaskIdentity({
  row,
  writer,
  orgName,
}: {
  readonly row: TaskRow;
  readonly writer: boolean;
  readonly orgName: string | null;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  useIdentities();
  const identities = useStore((state) => state.githubIdentities, app.store);
  const { state: log } = useOrgView(row.org_id);
  const isPrivate = log === null || log.private;
  const chosen = row.github_identity ?? null;
  const automatic = automaticIdentity(identities.defaults, identities.enablement, {
    org: row.org_id,
    wg: row.wg_id,
    private: isPrivate,
  });
  const acting = chosen ?? automatic;
  // something to choose: an identity the task may use, or "Automatic" instead of the chosen one
  const choosable =
    chosen !== null ||
    usableIdentities(identities.identities, identities.enablement, row.owner_id, {
      org: row.org_id,
      wg: row.wg_id,
      private: isPrivate,
    }).length > 0;
  const company = acting !== null && isCompany(identities.identities, acting);
  // a replaced or disconnected agent wrote it: the devices refuse it, so the task page says so (ADR-082 section 9.14)
  const refused = acting !== null && isRevokedCompany(identities.identities, acting);
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(chosen ?? AUTOMATIC);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<unknown>(null);
  const save = async () => {
    setBusy(true);
    setFailed(null);
    try {
      await setTaskIdentity(app.tasks, row.task_id, value === AUTOMATIC ? null : value);
      setEditing(false);
    } catch (caught) {
      setFailed(caught);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex flex-col gap-2 text-sm" data-testid="task.identity" data-company={company ? 'true' : 'false'}>
      <p className="flex flex-wrap items-center gap-2">
        <span>{t('identities.task.current')}</span>
        {chosen === null && <span data-testid="task.identity.automatic">{t('identities.task.automatic')}</span>}
        {acting !== null ? (
          <IdentityName id={acting} orgName={orgName} />
        ) : (
          // until the organization's log is known the browser cannot tell which account "Automatic" names
          log !== null && <span data-testid="task.identity.own">{t('identities.task.own')}</span>
        )}
        {writer && !editing && choosable && (
          <button
            type="button"
            className={BUTTON}
            onClick={() => {
              setValue(chosen ?? AUTOMATIC);
              setEditing(true);
            }}
            data-testid="task.identity.change"
          >
            {t('identities.task.change')}
          </button>
        )}
      </p>
      {log !== null && log.private && (
        <p className="text-xs text-gray-600" data-testid="task.identity.private">
          {t('identities.task.private')}
        </p>
      )}
      {company && (
        <p className="text-xs text-gray-600" data-testid="task.identity.company">
          {t('identities.task.company')}
        </p>
      )}
      {refused && (
        <p className="text-sm font-semibold text-red-800" role="alert" data-testid="task.identity.unverifiable">
          {t('identities.company.unverifiable')}
        </p>
      )}
      {editing && (
        <div className="flex flex-wrap items-end gap-2">
          <IdentityChoice
            org={row.org_id}
            wg={row.wg_id}
            orgName={orgName}
            value={value}
            onChange={setValue}
            disabled={busy}
            testId="task.identity.select"
            owner={row.owner_id}
          />
          <button
            type="button"
            className="min-h-11 rounded bg-blue-700 px-3 text-white"
            disabled={busy}
            onClick={() => void save()}
            data-testid="task.identity.save"
          >
            {t('identities.task.save')}
          </button>
          <button
            type="button"
            className={BUTTON}
            disabled={busy}
            onClick={() => setEditing(false)}
            data-testid="task.identity.cancel"
          >
            {t('github.cancel')}
          </button>
        </div>
      )}
      {failed !== null && <ChangeFailed org={row.org_id} error={failed} testId="task.identity.failed" />}
    </div>
  );
}

/** The identity is a company record the browser knows. */
function isCompany(identities: readonly { readonly id: string; readonly status: string }[], id: string): boolean {
  return identities.some((item) => item.id === id && item.status === 'company');
}

/** The identity is a company record whose newest version a replaced or disconnected agent wrote. */
function isRevokedCompany(identities: readonly GithubIdentity[], id: string): boolean {
  return identities.some((item) => item.id === id && item.status === 'company' && item.revokedAuthor === true);
}
