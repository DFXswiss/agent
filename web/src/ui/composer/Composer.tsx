// The composer of the home screen and the task list (06-web.md sections 4.1, 4.3, 5.1, 12.5): suggestion chips that
// fill the field (never send), a multi-line prompt field, send with the button or `Ctrl/⌘+Enter`. Every send creates a
// task: device check (automatic assignment where allowed), sealed `task.meta` + `prompt`, `POST /v1/tasks`, then the
// task page at once. While the send runs, the countdown starts (`PreparingPanel`). A failed send keeps the prepared
// request: sending the unchanged prompt to the same workgroup again re-uses its IDs (idempotent). Offline, the button
// says "Offline" and nothing is queued. GitHub (KOR-25 part three, ADR-066): when the GitHub chip was used or the
// text obviously refers to GitHub (`core/github/mention.ts`) and the GitHub connection is not there, the composer
// offers connecting right here (device flow or an existing token, `GithubConnect`); the task is sent either way. The
// connection state is loaded once when first needed; a typed reference shows the hint only once the state is known (a
// connected user sees nothing flash). The offer sits below the form: its token field belongs to no form, and Enter
// there never sends the task. The device choice (ADR-075 section 6) goes into the request as `placement`;
// "Automatic" goes as `placement: "automatic"`, so no workgroup default applies (one request, no follow-up). The hub
// delivers this client itself (11-agent-access.md section 12), so it serves `effective_placement` and takes that name.
// Where the choice is not shown (the devices are not read, or the workgroup has none) no field is sent, and neither
// while the person leaves a preselected device (the workgroup default) untouched: the hub applies its default itself.
// When the user may choose a GitHub identity (ADR-078 section 3: own accounts, company accounts of the
// organization enabled for the workgroup, ADR-113), a choice "GitHub account" goes with the task (`github_identity`;
// default automatic).
// The field "Working modes" (`ModeChoice`, ADR-098 section 3) starts empty with every composer; the chosen modes go with
// the task as `modes` (left out when none is chosen).
// The field "Model" (`ModelChoice`, ADR-641 section 7) offers the hub's list of the organization (`GET
// /v1/orgs/{org}/models`), "Default (settings)" first; a chosen model goes with the task as `model_id`. While the list
// is not read (or a hub of an older release has none) the field is not shown and the task takes the default.
// The field "Agent" (`AgentChoice`, ADR-1027) appears only while the hub has `multi_agent` on: the combinations the
// hub lists for the workgroup, preselected on the workgroup's default; the chosen one goes with the task as
// `agent_program`, `provider_family` and `access_kind`, and the field "Model" then offers only the models of its
// family. A refusal of the hub (`combination_unavailable`) is shown with the part it names as missing. Off: neither
// the field nor a request field - the composer as before.
// Files and images (ADR-109, `Attachments.tsx`): attached by the button, by dropping them onto the composer or by
// pasting into the prompt field; uploaded and committed before the prompt is sealed, named in its `attachments`.
import { type KeyboardEvent, useEffect, useId, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { loadGithub } from '../../core/github/connection';
import { mentionsGithub } from '../../core/github/mention';
import { AUTOMATIC_PLACEMENT, samePlacement } from '../../core/tasks/placement';
import { selectable } from '../../core/tasks/models';
import {
  type AgentTriple,
  COMBINATION_UNAVAILABLE,
  type FailureDetail,
  familyModels,
  multiAgentOn,
  otherProgram,
  sameTriple,
  sendErrorDetail,
  tripleOf,
} from '../../core/tasks/combination';
import { AgentChoice, initialTriple, useAgentSetup } from './AgentChoice';
import { CombinationUnavailable } from '../combination/CombinationUnavailable';
import { type PreparedTask, prepareTask, sendable, sendErrorCode, sendTask } from '../../core/tasks/send';
import { PlacementSelect, useDeviceChoice } from './DeviceChoice';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { PreparingPanel } from '../countdown/PreparingPanel';
import { useAboveKeyboard } from '../responsive/keyboard';
import { GithubConnect } from '../settings/sections/github/Connect';
import { useDirectory } from '../screens/tasks/hooks';
import { AUTOMATIC, IdentityChoice } from './IdentityChoice';
import { DEFAULT_MODEL, ModelChoice, useOrgModels } from './ModelChoice';
import { ModeChoice } from './ModeChoice';
import { AttachButton, attachHandlers, AttachmentList, useAttachments } from './Attachments';
import type { AttachmentRef } from '../../core/attachments/transfer';
import '../../core/i18n/lazy/combination';

/** Whether two lists of attachment references name the same objects in the same order. */
export function sameObjects(a: readonly AttachmentRef[], b: readonly AttachmentRef[]): boolean {
  return a.map((ref) => ref.object).join() === b.map((ref) => ref.object).join();
}

const sameModes = (a: readonly string[], b: readonly string[]): boolean =>
  a.length === b.length && a.every((name, index) => name === b[index]);

/** The prepared request names the same agent as the composer (both none, or the same triple). */
export function sameAgent(known: PreparedTask, agent: AgentTriple | null): boolean {
  const sent = tripleOf(known.body);
  return agent === null ? sent === null : sameTriple(sent, agent);
}

/** Failures after which the same request (same IDs) is sent again: the hub may not have seen it or may succeed later. */
export const RETRYABLE: ReadonlySet<string> = new Set(['unavailable', 'rate_limited', 'seq_conflict']);

/** The suggestion chips (06-web.md section 4.1), in this order. */
export const CHIPS = ['research', 'github', 'explain', 'plan'] as const;

export interface ComposerProps {
  readonly org: string;
  readonly wg: string;
  /** Show the suggestion chips (home screen). */
  readonly suggestions?: boolean;
}

type Status =
  | { readonly kind: 'idle' }
  | { readonly kind: 'sending'; readonly startedAt: number; readonly assigning: boolean }
  | { readonly kind: 'error'; readonly code: string; readonly detail: FailureDetail | null };

export function Composer({ org, wg, suggestions = false }: ComposerProps) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const navigate = useNavigate();
  const online = useStore((state) => state.connection.online, app.store);
  const githubStatus = useStore((state) => state.github.status, app.store);
  const [text, setText] = useState('');
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const [github, setGithub] = useState(false);
  const [identity, setIdentity] = useState(AUTOMATIC);
  const [modes, setModes] = useState<readonly string[]>([]);
  // the agent (ADR-1027, `AgentChoice`): only while the hub has `multi_agent` on; null: the person left it untouched,
  // so it stands on the workgroup's default as the hub lists it
  const multiAgent = useStore(multiAgentOn, app.store);
  const agentSetup = useAgentSetup(wg, multiAgent);
  const [agentPick, setAgentPick] = useState<AgentTriple | null>(null);
  const agentListed = agentSetup.status === 'ready' ? agentSetup.setup.combinations : [];
  const agent =
    agentSetup.status !== 'ready'
      ? null
      : (agentListed.find((row) => sameTriple(row, agentPick)) ?? initialTriple(agentSetup.setup));
  // null: untouched - the workgroup default's model while the agent is the default's, else the family's default
  const [model, setModel] = useState<string | null>(null);
  const models = useOrgModels(org);
  const agentDefault = agentSetup.status === 'ready' ? agentSetup.setup.default : null;
  const defaultModel: string | null = sameTriple(agent, agentDefault) ? agentDefault!.model_id : null;
  const wanted: string = model ?? defaultModel ?? DEFAULT_MODEL;
  // with an agent chosen, only the models of its provider family are offered (as the hub names the family)
  const modelList =
    models.status !== 'ready' ? null : agent === null ? models.list : familyModels(models.list, agent.provider_family);
  // only a model the list of this organization offers for choice goes with the task; else the default (a model chosen
  // in another organization that this one lists without an access is not kept)
  const chosenModel =
    modelList !== null && modelList.models.some((item) => item.modelId === wanted && selectable(item))
      ? wanted
      : DEFAULT_MODEL;
  const directory = useDirectory(org, false);
  const prepared = useRef<PreparedTask | null>(null);
  const { devices, choice, picked, setChoice } = useDeviceChoice(wg);
  // the choice is shown once the devices are read and there is one; its "Automatic" is named in the request, so no
  // default - also a stale one that holds again by the time of sending - applies; not shown, no field is sent. A device
  // the person left preselected is the hub's default: no field is sent, so the hub applies its default when the task
  // arrives (also one on a device closed for new sessions since, which waits as offline, ADR-075 addendum 11)
  const offered = devices !== null && devices.devices.length > 0;
  const placement = !picked && choice !== null ? null : (choice ?? (offered ? AUTOMATIC_PLACEMENT : null));
  const field = useRef<HTMLTextAreaElement>(null);
  // stays above the on-screen keyboard while typing (06-web.md section 12.1)
  const form = useRef<HTMLFormElement>(null);
  useAboveKeyboard(form);
  const label = useId();
  const sending = status.kind === 'sending';
  const disabled = sending || !online || !sendable(text);
  const attachments = useAttachments();
  const handlers = attachHandlers(attachments, sending);
  const mention = mentionsGithub(text);
  const offerGithub = githubStatus !== 'connected' && (github || (mention && githubStatus !== 'unknown'));
  const githubLoad = useRef(false);
  useEffect(() => {
    // loaded once when first needed (module comment)
    if (!(github || mention) || githubStatus !== 'unknown' || githubLoad.current) return;
    githubLoad.current = true;
    loadGithub(app.tasks).catch(() => undefined);
  }, [app, github, mention, githubStatus]);

  const send = async () => {
    if (disabled) return;
    const startedAt = Date.now();
    setStatus({ kind: 'sending', startedAt, assigning: false });
    try {
      // the files first: the prompt names only objects the hub holds complete (ADR-109)
      const refs = await attachments.upload(app.tasks, org, wg);
      const known = prepared.current;
      const task =
        known !== null &&
        known.org === org &&
        known.wg === wg &&
        known.prompt === text &&
        sameObjects(known.attachments, refs) &&
        samePlacement(known.placement, placement) &&
        (known.body.github_identity ?? AUTOMATIC) === identity &&
        sameModes(known.body.modes ?? [], modes) &&
        (known.body.model_id ?? DEFAULT_MODEL) === chosenModel &&
        sameAgent(known, agent)
          ? known
          : await prepareTask(app.tasks, {
              org,
              wg,
              prompt: text,
              attachments: refs,
              placement,
              modes,
              ...(identity !== AUTOMATIC && { githubIdentity: identity }),
              ...(chosenModel !== DEFAULT_MODEL && { modelId: chosenModel }),
              ...(agent !== null && { agent }),
            });
      prepared.current = task;
      const sent = await sendTask(app.tasks, task, {
        onAssigning: () => setStatus({ kind: 'sending', startedAt, assigning: true }),
      });
      prepared.current = null;
      attachments.clear();
      // the person started an agent: the task opens on "Claude Code" with its start (the plain link opens "Details"); a
      // task of another agent program has no terminal and opens on the shared chat (ADR-1027)
      const tab = otherProgram(sent.task) ? 'chat' : 'terminal';
      navigate(`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(sent.task.task_id)}?tab=${tab}`);
    } catch (failure) {
      const code = sendErrorCode(failure);
      // only a retry that can succeed re-uses the request; anything else is prepared anew (e.g. after a rotation)
      if (!RETRYABLE.has(code)) prepared.current = null;
      setStatus({ kind: 'error', code, detail: sendErrorDetail(failure) });
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      void send();
    }
  };

  const fill = (chip: (typeof CHIPS)[number]) => {
    setText(t(`home.chip.${chip}.text`));
    // the chip offers "Connect GitHub" only while no connection is known (06-web.md section 4.1, WEB-09)
    setGithub(chip === 'github');
    field.current?.focus();
  };

  return (
    <div className="flex flex-col gap-3">
      <form
        ref={form}
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
        onDrop={handlers.onDrop}
        onDragOver={handlers.onDragOver}
        data-testid="composer"
      >
        {suggestions && (
          <ul className="flex flex-wrap gap-2" aria-label={t('home.chips.label')} data-testid="composer.chips">
            {CHIPS.map((chip) => (
              <li key={chip}>
                <button
                  type="button"
                  className="min-h-11 rounded-full border border-gray-300 px-3 text-sm"
                  onClick={() => fill(chip)}
                  data-testid={`composer.chip.${chip}`}
                >
                  {t(`home.chip.${chip}`)}
                </button>
              </li>
            ))}
          </ul>
        )}
        <label htmlFor={label} className="sr-only">
          {t('home.prompt.label')}
        </label>
        <textarea
          id={label}
          ref={field}
          className="min-h-28 w-full rounded border border-gray-300 p-2"
          placeholder={t('home.prompt.placeholder')}
          value={text}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={onKeyDown}
          onPaste={handlers.onPaste}
          disabled={sending}
          data-testid="composer.prompt"
        />
        <AttachmentList attachments={attachments} disabled={sending} testId="composer.attachments" />
        {offered && (
          <PlacementSelect
            org={org}
            devices={devices}
            value={choice}
            onChange={setChoice}
            testId="home"
            disabled={sending}
          />
        )}
        <IdentityChoice
          org={org}
          wg={wg}
          orgName={directory.orgName}
          value={identity}
          onChange={setIdentity}
          disabled={sending}
          testId="composer.identity"
        />
        {agentSetup.status === 'loading' && (
          <p className="text-xs text-gray-600" data-testid="composer.agent.loading">
            {t('combination.composer.loading')}
          </p>
        )}
        {agentSetup.status === 'error' && (
          <p className="text-xs text-gray-600" data-testid="composer.agent.load-failed">
            {t('combination.composer.load-failed', { reason: error(agentSetup.code).title })}
          </p>
        )}
        {agentSetup.status === 'ready' && agent === null && (
          <p className="text-xs text-gray-600" data-testid="composer.agent.none">
            {t('combination.composer.none')}
          </p>
        )}
        {agentSetup.status === 'ready' && agent !== null && (
          <div className="flex flex-col gap-1">
            <AgentChoice
              setup={agentSetup.setup}
              value={agent}
              onChange={(next) => {
                setAgentPick(next);
                // the model belongs to the family: a new agent starts on its default again
                setModel(null);
              }}
              disabled={sending}
              testId="composer.agent"
            />
            <p className="text-xs text-gray-600" data-testid="composer.agent.hint">
              {t('combination.composer.hint')}
            </p>
          </div>
        )}
        {modelList !== null && (
          <ModelChoice
            list={modelList}
            value={chosenModel}
            onChange={setModel}
            disabled={sending}
            testId="composer.model"
          />
        )}
        <ModeChoice value={modes} onChange={setModes} disabled={sending} />
        <div className="flex items-center gap-3">
          <button
            type="submit"
            className="min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50"
            disabled={disabled}
            data-testid="composer.send"
          >
            {online ? t('home.send') : t('home.offline')}
          </button>
          <AttachButton attachments={attachments} disabled={sending} testId="composer.attach" />
          <span className="hidden text-xs text-gray-600 md:inline">{t('home.send.shortcut')}</span>
        </div>
        {status.kind === 'error' && (
          <div
            role="alert"
            className="rounded border border-red-200 bg-red-50 p-3 text-red-900"
            data-testid="composer.error"
            data-code={status.code}
          >
            <p className="font-semibold">{error(status.code).title}</p>
            <p>{error(status.code).body}</p>
            {status.code === COMBINATION_UNAVAILABLE && (
              <CombinationUnavailable detail={status.detail} testId="composer.error.detail" />
            )}
          </div>
        )}
        {status.kind === 'sending' && <PreparingPanel startedAt={status.startedAt} assigning={status.assigning} />}
      </form>
      {offerGithub && (
        <div className="flex flex-col gap-2 rounded border border-gray-300 p-3" data-testid="composer.github-hint">
          <p className="text-sm">{t('github.composer.hint')}</p>
          <GithubConnect />
        </div>
      )}
    </div>
  );
}
