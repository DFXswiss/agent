// The GitHub identity of a task (ADR-078 section 3, ADR-113): which account acts for it – its chosen identity, or for
// "Automatic" the account that applies as the hub names it (`choices`, E-58: the workgroup's or organization's company
// account when it is enabled for the workgroup, else "the own account of the task owner", ADR-628); "another account"
// when the browser
// cannot name it. It is a part of the card "Agent" (the DFX Work design): its title "GitHub account", the account and
// "Change". Behind the (i) beside the title a company account says that it commits and opens the pull requests and names
// the person who gave the instruction as co-author (when that person has an own GitHub account); a private organization
// that every GitHub action uses the task owner's own account; a company account whose newest version a replaced or disconnected agent wrote with the
// line "Not verifiable (author_not_writer)" and its reconnect (ADR-082 section 9.14). Writers of the workgroup may "Change" it – the identities the task may use or
// "Automatic" – saved with `PUT /v1/tasks/{task}/github-identity` (`409 peer_outdated` names the devices to update,
// `403 identity_forbidden` is refused by the hub).
import '../../../core/i18n/lazy/github';
import { useId, useState } from 'react';
import { automaticIdentity, setTaskIdentity, type GithubIdentity } from '../../../core/github/identities';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { Info } from '../../calm/Info';
import { AUTOMATIC, IdentityChoice } from '../../composer/IdentityChoice';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { IdentityName, useIdentities } from '../../settings/sections/github/identities';
import { ChangeFailed } from '../github-accounts/Outdated';
import { useOrgView } from '../tasks/hooks';
import '../../../core/i18n/lazy/identities';
import { BUTTON, FACT_VALUE, PART, PART_HEAD, PART_TITLE, PRIMARY, QUIET, TOOLS } from './look';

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
  const heading = useId();
  useIdentities();
  const identities = useStore((state) => state.githubIdentities, app.store);
  const { state: log } = useOrgView(row.org_id);
  const isPrivate = log === null || log.private;
  const chosen = row.github_identity ?? null;
  const automatic = automaticIdentity(identities.choices, { wg: row.wg_id, private: isPrivate });
  const acting = chosen ?? automatic;
  const company = acting !== null && isCompany(identities.identities, acting);
  // a replaced or disconnected agent wrote it: the devices refuse it, so the task page says so (ADR-082 section 9.14)
  const refused = acting !== null && isRevokedCompany(identities.identities, acting);
  const start = chosen ?? AUTOMATIC;
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(start);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<unknown>(null);
  const save = async () => {
    // an unchanged choice is not sent again: a stored choice the viewer cannot offer (the owner's own account, or
    // another person's account the task may no longer use, ADR-628) stays until a writer picks another one
    if (value === start) {
      setFailed(null);
      setEditing(false);
      return;
    }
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
  // what a private organization or a company account means stands behind the (i) of the title, never in a sentence below
  // the value; while the account is changed the choice itself says it
  const meaning =
    log !== null && log.private ? t('identities.task.private') : company ? t('identities.task.company') : null;
  return (
    <section
      className={PART}
      aria-labelledby={heading}
      data-testid="task.identity"
      data-company={company ? 'true' : 'false'}
      data-private={log !== null && log.private ? 'true' : 'false'}
    >
      <div className={PART_HEAD}>
        <h3 id={heading} className={PART_TITLE}>
          {t('identities.task.current')}
        </h3>
        {meaning !== null && !editing && (
          <Info topic={t('identities.task.current')} testId="task.identity.info">
            {meaning}
          </Info>
        )}
        {writer && !editing && (
          <div className={TOOLS}>
            <button
              type="button"
              className={QUIET}
              onClick={() => {
                setValue(start);
                setEditing(true);
              }}
              data-testid="task.identity.change"
            >
              {t('identities.task.change')}
            </button>
          </div>
        )}
      </div>
      <p className={`${FACT_VALUE} flex flex-wrap items-center gap-x-2`} data-testid="task.identity.value">
        {chosen === null && <span data-testid="task.identity.automatic">{t('identities.task.automatic')}</span>}
        {acting !== null ? (
          <IdentityName id={acting} orgName={orgName} />
        ) : (
          // until the organization's log is known the browser cannot tell which account "Automatic" names
          log !== null && <span data-testid="task.identity.own">{t('identities.task.own')}</span>
        )}
      </p>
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
            ownerId={row.owner_id}
            always={chosen !== null}
          />
          <button
            type="button"
            className={PRIMARY}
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
    </section>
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
