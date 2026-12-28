// Whether the hub leads the pull requests of a workgroup (owner order of 2026-12-28, `core/wg-settings/hubLeads.ts`):
// the setting as the hub holds it, since when it was set, and for the admins of the organization the button that
// switches it; every other reader sees the state without a control. Never set (`set_at` null) reads off without a time.
// The one place of this view, beside the auto-merge switch.
import { useEffect, useId, useState } from 'react';
import { requestErrorCode } from '../../../core/requests/client';
import { type HubLeads, loadHubLeads, setHubLeads } from '../../../core/wg-settings/hubLeads';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/wg-settings';
import { BUTTON as KIT_BUTTON } from '../members/ActionDialog';
import { CARD_SECTION, CARD_TITLE } from '../../calm/Card';
import { Info, InfoRow } from '../../calm/Info';
import { TimeSentence } from '../../calm/TimeSentence';

const BUTTON = `${KIT_BUTTON} self-start`;

export function HubLeadsSection({ wg, admin }: { readonly wg: string; readonly admin: boolean }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const [setting, setSetting] = useState<HubLeads | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    loadHubLeads(app.tasks, wg).then(
      (found) => live && setSetting(found),
      (caught: unknown) => live && setFailed(requestErrorCode(caught)),
    );
    return () => {
      live = false;
    };
  }, [app, wg]);

  const change = async (enabled: boolean) => {
    setBusy(true);
    setFailed(null);
    try {
      setSetting(await setHubLeads(app.tasks, wg, enabled));
    } catch (caught) {
      setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };

  // a setting set at a known time names it; one never set (`set_at` null) reads without a time
  const state = (current: HubLeads) => {
    if (current.setAt === null) {
      return current.enabled ? t('wg-settings.hub-leads.on-untimed') : t('wg-settings.hub-leads.off-default');
    }
    return (
      <TimeSentence
        text={(at) =>
          current.enabled ? t('wg-settings.hub-leads.on', { since: at }) : t('wg-settings.hub-leads.off', { since: at })
        }
        at={Date.parse(current.setAt)}
        variant="exact"
        now={app.tasks.now()}
        testId="wg-settings.hub-leads.since"
      />
    );
  };
  return (
    <section className={CARD_SECTION} data-testid="wg-settings.hub-leads" aria-labelledby={`${id}-title`}>
      <InfoRow
        info={
          <Info topic={t('wg-settings.hub-leads.title')} testId="wg-settings.hub-leads.info">
            {t('wg-settings.hub-leads.intro')}
          </Info>
        }
      >
        <h2 id={`${id}-title`} className={CARD_TITLE}>
          {t('wg-settings.hub-leads.title')}
        </h2>
      </InfoRow>
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="wg-settings.hub-leads.failed">
          {error(failed).title}
        </p>
      )}
      {setting === null && failed === null && (
        <p data-testid="wg-settings.hub-leads.loading">{t('wg-settings.hub-leads.loading')}</p>
      )}
      {setting !== null && (
        <>
          <p data-testid="wg-settings.hub-leads.state" data-enabled={String(setting.enabled)}>
            {state(setting)}
          </p>
          {admin && (
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => void change(!setting.enabled)}
              data-testid="wg-settings.hub-leads.toggle"
            >
              {setting.enabled ? t('wg-settings.hub-leads.switch-off') : t('wg-settings.hub-leads.switch-on')}
            </button>
          )}
        </>
      )}
    </section>
  );
}
