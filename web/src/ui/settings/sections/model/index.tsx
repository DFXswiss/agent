// Settings section "Model access" (06-web.md section 8.2, ADR-010): the preference (automatic, Claude subscription,
// Anthropic API key, DFX platform) and the model, saved in the user's settings (`PUT /v1/me/settings`). The models come
// only from the hub's configuration (`GET /v1/config`, `models` per access kind; `core/credentials/model.ts`); a model
// the new preference does not allow falls back to the default. The platform is available only on DFX devices.
// The model stands in two rows (ADR-1032), "Main agent" and directly under it "Subagents": the model of the child
// sessions a main agent starts without naming one, from the same list, with "Like the main agent" first (the default);
// saved with the same button, and named in the request only when the person changed it.
// Below, the two fallback settings of ADR-081 section 1, saved with the same button: "Use DFX access when my own
// subscription is used up" (default off) and "… when the operator's subscriptions are used up" (default on); a hub of
// an older release has none, then they are not shown.
import { type FormEvent, useState } from 'react';
import {
  ACCESS_KINDS,
  type AccessPreference,
  type FallbackSettings,
  modelChoices,
  type ModelSettings,
  modelSettings,
  platformDefault,
  saveModelSettings,
} from '../../../../core/credentials/model';
import { requestErrorCode } from '../../../../core/requests/client';
import { Info, InfoRow } from '../../../calm/Info';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import '../../../../core/i18n/lazy/model';

const DEFAULT = '';

/** What each access preference means, behind the (i) of the choice. */
const ACCESS_HINT: Readonly<Record<AccessPreference, string>> = {
  auto: 'model.access.auto.hint',
  subscription: 'model.access.subscription.hint',
  api_key: 'model.access.api_key.hint',
  platform: 'model.access.platform.hint',
};

type Status = 'idle' | 'saving' | 'saved' | { readonly code: string };

/** The models the preference offers, as the options of both model rows (main agent and subagents, ADR-1032). */
function ModelOptions({ choices }: { readonly choices: readonly string[] }) {
  return choices.map((id) => (
    <option key={id} value={id}>
      {id}
    </option>
  ));
}

export function ModelSection() {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const reason = useReason();
  const config = useStore((state) => state.config.config, app.store);
  const [settings, setSettings] = useState(() => modelSettings(app.store));
  const [status, setStatus] = useState<Status>('idle');
  const choices = modelChoices(config, settings.access);
  const fallback = platformDefault(config);
  const changeFallback = (change: Partial<FallbackSettings>) => {
    setStatus('idle');
    setSettings({ ...settings, fallback: { ...settings.fallback!, ...change } });
  };
  const { subagentModelId: subagents = null, ...others } = settings;
  // the settings with the subagents' model, none for "like the main agent"
  const withSubagents = (base: typeof others, model: string | null): ModelSettings =>
    model === null ? base : { ...base, subagentModelId: model };
  const changeAccess = (access: AccessPreference) => {
    const offered = modelChoices(config, access);
    // a model the new preference does not allow falls back to the default, for the main agent and for the subagents
    const kept = (model: string | null) => (model !== null && offered.includes(model) ? model : null);
    setStatus('idle');
    setSettings(withSubagents({ ...others, access, modelId: kept(settings.modelId) }, kept(subagents)));
  };
  const save = async (event: FormEvent) => {
    event.preventDefault();
    setStatus('saving');
    try {
      setSettings(await saveModelSettings(app.tasks, settings, locale));
      setStatus('saved');
    } catch (error) {
      setStatus({ code: requestErrorCode(error) });
    }
  };
  return (
    <form className="flex flex-col gap-4" onSubmit={(event) => void save(event)} data-testid="model.form">
      <fieldset className="flex flex-col gap-1" aria-labelledby="model-access-label">
        <legend className="mb-1 flex items-center gap-x-1">
          <span id="model-access-label">{t('model.access.label')}</span>
          <Info topic={t('model.access.label')} testId="model.access.info">
            {ACCESS_KINDS.map((access) => `${t(`model.access.${access}`)}: ${t(ACCESS_HINT[access])}`)}
          </Info>
        </legend>
        {ACCESS_KINDS.map((access) => (
          <label key={access} className="flex min-h-11 items-center gap-2">
            <input
              type="radio"
              name="model-access"
              checked={settings.access === access}
              onChange={() => changeAccess(access)}
              data-testid={`model.access.${access}`}
            />
            <span>{t(`model.access.${access}`)}</span>
          </label>
        ))}
      </fieldset>
      <p className="text-sm text-gray-600" data-testid="model.platform-note">
        {t('model.platform-note')}
      </p>
      <fieldset className="flex flex-col gap-2" data-testid="model.models">
        <legend className="mb-1">{t('model.model.label')}</legend>
        <label htmlFor="model-id">{t('model.model.main')}</label>
        <select
          id="model-id"
          className="min-h-11 self-start rounded border border-gray-400 px-4"
          value={settings.modelId ?? DEFAULT}
          onChange={(event) =>
            setSettings({ ...settings, modelId: event.target.value === DEFAULT ? null : event.target.value })
          }
          data-testid="model.model"
        >
          <option value={DEFAULT}>
            {settings.access === 'platform' && fallback !== null
              ? t('model.model.default-named', { model: fallback })
              : t('model.model.default')}
          </option>
          <ModelOptions choices={choices} />
        </select>
        {choices.length === 0 && (
          <p className="text-sm text-gray-600" data-testid="model.model.none">
            {t('model.model.none')}
          </p>
        )}
        <InfoRow
          info={
            <Info topic={t('model.model.subagents')} testId="model.subagents.info">
              {t('model.model.subagents.hint')}
            </Info>
          }
        >
          <label htmlFor="model-subagents">{t('model.model.subagents')}</label>
        </InfoRow>
        <select
          id="model-subagents"
          className="min-h-11 self-start rounded border border-gray-400 px-4"
          value={subagents ?? DEFAULT}
          onChange={(event) =>
            setSettings(withSubagents(others, event.target.value === DEFAULT ? null : event.target.value))
          }
          data-testid="model.subagents"
        >
          <option value={DEFAULT}>{t('model.model.subagents.like-main')}</option>
          {/* a stored model the preference does not offer is shown as it is: the hub holds and runs it */}
          {subagents !== null && !choices.includes(subagents) && <option value={subagents}>{subagents}</option>}
          <ModelOptions choices={choices} />
        </select>
      </fieldset>
      {settings.fallback !== undefined && (
        <fieldset className="flex flex-col gap-1" aria-labelledby="model-fallback-label" data-testid="model.fallback">
          <legend className="mb-1 flex items-center gap-x-1">
            <span id="model-fallback-label">{t('model.fallback.label')}</span>
            <Info topic={t('model.fallback.label')} testId="model.fallback.info">
              {t('model.fallback.own.off')}
              {t('model.fallback.platform.off')}
            </Info>
          </legend>
          {(
            [
              ['own', 'ownToDfx'],
              ['platform', 'operatorToPlatform'],
            ] as const
          ).map(([name, field]) => (
            <label key={name} className="flex min-h-11 items-start gap-2">
              <input
                type="checkbox"
                className="mt-1"
                checked={settings.fallback![field]}
                onChange={(event) => changeFallback({ [field]: event.target.checked })}
                data-testid={`model.fallback.${name}`}
              />
              <span className="flex flex-col">
                <span>{t(`model.fallback.${name}`)}</span>
                <span className="text-sm text-gray-600">{t(`model.fallback.${name}.hint`)}</span>
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <button
        type="submit"
        className="min-h-11 self-start rounded bg-blue-700 px-4 text-white"
        disabled={status === 'saving'}
        data-testid="model.save"
      >
        {t('model.save')}
      </button>
      {status === 'saved' && (
        <p role="status" data-testid="model.saved">
          {t('model.saved')}
        </p>
      )}
      {typeof status === 'object' && (
        <p role="alert" data-testid="model.failed" data-code={status.code}>
          {t('model.failed', { reason: reason(status.code) })}
        </p>
      )}
    </form>
  );
}

export const section: SettingsSection = {
  id: 'model',
  page: 'access',
  order: 60,
  titleKey: 'model.title',
  Component: ModelSection,
};
