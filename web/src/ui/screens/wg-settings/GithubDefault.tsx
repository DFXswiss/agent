// The default GitHub identity of a workgroup (ADR-078 section 3, ADR-113, `PUT /v1/github-defaults/wg/{wg}`): only
// company accounts of the workgroup's organization that an admin enabled for this workgroup (as the hub lists them for
// the workgroup, `choices`, E-58), chosen by its admins and
// the writers of the workgroup; "none" lets the organization's default apply where it is enabled, else the task
// owner's own account, where released (ADR-636), which the (i) of the heading explains. Readers see the current choice. A `409 peer_outdated` names the
// devices to update. In a private organization there is no choice: a line says that every GitHub action uses the task
// owner's released own account. A company
// account whose newest version a replaced or disconnected agent wrote is not offered; when it is the current default
// it stays shown with "Not verifiable (author_not_writer)", which says that an admin connects it again (ADR-082 section 9.14).
import { useId, useState } from 'react';
import { type CompanyIdentity, loadIdentities, setGithubDefault, usableIn } from '../../../core/github/identities';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useIdentities, useIdentityText } from '../../settings/sections/github/identities';
import { ChangeFailed } from '../github-accounts/Outdated';
import { useOrgView } from '../tasks/hooks';
import '../../../core/i18n/lazy/wg-settings';
import '../../../core/i18n/lazy/identities';
import { CARD_SECTION, CARD_TITLE, FORM_FIELD } from '../../calm/Card';
import { Info, InfoRow } from '../../calm/Info';

const NONE = '';

export function GithubDefault({
  org,
  wg,
  orgName,
  editable,
}: {
  readonly org: string;
  readonly wg: string;
  readonly orgName: string | null;
  readonly editable: boolean;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const { state } = useIdentities();
  const { state: log } = useOrgView(org);
  const text = useIdentityText(orgName);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<unknown>(null);
  // the company accounts the hub lets the workgroup use (`choices`, E-58) - those a default may name
  const listed = usableIn(state.choices, wg);
  const accounts = state.identities.filter(
    (item): item is CompanyIdentity => item.status === 'company' && listed.includes(item.id),
  );
  const current = state.defaults.find((item) => item.scope === 'wg' && item.scopeId === wg)?.identityId ?? NONE;
  // an account a replaced or disconnected agent wrote is not offered; the current default stays shown and says so
  const offered = accounts.filter((item) => item.revokedAuthor !== true || item.id === current);
  const change = async (value: string) => {
    setBusy(true);
    setFailed(null);
    try {
      await setGithubDefault(app.tasks, 'wg', wg, value === NONE ? null : value);
      await loadIdentities(app.tasks);
    } catch (caught) {
      setFailed(caught);
    } finally {
      setBusy(false);
    }
  };
  if (state.status === 'unknown' || log === null) return null;
  const chosen = accounts.find((item) => item.id === current);
  const shown = chosen === undefined ? t('identities.wg-default.none') : text(chosen);
  return (
    <section className={CARD_SECTION} data-testid="wg-settings.github" aria-labelledby={`${id}-title`}>
      <InfoRow
        info={
          !log.private && (
            <Info topic={t('identities.wg-default.title')} testId="wg-settings.github.info">
              {t('identities.wg-default.intro')}
              {t('identities.wg-default.none.about')}
            </Info>
          )
        }
      >
        <h2 id={`${id}-title`} className={CARD_TITLE}>
          {t('identities.wg-default.title')}
        </h2>
      </InfoRow>
      {log.private && (
        <p className="text-sm text-gray-700" data-testid="wg-settings.github.private">
          {t('identities.wg-default.private')}
        </p>
      )}
      {log.private ? null : editable ? (
        <>
          <label htmlFor={id} className="sr-only">
            {t('identities.wg-default.title')}
          </label>
          <select
            id={id}
            className={FORM_FIELD}
            value={current}
            disabled={busy}
            onChange={(event) => void change(event.target.value)}
            data-testid="wg-settings.github.select"
          >
            <option value={NONE}>{t('identities.wg-default.none')}</option>
            {offered.map((item) => (
              <option key={item.id} value={item.id}>
                {text(item)}
              </option>
            ))}
          </select>
        </>
      ) : (
        <p data-testid="wg-settings.github.view">{shown}</p>
      )}
      {!log.private && chosen?.revokedAuthor === true && (
        <p className="text-sm font-semibold text-red-800" role="alert" data-testid="wg-settings.github.unverifiable">
          {t('identities.company.unverifiable')}
        </p>
      )}
      {failed !== null && <ChangeFailed org={org} error={failed} testId="wg-settings.github.failed" />}
    </section>
  );
}
