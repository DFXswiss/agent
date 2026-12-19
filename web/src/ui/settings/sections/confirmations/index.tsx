// Settings section "Confirmations" (ADR-1750 gap G1, feature `step_confirmation`): the open requests of the user's
// agents - a local agent or the hosted orchestrator - on a step of the person, each with the agent, the step in words,
// its target and when it expires; the person confirms one with the passkey (a fresh assertion, as before a further
// passkey) or declines it. A calm card (06-web.md section 12.3c): there are rarely more than one or two, and none shows
// one quiet line. It reads again while it is open, so a request an agent just made appears without a reload.
import { useCallback, useEffect, useState } from 'react';
import { CeremonyCancelled } from '../../../../core/account/ceremony';
import {
  STEP_CONFIRMATION,
  STEP_WORDS,
  type StepConfirmation,
  confirmStep,
  declineStep,
  loadConfirmations,
} from '../../../../core/account/stepConfirmations';
import { exactTime } from '../../../../core/calm/time';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { errorCode } from '../../../shell/errors';

const REFRESH_MS = 5_000;
const BUTTON =
  'min-h-11 rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 hover:bg-gray-50 disabled:opacity-60';
const PRIMARY = 'min-h-11 rounded-lg bg-blue-700 px-4 text-sm font-medium text-white disabled:opacity-60';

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
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const words = (row: StepConfirmation) => {
    const key = STEP_WORDS[`${row.method} ${row.route}`];
    return key === undefined ? `${row.method} ${row.route}` : t(`confirmations.step.${key}`);
  };

  const act = async (row: StepConfirmation, confirm: boolean) => {
    setBusy(row.id);
    setNotice(null);
    try {
      if (confirm) await confirmStep(request, credentials, row.id);
      else await declineStep(request, row.id);
      setNotice(confirm ? t('confirmations.confirmed') : t('confirmations.declined'));
    } catch (caught) {
      setNotice(caught instanceof CeremonyCancelled ? t('confirmations.cancelled') : error(errorCode(caught)).title);
    }
    setBusy(null);
    load();
  };

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="confirmations.section">
      <p className="text-sm text-gray-700">{t('confirmations.explain')}</p>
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
          <p className="break-all text-xs text-gray-700">
            {t('confirmations.agent', { agent: row.agentId })} · {row.target}
          </p>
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
  );
}

export const section: SettingsSection = {
  id: 'confirmations',
  page: 'account',
  order: 13,
  titleKey: 'confirmations.title',
  feature: STEP_CONFIRMATION,
  Component: ConfirmationsSection,
};
