// Settings section "Confirmations" (ADR-1750 gap G1, feature `step_confirmation`): the open requests of the user's
// agents - a local agent or the hosted orchestrator - on a step of the person, each with the agent, the step in words,
// its target, the decisive fields of its body (what is decided, for example whether a held message is allowed) and
// when it expires; the person confirms one with the passkey (a fresh assertion, as before a further passkey) or
// declines it. An act on GitHub (ADR-3726) shows whole - what, where, the head, the base and every condition passed
// over -, and the confirmation seals and signs it here, because an agent never signs for the person. A calm card
// (06-web.md section 12.3c): there are rarely more than one or two, and none shows one quiet line. It reads again while
// it is open, so a request an agent just made appears without a reload.
import '../../../../core/i18n/lazy/confirmations';
import { useCallback, useEffect, useState } from 'react';
import { CeremonyCancelled } from '../../../../core/account/ceremony';
import {
  FIELD_WORDS,
  STEP_CONFIRMATION,
  type StepConfirmation,
  type StepField,
  confirmStep,
  declineStep,
  loadConfirmations,
  stepWords,
} from '../../../../core/account/stepConfirmations';
import { sealAct } from '../../../../core/personacts/acts';
import { loadAgents } from '../../../../core/agents/list';
import { exactTime } from '../../../../core/calm/time';
import { CARD_BODY } from '../../../calm/Card';
import { Info } from '../../../calm/Info';
import { NameWithId } from '../../../calm/NameWithId';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { knownPersonName } from '../../../names/names';
import { AskedActView } from '../../../personacts/AskedActView';
import { reasonText } from '../../../personacts/words';
import { useDirectory, useOrgView } from '../../../screens/tasks/hooks';
import { SectionHead } from '../../SectionHead';
import { useAppEnv } from '../../../shell/context';
import { errorCode } from '../../../shell/errors';

const REFRESH_MS = 5_000;
const BUTTON =
  'min-h-11 rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 hover:bg-gray-50 disabled:opacity-60';
const PRIMARY = 'min-h-11 rounded-lg bg-blue-700 px-4 text-sm font-medium text-white disabled:opacity-60';

/** The organization a request names in its target. */
const orgOf = (target: string) => /^\/v1\/orgs\/([^/?]+)\//.exec(target)?.[1] ?? '';

/** The account a request makes an admin: its name in that organization when one is known, and always its ID in full,
 *  because a name may be given by somebody else and the person confirms exactly this account. */
function Account({ org, id }: { readonly org: string; readonly id: string }) {
  const { t } = useI18n();
  const directory = useDirectory(org, useOrgView(org).state !== null);
  const name = knownPersonName(t, directory, id);
  return <>{name === undefined ? id : `${name} · ${id}`}</>;
}

export function ConfirmationsSection() {
  const { app, credentials } = useAppEnv();
  const { t, error, locale } = useI18n();
  const [rows, setRows] = useState<readonly StepConfirmation[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const request = useCallback(
    (method: string, target: string, options?: { body: unknown }) => app.client.request(method, target, options),
    [app],
  );
  const load = useCallback(() => {
    loadConfirmations(request).then(setRows, (caught: unknown) => setNotice(error(errorCode(caught)).title));
  }, [request, error]);
  useEffect(load, [load]);
  useFreshReload(app.store, load, REFRESH_MS);
  // the agent by its name, as the section "Connected agents" names it (its list is read once when nobody read it yet)
  const agents = useStore((state) => state.agents, app.store);
  useEffect(() => {
    if (app.store.getState().agents.status === 'idle') void loadAgents(app.tasks);
  }, [app]);
  const agentName = (row: StepConfirmation) =>
    agents.entries?.find((entry) => entry.agentId === row.agentId)?.label?.name ?? t('confirmations.agent-unknown');
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const words = (row: StepConfirmation) => {
    const key = stepWords(row);
    return key === undefined ? `${row.method} ${row.route}` : t(`confirmations.step.${key}`);
  };
  const fieldName = (name: string) => (FIELD_WORDS.has(name) ? t(`confirmations.field.${name}`) : name);
  const fieldValue = (value: StepField) => {
    if (value === true) return t('confirmations.value.yes');
    if (value === false) return t('confirmations.value.no');
    return value === null ? t('confirmations.value.empty') : String(value);
  };

  const act = async (row: StepConfirmation, confirm: boolean) => {
    setBusy(row.id);
    setNotice(null);
    try {
      if (confirm) {
        const place = { org: orgOf(row.target) };
        const sealed = row.act === null ? null : await sealAct(app.tasks, place, row.act.order, row.act);
        if (row.act !== null && sealed === null) {
          setNotice(reasonText(t, 'no_device'));
          setBusy(null);
          return;
        }
        await confirmStep(request, credentials, row.id, sealed);
      } else await declineStep(request, row.id);
      setNotice(confirm ? t('confirmations.confirmed') : t('confirmations.declined'));
    } catch (caught) {
      setNotice(caught instanceof CeremonyCancelled ? t('confirmations.cancelled') : error(errorCode(caught)).title);
    }
    setBusy(null);
    load();
  };

  return (
    <>
      <SectionHead
        id="confirmations"
        title={t('confirmations.title')}
        info={
          <Info topic={t('confirmations.title')} testId="confirmations.info">
            {t('confirmations.explain')}
          </Info>
        }
      />
      <div className={CARD_BODY} data-testid="confirmations.section">
        {rows !== null && rows.length === 0 && (
          <p className="text-sm text-gray-500" data-testid="confirmations.none">
            {t('confirmations.none')}
          </p>
        )}
        {rows?.map((row) => (
          <div
            key={row.id}
            className="flex min-w-0 flex-col gap-2 rounded-lg border border-gray-200 p-4"
            data-testid="confirmations.item"
            data-confirmation={row.id}
          >
            <p className="text-sm font-medium text-gray-900">{words(row)}</p>
            <p className="flex min-w-0 flex-wrap items-center gap-x-1 text-xs text-gray-700">
              <NameWithId name={agentName(row)} id={row.agentId} testId="confirmations.agent">
                {t('confirmations.agent', { agent: agentName(row) })}
              </NameWithId>
              <span className="break-all">· {row.target}</span>
            </p>
            {row.act !== null && <AskedActView asked={row.act} />}
            {row.fields.length > 0 && (
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm" data-testid="confirmations.fields">
                {row.fields.map(([name, value]) => (
                  <div key={name} className="contents" data-field={name}>
                    <dt className="text-gray-700">{fieldName(name)}</dt>
                    <dd className="break-all font-medium text-gray-900">
                      {name === 'account' && typeof value === 'string' ? (
                        <Account org={orgOf(row.target)} id={value} />
                      ) : (
                        fieldValue(value)
                      )}
                    </dd>
                  </div>
                ))}
              </dl>
            )}
            <p className="text-xs text-gray-500">
              {t('confirmations.expires', { time: exactTime(row.expiresAt, { locale, timeZone }) })}
            </p>
            <div className="flex flex-wrap gap-4">
              <button
                type="button"
                className={PRIMARY}
                onClick={() => void act(row, true)}
                disabled={busy !== null}
                data-testid="confirmations.confirm"
              >
                {t('confirmations.confirm')}
              </button>
              <button
                type="button"
                className={BUTTON}
                onClick={() => void act(row, false)}
                disabled={busy !== null}
                data-testid="confirmations.decline"
              >
                {t('confirmations.decline')}
              </button>
            </div>
          </div>
        ))}
        {notice !== null && (
          <p role="status" className="text-sm text-gray-700" data-testid="confirmations.notice">
            {notice}
          </p>
        )}
      </div>
    </>
  );
}

export const section: SettingsSection = {
  id: 'confirmations',
  page: 'account',
  order: 13,
  titleKey: 'confirmations.title',
  feature: STEP_CONFIRMATION,
  ownHead: true,
  Component: ConfirmationsSection,
};
