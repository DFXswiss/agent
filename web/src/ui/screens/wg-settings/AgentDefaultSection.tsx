// The default agent of a workgroup (ADR-1027 section 5, `core/tasks/combination.ts`): the combination of agent program,
// provider family and access kind, with the model inside the family, that a new task of the workgroup takes when its
// creator names none. Shown only while the hub has `multi_agent` on. The admins choose among the combinations the hub
// lists for the workgroup (`agent_combinations`) and a model of the chosen family (the organization's model list as the
// hub names the family of each model; empty: the family's default) and save with `PUT …/agent-default`; the page then
// shows the default the hub answered. Every other reader sees the default as text, without a control. A change of the
// default changes no existing task (the intro says so).
import { type FormEvent, useId, useState } from 'react';
import {
  type AgentSetup,
  type AgentTriple,
  type Combination,
  familyModels,
  multiAgentOn,
  sameTriple,
  setAgentDefault,
} from '../../../core/tasks/combination';
import { modelLabel, type OrgModels } from '../../../core/tasks/models';
import { requestErrorCode } from '../../../core/requests/client';
import { AgentChoice, initialTriple, useAgentSetup, useCombinationText } from '../../composer/AgentChoice';
import { useOrgModels } from '../../composer/ModelChoice';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/combination';
import { PRIMARY } from '../members/ActionDialog';
import { CARD_FORM, CARD_SECTION, CARD_TITLE, FORM_FIELD } from '../../calm/Card';
import { Info, InfoRow } from '../../calm/Info';

const BUTTON = `${PRIMARY} self-start`;
const NO_MODEL = '';

type Status =
  | { readonly kind: 'idle' }
  | { readonly kind: 'saving' }
  | { readonly kind: 'saved' }
  | { readonly kind: 'failed'; readonly code: string };

/** The default as text: "<program> – <family>, <kind> · Model: …". */
function useDefaultText(list: OrgModels | null): (value: Combination) => string {
  const { t } = useI18n();
  const text = useCombinationText();
  return (value) => {
    const label = value.model_id === null ? null : (modelLabel(list, value.model_id) ?? value.model_id);
    const model = label === null ? t('combination.task.model.default') : t('combination.task.model', { model: label });
    return `${text.triple(value)} · ${model}`;
  };
}

function Editor({
  wg,
  setup,
  list,
  onSaved,
}: {
  readonly wg: string;
  readonly setup: AgentSetup;
  /** The organization's model list (null while it is not read). */
  readonly list: OrgModels | null;
  readonly onSaved: (stored: Combination) => void;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const start = initialTriple(setup);
  const [triple, setTriple] = useState<AgentTriple | null>(start);
  const [model, setModel] = useState<string>(
    sameTriple(start, setup.default) ? (setup.default?.model_id ?? NO_MODEL) : NO_MODEL,
  );
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  if (triple === null) return <p data-testid="wg-settings.agent-default.none">{t('combination.composer.none')}</p>;
  const offered = list === null ? [] : familyModels(list, triple.provider_family).models;
  // a stored model the list does not offer stays visible as the current value until the admin picks another one
  const kept = model !== NO_MODEL && !offered.some((item) => item.modelId === model);
  const save = async (event: FormEvent) => {
    event.preventDefault();
    setStatus({ kind: 'saving' });
    try {
      const stored = await setAgentDefault(app.tasks, wg, { ...triple, model_id: model === NO_MODEL ? null : model });
      onSaved(stored);
      setStatus({ kind: 'saved' });
    } catch (caught) {
      setStatus({ kind: 'failed', code: requestErrorCode(caught) });
    }
  };
  return (
    <form className={CARD_FORM} onSubmit={(event) => void save(event)} data-testid="wg-settings.agent-default.form">
      <AgentChoice
        setup={setup}
        value={triple}
        onChange={(next) => {
          setTriple(next);
          // the model belongs to the family: another agent starts on its family's default
          setModel(NO_MODEL);
          setStatus({ kind: 'idle' });
        }}
        disabled={status.kind === 'saving'}
        testId="wg-settings.agent-default.agent"
        label={t('combination.wg.agent')}
      />
      <label htmlFor={`${id}-model`} className="text-sm">
        {t('combination.wg.model')}
      </label>
      <PickerSelect
        id={`${id}-model`}
        className={FORM_FIELD}
        options={[
          { value: NO_MODEL, label: t('combination.wg.model.default') },
          ...(kept ? [{ value: model, label: model }] : []),
          ...offered.map((item) => ({
            value: item.modelId,
            label: item.label,
            attributes: { 'data-testid': 'wg-settings.agent-default.model.option' },
          })),
        ]}
        value={model}
        disabled={status.kind === 'saving'}
        onChange={(next) => {
          setModel(next);
          setStatus({ kind: 'idle' });
        }}
        testId="wg-settings.agent-default.model"
      />
      <p className="text-xs text-gray-600">{t('combination.wg.model.hint')}</p>
      {status.kind === 'failed' && (
        <p
          role="alert"
          className="text-sm text-red-800"
          data-testid="wg-settings.agent-default.failed"
          data-code={status.code}
        >
          {t('combination.wg.failed', { reason: error(status.code).title })}
        </p>
      )}
      {status.kind === 'saved' && (
        <p role="status" className="text-sm" data-testid="wg-settings.agent-default.saved">
          {t('combination.wg.saved')}
        </p>
      )}
      <button
        type="submit"
        className={BUTTON}
        disabled={status.kind === 'saving'}
        data-testid="wg-settings.agent-default.save"
      >
        {status.kind === 'saving' ? t('combination.wg.saving') : t('combination.wg.save')}
      </button>
    </form>
  );
}

interface SectionProps {
  readonly org: string;
  readonly wg: string;
  readonly admin: boolean;
}

/** The section, only while the hub has `multi_agent` on (off: nothing is read and nothing shown). */
export function AgentDefaultSection(props: SectionProps) {
  const { app } = useAppEnv();
  const on = useStore(multiAgentOn, app.store);
  return on ? <Section {...props} /> : null;
}

function Section({ org, wg, admin }: SectionProps) {
  const { t, error } = useI18n();
  const id = useId();
  const read = useAgentSetup(wg, true);
  // the default the hub answered to the last save (it replaces the read one of this workgroup)
  const [stored, setStored] = useState<{ readonly wg: string; readonly value: Combination } | null>(null);
  const models = useOrgModels(org);
  const list = models.status === 'ready' ? models.list : null;
  const describe = useDefaultText(list);
  const setup: AgentSetup | null =
    read.status !== 'ready'
      ? null
      : stored?.wg === wg
        ? { ...read.setup, default: stored.value, currentAccess: false }
        : read.setup;
  return (
    <section className={CARD_SECTION} data-testid="wg-settings.agent-default" aria-labelledby={`${id}-title`}>
      <InfoRow
        info={
          <Info topic={t('combination.wg.title')} testId="wg-settings.agent-default.info">
            {t('combination.wg.intro')}
          </Info>
        }
      >
        <h2 id={`${id}-title`} className={CARD_TITLE}>
          {t('combination.wg.title')}
        </h2>
      </InfoRow>
      {read.status === 'loading' && (
        <p data-testid="wg-settings.agent-default.loading">{t('combination.wg.loading')}</p>
      )}
      {read.status === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="wg-settings.agent-default.load-failed">
          {t('combination.wg.load-failed', { reason: error(read.code).title })}
        </p>
      )}
      {setup !== null && (
        <>
          <p data-testid="wg-settings.agent-default.view">
            {setup.default !== null
              ? describe(setup.default)
              : t(setup.currentAccess ? 'combination.wg.current' : 'combination.wg.none')}
          </p>
          {admin ? (
            <Editor key={wg} wg={wg} setup={setup} list={list} onSaved={(value) => setStored({ wg, value })} />
          ) : (
            <p className="text-sm text-gray-600" data-testid="wg-settings.agent-default.read-only">
              {t('combination.wg.read-only')}
            </p>
          )}
        </>
      )}
    </section>
  );
}
