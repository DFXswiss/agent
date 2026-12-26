// The auto-merge switch of a workgroup (ADR-695 section 10 point 1; `core/wg-settings/autoMerge.ts`): whether the
// platform may merge pull requests of the workgroup at all, since when, and the merge account it merges with (decision
// D4: a company account of the organization, offered as the hub lists the company accounts for the workgroup,
// `choices`, as for the default GitHub identity). The admins of the organization switch it and choose the account;
// every other reader sees both without a control. The one place of this view; the agent tool's `wg auto-merge` reads and
// sets the same record.
import { useEffect, useId, useState } from 'react';
import { type CompanyIdentity, usableIn } from '../../../core/github/identities';
import { requestErrorCode } from '../../../core/requests/client';
import { type AutoMergeRelease, loadAutoMerge, setAutoMerge } from '../../../core/wg-settings/autoMerge';
import { useI18n } from '../../i18n';
import { useIdentities, useIdentityText } from '../../settings/sections/github/identities';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/wg-settings';
import '../../../core/i18n/lazy/identities';
import { BUTTON as KIT_BUTTON } from '../members/ActionDialog';
import { CARD_SECTION, CARD_TITLE, FORM_FIELD } from '../../calm/Card';
import { Info, InfoRow } from '../../calm/Info';
import { TimeSentence } from '../../calm/TimeSentence';

const BUTTON = `${KIT_BUTTON} self-start`;
const NONE = '';

export function AutoMergeSection({
  wg,
  orgName,
  admin,
}: {
  readonly wg: string;
  readonly orgName: string | null;
  readonly admin: boolean;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const { state } = useIdentities();
  const text = useIdentityText(orgName);
  const [release, setRelease] = useState<AutoMergeRelease | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    loadAutoMerge(app.tasks, wg).then(
      (found) => live && setRelease(found),
      (caught: unknown) => live && setFailed(requestErrorCode(caught)),
    );
    return () => {
      live = false;
    };
  }, [app, wg]);

  const change = async (enabled: boolean, identityId: string | null) => {
    setBusy(true);
    setFailed(null);
    try {
      setRelease(await setAutoMerge(app.tasks, wg, enabled, identityId));
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };

  const listed = usableIn(state.choices, wg);
  const accounts = state.identities.filter(
    (item): item is CompanyIdentity => item.status === 'company' && listed.includes(item.id),
  );
  const chosen = release === null ? undefined : accounts.find((item) => item.id === release.identityId);
  const account =
    release === null || release.identityId === null
      ? t('wg-settings.auto-merge.account.none')
      : chosen === undefined
        ? t('wg-settings.auto-merge.account.other')
        : text(chosen);
  // only for a switch set at a known time: without one the state says "on" without a time (`on-default`)
  const since = (time: string) => (
    <TimeSentence
      text={(at) => t('wg-settings.auto-merge.on', { since: at })}
      at={Date.parse(time)}
      variant="exact"
      now={app.tasks.now()}
      testId="wg-settings.auto-merge.since"
    />
  );
  return (
    <section className={CARD_SECTION} data-testid="wg-settings.auto-merge" aria-labelledby={`${id}-title`}>
      <InfoRow
        info={
          <Info topic={t('wg-settings.auto-merge.title')} testId="wg-settings.auto-merge.info">
            {t('wg-settings.auto-merge.intro')}
          </Info>
        }
      >
        <h2 id={`${id}-title`} className={CARD_TITLE}>
          {t('wg-settings.auto-merge.title')}
        </h2>
      </InfoRow>
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="wg-settings.auto-merge.failed">
          {error(failed).title}
        </p>
      )}
      {release !== null && (
        <>
          <p data-testid="wg-settings.auto-merge.state" data-enabled={String(release.enabled)}>
            {!release.enabled
              ? t('wg-settings.auto-merge.off')
              : release.setAt === null
                ? t('wg-settings.auto-merge.on-default')
                : since(release.setAt)}
          </p>
          {release.enabled && release.identityId === null && (
            <p className="text-sm text-amber-900" data-testid="wg-settings.auto-merge.no-account">
              {t('wg-settings.auto-merge.no-account')}
            </p>
          )}
          {admin && (
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => void change(!release.enabled, release.identityId)}
              data-testid="wg-settings.auto-merge.toggle"
            >
              {release.enabled ? t('wg-settings.auto-merge.switch-off') : t('wg-settings.auto-merge.switch-on')}
            </button>
          )}
          <InfoRow
            info={
              <Info topic={t('wg-settings.auto-merge.account')} testId="wg-settings.auto-merge.account.info">
                {t('wg-settings.auto-merge.account.hint')}
              </Info>
            }
          >
            {admin ? (
              <label htmlFor={`${id}-account`} className="font-medium">
                {t('wg-settings.auto-merge.account')}
              </label>
            ) : (
              <p className="font-medium">{t('wg-settings.auto-merge.account')}</p>
            )}
          </InfoRow>
          {admin ? (
            <select
              id={`${id}-account`}
              className={FORM_FIELD}
              value={release.identityId ?? NONE}
              disabled={busy}
              onChange={(event) =>
                void change(release.enabled, event.target.value === NONE ? null : event.target.value)
              }
              data-testid="wg-settings.auto-merge.account"
            >
              <option value={NONE}>{t('wg-settings.auto-merge.account.none')}</option>
              {release.identityId !== null && chosen === undefined && (
                <option value={release.identityId}>{t('wg-settings.auto-merge.account.other')}</option>
              )}
              {accounts.map((item) => (
                <option key={item.id} value={item.id}>
                  {text(item)}
                </option>
              ))}
            </select>
          ) : (
            <p data-testid="wg-settings.auto-merge.account.view">{account}</p>
          )}
        </>
      )}
    </section>
  );
}
