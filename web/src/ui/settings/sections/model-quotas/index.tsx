// Settings section "Model access and quotas" of the active organization (ADR-081 section 6, `GET
// /v1/orgs/{org}/quotas`), on the page "Model access" of the category "AI subscriptions" (ADR-642): first the link to
// the overview of the user's subscriptions (the own one included; until ADR-642 this section repeated the card "My
// subscriptions" and the own subscription's windows), the last observed limit of the own subscription of each provider
// (shown here only), then whether the organization may use the operator's pool - the permission alone: it says nothing of the
// subscriptions released, through the pool or for the organization itself, which are rows of that list - and whether
// DFX access over OpenRouter is available. Read when the organization changes, on "Reload" and again while the page is
// open (`useFreshReload`). The organization is named and can be chosen in place (`ActiveOrg`, KOR-68).
import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { type Limited, loadOrgQuotas, type OrgQuotas } from '../../../../core/credentials/orgQuotas';
import { requestErrorCode } from '../../../../core/requests/client';
import { providerName } from '../../../../core/subscriptions/subscriptions';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { REFRESH_MS as SUBSCRIPTIONS_REFRESH_MS } from '../../../subscriptions/useSubscriptions';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { ActiveOrg } from '../../ActiveOrg';
import { useReason } from '../github/reason';
import { useClock } from './summary';
import '../../../../core/i18n/lazy/model';

function LimitLine({ limited, testId }: { readonly limited: Limited; readonly testId: string }) {
  const { t } = useI18n();
  const clock = useClock();
  return (
    <span className="text-sm text-gray-600" data-testid={testId}>
      {limited.until === null
        ? t('model.org.limited', { time: clock(limited.at) })
        : t('model.org.limited.until', { time: clock(limited.at), until: clock(limited.until) })}
    </span>
  );
}

function Details({ quotas }: { readonly quotas: OrgQuotas }) {
  const { t } = useI18n();
  const { own, operator } = quotas;
  return (
    <>
      {/* every subscription of the user with what is left, the own one included, is on the list of the category
          "AI subscriptions" only (rule E-61, ADR-796 section 13): here a link to it, never a second rendering */}
      <Link
        to="/subscriptions/all"
        className="flex min-h-11 items-center self-start underline"
        data-testid="model-quotas.subscriptions"
      >
        {t('shell.link.subscriptions')}
      </Link>
      {/* the last observed limit of the own subscription of each provider is shown here only (the list shows its
          windows) */}
      {own.map(({ provider, limited }) => {
        if (limited === null) return null;
        // an older hub names one own subscription without its provider
        const id = provider === null ? 'model-quotas.own' : `model-quotas.own.${provider}`;
        return (
          <section key={id} className="flex flex-col gap-1" data-testid={id}>
            <h3 className="font-semibold">
              {provider === null
                ? t('model.org.own')
                : t('model.org.own.provider', { provider: providerName(provider) })}
            </h3>
            <LimitLine limited={limited} testId={`${id}.limited`} />
          </section>
        );
      })}
      <section className="flex flex-col gap-1" data-testid="model-quotas.operator">
        <h3 className="font-semibold">{t('model.org.operator')}</h3>
        <p
          className="text-sm text-gray-600"
          data-testid={`model-quotas.operator.${operator.granted ? '' : 'not-'}granted`}
        >
          {t(operator.granted ? 'model.org.operator.granted' : 'model.org.operator.not-granted')}
        </p>
      </section>
      <p data-testid="model-quotas.platform" data-available={quotas.platformAvailable ? 'yes' : 'no'}>
        {t(quotas.platformAvailable ? 'model.org.platform.available' : 'model.org.platform.unavailable')}
      </p>
    </>
  );
}

export function ModelQuotasSection() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const org = useStore((state) => state.session.activeOrg, app.store);
  // the answer belongs to its org: after a change of the org the earlier one is not shown
  const [answer, setQuotas] = useState<{ org: string; value: OrgQuotas } | null>(null);
  const quotas = answer !== null && answer.org === org ? answer.value : null;
  const [loadError, setLoadError] = useState<string | null>(null);
  const load = useCallback(() => {
    if (org === null) return;
    loadOrgQuotas(app.tasks, org).then(
      (value) => {
        setQuotas({ org, value });
        setLoadError(null);
      },
      // a failed read shows its failure, never the quotas of an earlier read as if they were current
      (error: unknown) => {
        setQuotas(null);
        setLoadError(requestErrorCode(error));
      },
    );
  }, [app, org]);
  useEffect(load, [load]);
  const reload = () => {
    setLoadError(null);
    load();
  };
  // quotas change with every reading of a device: read again while the page is open, as often as the subscription list
  // reads its readings (owner rule 2026-12-10)
  useFreshReload(app.store, load, SUBSCRIPTIONS_REFRESH_MS);
  return (
    <div className="flex flex-col gap-4" data-testid="model-quotas.section">
      <ActiveOrg testId="model-quotas.org" />
      {loadError !== null && (
        <p role="alert" data-testid="model-quotas.load-failed" data-code={loadError}>
          {t('model.org.load-failed', { reason: reason(loadError) })}
        </p>
      )}
      {org !== null && loadError === null && quotas === null && (
        <p data-testid="model-quotas.loading">{t('model.org.loading')}</p>
      )}
      {quotas !== null && <Details quotas={quotas} />}
      <button
        type="button"
        className="min-h-11 self-start rounded border border-gray-400 px-4"
        onClick={reload}
        data-testid="model-quotas.reload"
      >
        {t('model.org.reload')}
      </button>
    </div>
  );
}

export const section: SettingsSection = {
  id: 'model-quotas',
  page: 'access',
  order: 65,
  titleKey: 'model.org.title',
  Component: ModelQuotasSection,
};
