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
// there never sends the task. There is no device choice (rules E-78 and E-79: a customer orders compute, never a
// device; only a platform operator places a single task by hand, with the agent tool): no `placement` is sent and the
// platform chooses. When the user may choose a GitHub identity (ADR-078 section 3: own accounts, company accounts of the
// organization enabled for the workgroup, ADR-113), a choice "GitHub account" goes with the task (`github_identity`;
// default automatic).
// The field "Working modes" (`ModeChoice`, ADR-098 section 3) starts empty with every composer - or, while the
// organization's setting names it (`default_modes`, read with the handling, `useHandling`) and the hub offers the mode,
// with `coordinator` ticked (ADR-1417 addendum "The default is a setting"): the person sees it and may untick it, and the first change makes the field the person's own; the ticked modes go with
// the task as `modes` (left out when none is ticked), as the person's choice. What is ticked is what is sent
// (`fieldModes`): after a failed send that may pass, the field shows the kept request's modes until the person
// changes it, and the request is repeated as it is.
// The field "Model" (`ModelChoice`, ADR-641 section 7) offers the hub's list of the organization (`GET
// /v1/orgs/{org}/models`), its default entry first (`useDefaultModel`: what applies without a chosen model); a chosen
// model goes with the task as `model_id`. While the list
// is not read (or a hub of an older release has none) the field is not shown and the task takes the default.
// The field "Agent" (`AgentChoice`, ADR-1027) appears only while the hub has `multi_agent` on: the combinations the
// hub lists for the workgroup, preselected on the workgroup's default; the chosen one goes with the task as
// `agent_program`, `provider_family` and `access_kind`, and the field "Model" then offers only the models of its
// family. Rows the hub holds back (`held`) are listed disabled. Where the workgroup's default is the migrated one
// (the creator's current access), the field starts on "your current access" and sends no combination, so the hub
// chooses it at creation; the field "Model" then offers the models of both programs where the hub says that it chooses
// among them, and a chosen one decides which.
// A refusal of the hub (`combination_unavailable`) is shown with the part it names as missing. Off: neither the field
// nor a request field - the composer as before.
// Files and images (ADR-109, `Attachments.tsx`): attached by the button, by dropping them onto the composer or by
// pasting into the prompt field; uploaded and committed before the prompt is sealed, named in its `attachments`.
// How the task is handled (ADR-1012, `HandlingChoice`, only while the hub has the feature on): above the prompt field;
// "One session" and "Orchestrator session" send the task with its prompt and `handling`; while no option is chosen
// (the organization's preselection is not read, or its read failed) the task goes with its prompt and without
// `handling`, and the hub applies the organization's preselection. "To-do only" - only once chosen or preselected -
// captures the task instead (`POST /v1/tasks` with the sealed `task.meta` only and `handling: "todo"`, `handling.ts`
// `todoMeta`: no agent starts, no device, no files) and opens its page – the fields that only an agent's start takes
// are not shown meanwhile. A request sent without `handling` before the preselection was read and kept after a lost
// answer is sent again with its IDs until the person chooses, also once the preselection reads "To-do only": never a
// second task. "Orchestrator session" does not run the third agent program (ADR-1012 section 7): while it is chosen the
// field "Agent" leaves out its rows, and a workgroup default or a pick of it sends no combination ("your current
// access"), so the hub chooses the first or the second program instead of refusing it. The (i)
// beside the model names what the hub applies to the default entry of what is sent (`defaultOrder`).
// The field "To-dos" (`OrderTodos`, `core/tasks/orderTodos.ts`) appears only while the hub has `task_todos` on, for an
// agent's start and for "To-do only" alike: the listed texts are sealed in the browser as the task's first to-dos of
// origin `order` and go with the task as `todos`, at most 20. Off: neither the field nor a request field - the composer
// as before. The listed to-dos belong to the request: a kept request is repeated only with the same list.
// "Compact the conversation earlier" (`CompactionChoice`, ADR-5798): ticked; switched off it goes with the task as
// `early_compaction: false`, for an agent's start and for "To-do only" alike (the choice is made only here). While the
// task would open with an orchestrator - its handling, or the working mode `coordinator` ticked - the field says that
// the main session never compacts earlier and that the choice holds for its subagents.
import '../../core/i18n/lazy/home';
import '../../core/i18n/lazy/github';
import { type KeyboardEvent, useEffect, useId, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { loadGithub } from '../../core/github/connection';
import { mentionsGithub } from '../../core/github/mention';
import { COORDINATOR, todoMeta } from '../../core/tasks/handling';
import { selectable } from '../../core/tasks/models';
import {
  type AgentTriple,
  automaticModels,
  COMBINATION_UNAVAILABLE,
  type FailureDetail,
  familyModels,
  FIRST_FAMILY,
  fullProgram,
  LEGACY_FAMILIES,
  multiAgentOn,
  offered,
  terminalTab,
  sameTriple,
  sendErrorDetail,
  tripleOf,
} from '../../core/tasks/combination';
import { AgentChoice, initialTriple, useAgentSetup } from './AgentChoice';
import { CombinationUnavailable } from '../combination/CombinationUnavailable';
import { type PreparedTask, prepareTask, sendable, sendErrorCode, sendTask } from '../../core/tasks/send';
import { type PreparedCapture, prepareCapture, sendCapture } from '../../core/tasks/tickets';
import { CompactionChoice } from './CompactionChoice';
import { HandlingChoice, useHandling } from './HandlingChoice';
import { Info, InfoField } from '../calm/Info';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { PreparingPanel } from '../countdown/PreparingPanel';
import { useAboveKeyboard } from '../responsive/keyboard';
import { GithubConnect } from '../settings/sections/github/Connect';
import { useDirectory } from '../screens/tasks/hooks';
import { AUTOMATIC, IdentityChoice } from './IdentityChoice';
import { DEFAULT_MODEL, ModelChoice, useDefaultModel, useOrgModels } from './ModelChoice';
import { ModeChoice } from './ModeChoice';
import { useModeCatalogue } from '../modes/catalogue';
import { taskTodosOn } from '../../core/work/features';
import { orderTodosProblem, sameTodos, withOrderTodos } from '../../core/tasks/orderTodos';
import { OrderTodos } from './OrderTodos';
import { AttachButton, attachHandlers, AttachmentList, useAttachments } from './Attachments';
import type { AttachmentRef } from '../../core/attachments/transfer';
import '../../core/i18n/lazy/combination';

/** Whether two lists of attachment references name the same objects in the same order. */
export function sameObjects(a: readonly AttachmentRef[], b: readonly AttachmentRef[]): boolean {
  return a.map((ref) => ref.object).join() === b.map((ref) => ref.object).join();
}

const sameModes = (a: readonly string[], b: readonly string[]): boolean =>
  a.length === b.length && a.every((name, index) => name === b[index]);

/** The ticked modes of an untouched field "Working modes": `coordinator` while the organization's setting (`named`) has
 *  it and the hub's catalogue offers it, else none (ADR-098 section 2: nothing else is ever ticked for the person). */
export function defaultModes(
  named: readonly string[],
  catalogue: readonly { readonly name: string }[],
): readonly string[] {
  return named.includes(COORDINATOR) && catalogue.some((entry) => entry.name === COORDINATOR) ? [COORDINATOR] : [];
}

/** The ticked modes of the field "Working modes", which are what the next send sends (ADR-1417 addendum "The chosen
 *  default"): the person's pick once the person changed the field (`picked`); else, while a request is kept after a
 *  failure that may pass, that request's modes (`kept`) - it is repeated as it is, never as a second task; else the
 *  default (`defaults`, `defaultModes`). The paths are tested one by one in `web/tests/ui/modes.test.tsx`. */
export function fieldModes(
  picked: readonly string[] | undefined,
  kept: readonly string[] | undefined,
  defaults: readonly string[],
): readonly string[] {
  return picked ?? kept ?? defaults;
}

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
  // what is ticked is what is sent (`fieldModes`): the person's own pick of the working modes (undefined while the
  // field is untouched), else the modes of a request kept after a failure that may pass (it is repeated as it is),
  // else the default
  const [pickedModes, setModes] = useState<readonly string[] | undefined>(undefined);
  const [keptModes, setKeptModes] = useState<readonly string[] | undefined>(undefined);
  const handling = useHandling(org);
  const { catalogue: modeCatalogue } = useModeCatalogue(true, true);
  const modes = fieldModes(pickedModes, keptModes, defaultModes(handling.defaultModes, modeCatalogue));
  // the agent (ADR-1027, `AgentChoice`): only while the hub has `multi_agent` on. The pick: undefined while the person
  // left the field untouched (it stands on the workgroup's default as the hub lists it), null for "your current
  // access" (the migrated default: no combination is sent), else a row the hub lets be chosen
  const multiAgent = useStore(multiAgentOn, app.store);
  const agentSetup = useAgentSetup(wg, multiAgent);
  const [agentPick, setAgentPick] = useState<AgentTriple | null | undefined>(undefined);
  // an orchestrator session does not run the third agent program (ADR-1012 section 7, `fullProgram`): while
  // "Orchestrator session" is chosen the field leaves out its rows, and a default or a pick of it sends no combination,
  // so the hub's rule applies (ADR-1027 section 13: it chooses the first or the second program)
  const orchestrator = handling.on && handling.value === 'orchestrator';
  const fullSetup = agentSetup.status === 'ready' ? agentSetup.setup : null;
  const setup =
    fullSetup === null || !orchestrator
      ? fullSetup
      : { ...fullSetup, combinations: fullSetup.combinations.filter((row) => fullProgram(row.agent_program)) };
  const otherDefault = orchestrator && fullSetup?.default != null && !fullProgram(fullSetup.default.agent_program);
  // "your current access" is offered where the workgroup's default is the migrated one, and for an orchestrator task
  // whose workgroup default is the third program (no combination: the hub chooses the program)
  const current = setup?.currentAccess === true || otherDefault;
  const picked = setup?.combinations.find((row) => offered(row) && sameTriple(row, agentPick ?? null));
  const agent: AgentTriple | null = setup === null ? null : (picked ?? (current ? null : initialTriple(setup)));
  // what the hub says of that agent (its row), also of a preselected one
  const agentRow = setup?.combinations.find((row) => sameTriple(row, agent));
  // the field is shown while the hub lists a row that can be chosen, or the migrated default
  const agentField = setup !== null && (current || initialTriple(setup) !== null);
  // null: untouched - the workgroup default's model while the agent is the default's, else the family's default
  const [model, setModel] = useState<string | null>(null);
  const models = useOrgModels(org);
  const agentDefault = agentSetup.status === 'ready' ? agentSetup.setup.default : null;
  const defaultModel: string | null = sameTriple(agent, agentDefault) ? agentDefault!.model_id : null;
  const wanted: string = model ?? defaultModel ?? DEFAULT_MODEL;
  // with an agent chosen, only the models of its provider family are offered (as the hub names the family); without one
  // the models of both programs where no combination is sent (the migrated default, or an orchestrator task whose
  // workgroup default is the third program) and the hub says that it then chooses the program (`automatic`), else - an
  // older hub, an agent setup not read yet - those of the first program's families, never one the hub refuses
  const modelList =
    models.status !== 'ready'
      ? null
      : agent === null && current && setup?.automatic === true
        ? automaticModels(models.list)
        : familyModels(models.list, agent === null ? FIRST_FAMILY : agent.provider_family, agent?.access_kind);
  // while the hub has no stored list for the person (ADR-5092: it names no time and no model - not yet, or no more
  // after a list was shown), neither the model of the workgroup's default agent nor one the person picked is replaced
  // by the default entry or called lost: it stays shown beside the line that the list is being prepared and goes with
  // the task as it is, and the hub, which decides from the data itself, refuses one that may not run
  const presetKept = modelList?.computedAt === null ? (model ?? defaultModel) : null;
  // only a model the list of this organization offers for choice goes with the task; else the default (a model chosen
  // in another organization that this one lists without an access is not kept)
  const chosenModel =
    presetKept ??
    (modelList !== null && modelList.models.some((item) => item.modelId === wanted && selectable(item))
      ? wanted
      : DEFAULT_MODEL);
  // a model the person chose is never dropped without a word: where it cannot go with the task - the agent setup
  // arrived after the choice and its agent does not run the model, the organization changed, the list is not read - the
  // form says so and holds the start until the person chooses again (a model, or the default)
  const lostModel = model !== null && model !== DEFAULT_MODEL && chosenModel !== model ? model : null;
  const lostLabel =
    lostModel === null || models.status !== 'ready'
      ? lostModel
      : (models.list.models.find((item) => item.modelId === lostModel)?.label ?? lostModel);
  const directory = useDirectory(org, false);
  const prepared = useRef<PreparedTask | null>(null);
  // behind the (i) of the model, for its default entry: what the hub applies to what is sent (ADR-1012 sections 4 and 7) - no
  // agent: the workgroup default's model, else the role model, else the settings; an agent of the first program's
  // families: the role model (the hub takes no default model for a named combination), else the settings; another
  // program: that program's default model
  const fallback = useDefaultModel();
  const roleOrder = (family: string | null): string =>
    t(
      family === null || LEGACY_FAMILIES.includes(family)
        ? 'model.task.default.order.role'
        : 'model.task.default.program',
    );
  // an orchestrator task whose workgroup default is the third program runs without that default's model: the
  // role model, else the settings
  const defaultOrder = !fallback.handling
    ? null
    : agent === null
      ? otherDefault
        ? roleOrder(null)
        : t(multiAgent ? 'model.task.default.order' : 'model.task.default.order.role')
      : roleOrder(agent.provider_family);
  // "To-do only": the task is captured, nothing starts (module comment)
  const todo = handling.on && handling.value === 'todo';
  // nothing chosen (the preselection not read): no `handling`, the hub applies the organization's (module comment)
  const sentHandling = handling.on && handling.value !== null && handling.value !== 'todo' ? handling.value : undefined;
  const capture = useRef<{ readonly key: string; readonly prepared: PreparedCapture } | null>(null);
  // the to-dos of the order (`OrderTodos`): only while the hub has `task_todos` on; off, none is shown or sent
  const todosOn = useStore(taskTodosOn, app.store);
  const [todoList, setTodoList] = useState<readonly string[]>([]);
  const sentTodos = todosOn ? todoList : [];
  // whether the task's sessions compact earlier (`CompactionChoice`); only "off" is named in a request
  const [early, setEarly] = useState(true);
  // the list of to-dos the kept request of an agent's start carries (`prepared`)
  const preparedTodos = useRef<readonly string[]>([]);
  const field = useRef<HTMLTextAreaElement>(null);
  // stays above the on-screen keyboard while typing (06-web.md section 12.1)
  const form = useRef<HTMLFormElement>(null);
  useAboveKeyboard(form);
  const label = useId();
  const sending = status.kind === 'sending';
  const attachments = useAttachments();
  // a captured task takes no files: they go with a prompt
  const filesInTodo = todo && attachments.items.length > 0;
  // a captured task takes no model, so a lost one holds only an agent's start
  const modelHeld = !todo && lostModel !== null;
  const disabled =
    sending || !online || !sendable(text) || filesInTodo || modelHeld || orderTodosProblem(sentTodos) !== null;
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
    const known = prepared.current;
    // a request sent without `handling` before the preselection was read stays that request, also once the read
    // preselection is "To-do only": it is repeated with its IDs, never captured as a second task; only a choice of the
    // person makes a new one
    const keptWithout =
      known !== null &&
      known.org === org &&
      known.wg === wg &&
      known.prompt === text &&
      sameTodos(preparedTodos.current, sentTodos) &&
      (known.body.early_compaction ?? true) === early &&
      known.body.handling === undefined &&
      !handling.picked;
    if (todo && !keptWithout) {
      // "To-do only": the task is captured (the same request again after a failure that can pass, as below)
      const key = JSON.stringify([org, wg, text, sentTodos, early]);
      try {
        const known = capture.current;
        const ready =
          known?.key === key
            ? known.prepared
            : await withOrderTodos(
                app.tasks,
                await prepareCapture(app.tasks, {
                  org,
                  wg,
                  meta: todoMeta(text),
                  handling: 'todo',
                  earlyCompaction: early,
                }),
                sentTodos,
              );
        capture.current = { key, prepared: ready };
        const row = await sendCapture(app.tasks, ready);
        capture.current = null;
        setTodoList([]);
        // nothing started: the task opens on "Details"
        navigate(`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(row.task_id)}`);
      } catch (failure) {
        const code = sendErrorCode(failure);
        if (!RETRYABLE.has(code)) capture.current = null;
        setStatus({ kind: 'error', code, detail: sendErrorDetail(failure) });
      }
      return;
    }
    try {
      // the files first: the prompt names only objects the hub holds complete (ADR-109)
      const refs = await attachments.upload(app.tasks, org, wg);
      const task =
        known !== null &&
        // "To-do only" reaches here only with the kept request without `handling` (above): it is repeated as it is
        (todo ||
          (known.org === org &&
            known.wg === wg &&
            known.prompt === text &&
            sameObjects(known.attachments, refs) &&
            sameTodos(preparedTodos.current, sentTodos) &&
            (known.body.early_compaction ?? true) === early &&
            (known.body.github_identity ?? AUTOMATIC) === identity &&
            // an untouched field shows the kept request's modes (`fieldModes`), so only a pick of the person differs
            sameModes(known.body.modes ?? [], modes) &&
            (known.body.model_id ?? DEFAULT_MODEL) === chosenModel &&
            sameAgent(known, agent) &&
            // a request without `handling` (the hub applied the preselection) stays the same request once the
            // preselection is read; only a choice of the person makes a new one
            (known.body.handling === sentHandling || (known.body.handling === undefined && !handling.picked))))
          ? known
          : await withOrderTodos(
              app.tasks,
              await prepareTask(app.tasks, {
                org,
                wg,
                prompt: text,
                attachments: refs,
                modes,
                earlyCompaction: early,
                ...(identity !== AUTOMATIC && { githubIdentity: identity }),
                ...(chosenModel !== DEFAULT_MODEL && { modelId: chosenModel }),
                ...(sentHandling !== undefined && { handling: sentHandling }),
                ...(agent !== null && { agent }),
              }),
              sentTodos,
            );
      // the kept request is repeated only with the same list (above)
      preparedTodos.current = sentTodos;
      prepared.current = task;
      setKeptModes(task.body.modes ?? []);
      const sent = await sendTask(app.tasks, task, {
        onAssigning: () => setStatus({ kind: 'sending', startedAt, assigning: true }),
      });
      prepared.current = null;
      setKeptModes(undefined);
      attachments.clear();
      setTodoList([]);
      // the person started an agent: the task opens on the agent's tab with its start (the plain link opens
      // "Details"); a task of the third agent program has no such tab and opens on the shared chat (ADR-1027)
      const tab = terminalTab(sent.task) ? 'terminal' : 'chat';
      navigate(`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(sent.task.task_id)}?tab=${tab}`);
    } catch (failure) {
      const code = sendErrorCode(failure);
      // only a retry that can succeed re-uses the request; anything else is prepared anew (e.g. after a rotation)
      if (!RETRYABLE.has(code)) {
        prepared.current = null;
        setKeptModes(undefined);
      }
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
    <div className="flex flex-col gap-4">
      <form
        ref={form}
        className="flex flex-col gap-4"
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
                  className="min-h-11 rounded border border-gray-300 px-4 text-sm"
                  onClick={() => fill(chip)}
                  data-testid={`composer.chip.${chip}`}
                >
                  {t(`home.chip.${chip}`)}
                </button>
              </li>
            ))}
          </ul>
        )}
        {handling.on && (
          <HandlingChoice
            value={handling.value}
            onChange={handling.choose}
            disabled={sending}
            failed={handling.failed}
            onRetry={handling.retry}
            testId="composer.handling"
          />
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
        {filesInTodo && (
          <p className="text-sm text-gray-700" role="status" data-testid="composer.handling.files">
            {t('handling.todo.files')}
          </p>
        )}
        {/* the order's to-dos, only while the hub has `task_todos` on (module comment) */}
        {todosOn && <OrderTodos value={todoList} onChange={setTodoList} disabled={sending} testId="composer.todos" />}
        {/* the fields only an agent's start takes: not shown while "To-do only" is chosen */}
        {!todo && (
          <>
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
            {setup !== null && !agentField && (
              <p className="text-xs text-gray-600" data-testid="composer.agent.none">
                {t('combination.composer.none')}
              </p>
            )}
            {setup !== null && agentField && (
              <div className="flex flex-col gap-1">
                <AgentChoice
                  setup={setup}
                  value={agent}
                  current={current}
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
              <InfoField
                info={
                  defaultOrder !== null && (
                    <Info topic={t('model.task.label')} testId="composer.model.info">
                      {defaultOrder}
                    </Info>
                  )
                }
              >
                <ModelChoice
                  list={modelList}
                  value={chosenModel}
                  onChange={setModel}
                  disabled={sending}
                  testId="composer.model"
                />
              </InfoField>
            )}
            {lostLabel !== null && (
              <div className="flex flex-col items-start gap-2" role="alert" data-testid="composer.model.lost">
                <p className="text-sm text-red-900">{t('model.task.lost', { model: lostLabel })}</p>
                <button
                  type="button"
                  className="min-h-11 rounded border border-gray-400 px-4 text-sm"
                  onClick={() => setModel(null)}
                  disabled={sending}
                  data-testid="composer.model.lost.default"
                >
                  {t('model.task.lost.default')}
                </button>
              </div>
            )}
            <ModeChoice value={modes} onChange={setModes} disabled={sending} />
          </>
        )}
        {/* for a to-do too: the choice is made only when the task is opened */}
        <CompactionChoice
          value={early}
          onChange={setEarly}
          disabled={sending}
          orchestrator={orchestrator || (!todo && modes.includes(COORDINATOR))}
          ineffective={!todo && agentRow?.early_compaction === false}
          testId="composer.compaction"
        />
        <div className="flex items-center gap-4">
          <button
            type="submit"
            className="min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50"
            disabled={disabled}
            data-testid="composer.send"
          >
            {online ? t('home.send') : t('home.offline')}
          </button>
          {!todo && <AttachButton attachments={attachments} disabled={sending} testId="composer.attach" />}
          <span className="hidden text-xs text-gray-600 md:inline">{t('home.send.shortcut')}</span>
        </div>
        {status.kind === 'error' && (
          <div
            role="alert"
            className="rounded-lg border border-red-200 bg-red-50 p-4 text-red-900"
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
        {/* the countdown of an agent's start: none for a captured task */}
        {status.kind === 'sending' && !todo && (
          <PreparingPanel startedAt={status.startedAt} assigning={status.assigning} />
        )}
      </form>
      {offerGithub && (
        <div className="flex flex-col gap-2 rounded-lg border border-gray-300 p-4" data-testid="composer.github-hint">
          <p className="text-sm">{t('github.composer.hint')}</p>
          <GithubConnect />
        </div>
      )}
    </div>
  );
}
