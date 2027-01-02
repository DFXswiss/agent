// "Capture task" (E-41, ADR-107 section 7) beside the composer of a workgroup's task list and on the task overview of
// the organization: a button that opens the ticket form (`TicketForm.tsx`) – on the overview with the workgroup to
// capture in (the writable ones, the default first) – and sends it with `POST /v1/tasks` without a prompt: no agent
// starts. The sealed request is kept while the input is unchanged, so "Capture task" after a lost answer repeats the
// same request (same task ID). After the capture the form closes and links the new task. Once a topic is chosen the
// form shows the topic's custom fields - at most ten at a time, beyond that they are searched and the line of the
// chosen ones names every field that holds a value -, and the organization's labels (ADR-455): set ones follow the
// capture as the task's first `task.fields` (a unique text another task of the topic holds is refused before the
// capture).
// While the hub has the feature `task_handling` on (ADR-1012, `HandlingChoice`), the form offers how the task is
// handled, preselected with the organization's choice: "To-do only" captures it as before, with `handling: "todo"`; "One
// session" and "Orchestrator session" send it with its first prompt (title and description) and `handling`, so its
// agent starts at once (`handling.ts` `prepareStarted`, `sendTask`; the same request again after a lost answer). While
// no option is chosen (the preselection is not read, or its read failed) it is captured as a plain to-do, without a
// prompt and without `handling` (the hub stores `todo`): no agent starts that nobody chose.
// "Compact the conversation earlier" (`CompactionChoice`, ADR-5798) goes with the capture as in the composer: a to-do
// keeps the choice for the sessions it gets once it starts.
// While the hub has work management on (ADR-906 sections 2 and 10, WM-18) the form also takes the type and the parent
// (`CaptureWork.tsx`), which follow the capture in one `PUT /v1/tasks/{task}/fields` before the custom values: a
// refusal is said in words and "Save" writes them again, as for the custom values. It is the one capture form "Create" of
// the header opens (`ui/work/CreateDialog.tsx`), preset with the topic of the page (`preset`) and told when it closes
// (`onClosed`). Off, the form is as before.
import { useEffect, useId, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  EMPTY_SET,
  checkUnique,
  type FieldDef,
  inputValue,
  sameSet,
  type TaskFieldSet,
  withLabels,
  withValue,
  writeTaskFields,
} from '../../../core/tasks/fields';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { type Handling, prepareStarted } from '../../../core/tasks/handling';
import { answerInDoubt, type PreparedTask, SendError, sendErrorCode, sendTask } from '../../../core/tasks/send';
import { type PreparedCapture, prepareCapture, putFields, sendCapture } from '../../../core/tasks/tickets';
import type { OwnType } from '../../../core/store/slices/work';
import { type CapturePreset, captureFields, NO_PRESET, offeredLevel } from '../../../core/work/capture';
import { CompactionChoice } from '../../composer/CompactionChoice';
import { HandlingChoice, useHandling } from '../../composer/HandlingChoice';
import { useStore } from '../../hooks/useStore';
import { Info, InfoRow } from '../../calm/Info';
import { useI18n } from '../../i18n';
import { Picker } from '../../lists/Picker';
import { PickerSelect } from '../../lists/PickerSelect';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useWorkOn } from '../../work/hooks';
import {
  CaptureWork,
  captureDatesProblem,
  capturePoints,
  captureSprint,
  EMPTY_WORK,
  type WorkValues,
} from './CaptureWork';
import { FieldInput, FieldLabel, type RawValue, rawOf, useFieldDefs, useLabels, valueError } from './fieldkit';
import { useOrgView } from './hooks';
import { LabelPicker } from './LabelsDialog';
import { EMPTY_VALUES, INPUT, TicketForm, type TicketValues } from './TicketForm';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tickets';
import '../../../core/i18n/lazy/worknav';

const NO_OWN: Readonly<Record<string, OwnType>> = {};

/** One custom field of the chosen topic with its value in the form (a row of the shared `Picker`). */
interface CustomField {
  readonly def: FieldDef;
  readonly value: RawValue;
  readonly onChange: (value: RawValue) => void;
  readonly disabled: boolean;
  readonly id: string;
}

const fieldKey = (field: CustomField): string => field.def.id;
const fieldText = (field: CustomField): string => field.def.name;
/** The name of a field that holds a value: it stays in view while the search hides the field. */
const fieldFilled = (field: CustomField): string | null => (field.value.length > 0 ? field.def.name : null);

function CustomFieldRow({ item: { def, value, onChange, disabled, id } }: RowProps<CustomField>) {
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="tickets.capture.field" data-field={def.id}>
      <FieldLabel multi={def.type === 'multi'} id={id} className="text-sm">
        {def.name}
      </FieldLabel>
      <FieldInput
        def={def}
        value={value}
        onChange={onChange}
        disabled={disabled}
        id={id}
        testId="tickets.capture.field.input"
      />
    </div>
  );
}

interface Kept {
  readonly input: string;
  /** The `handling` the request names (null: none). */
  readonly handling: Handling | null;
  readonly prepared: PreparedCapture | PreparedTask;
  /** The type and parent the form held when the request was sealed: written after the capture, so no part of `input`;
   *  "Try again with the old input" shows them again. */
  readonly work: WorkValues;
}

/** A captured task whose type and parent or custom values the hub has not taken yet: "Save" writes them again. */
interface CapturedWrites {
  readonly row: TaskRow;
  /** Type and parent are written (only the custom values wait). */
  readonly workWritten: boolean;
  /** The code of the refused or lost write of type and parent, else null. */
  readonly workFailed: string | null;
  /** The code of the refused or lost write of the custom values and labels, else null. */
  readonly fieldsFailed: string | null;
}

/**
 * A capture the owner of the form (the button "Create", WM-18) keeps while the form is closed or gone - another
 * organization, Back or Forward, a closed dialog -, with what the form held, so a form opened again starts with it.
 * The one state machine of the draft, driven by the request's own steps in `submit`, whether the form is still mounted
 * or went meanwhile (never by an effect alone, so no window between two steps leaves a stale draft):
 * - gone before the POST (during the uniqueness check or the sealing of the request): nothing is sent and nothing
 *   changes - the submit stops before any request of it goes out (only a form with an owner: the overview's form,
 *   which has none, sends as before);
 * - posted: the request is handed over the moment it goes (`sending`, with its sealed request and task ID); a retry of
 *   a lost request is `sending` again, like a first send;
 * - captured (`POST /v1/tasks` answered): the request is cleared at once, mounted or not - nothing of it is offered
 *   again; while type and parent or custom values still follow, the owner holds only that they are being written
 *   (`writing`, no request), and once they are written nothing (`settled` captured);
 * - refused (a `4xx`, `answerInDoubt` false): cleared - nothing was captured (`settled` refused, with its code);
 * - in doubt (a lost answer): kept (`lost`), so the form finishes it with the same request;
 * - a new task chosen ("Capture as a new task", "Start a new task"): replaced by the new request when it goes;
 * - after the capture, a write of type and parent or of the custom values refused or lost: kept (`captured`), so the
 *   form opened again says that they were not set and "Save" writes them again - as the form does while it stays open;
 *   "Save" hands it over as `writing` again while its writes are on their way.
 * While the draft is `sending` or `writing` the owner offers nothing to finish (`CreateDialog.tsx`: "still being
 * sent", no "Start a new task", Escape ignored), so no second request can go while the first one's outcome is unknown.
 * Every step after the hand-over names its request (`draftTask`, the task ID): the owner takes it only while its draft
 * is still that request's, so a submit still running never writes into a draft a newer form or "Start a new task" owns.
 * A mounted form also hands its state over between requests (its effect), so a dialog that goes then loses nothing.
 */
export interface CaptureDraft {
  readonly state: 'sending' | 'writing' | 'lost' | 'captured';
  readonly wg: string;
  readonly values: TicketValues;
  readonly work: WorkValues;
  readonly custom: Readonly<Record<string, RawValue>>;
  readonly labels: readonly string[];
  /** The sealed request (`sending`, `lost`). */
  readonly kept: Kept | null;
  /** The captured task and what of it waits (`writing`, `captured`). */
  readonly captured: CapturedWrites | null;
}

/** The request a draft is of: the task ID of its sealed request, else of its captured task. */
export function draftTask(draft: CaptureDraft): string {
  return draft.kept?.prepared.taskId ?? draft.captured!.row.task_id;
}

/** How the last capture ended when nothing of it is kept (`onKeep` with null): captured, or refused with its code. */
export type CaptureSettled =
  { readonly outcome: 'captured'; readonly task: string } | { readonly outcome: 'refused'; readonly code: string };

/** The draft of a captured task whose writes wait (`captured`) or are on their way (`writing`). */
function capturedDraft(
  writes: CapturedWrites,
  values: TicketValues,
  work: WorkValues,
  custom: Readonly<Record<string, RawValue>>,
  labels: readonly string[],
  state: 'writing' | 'captured' = 'captured',
): CaptureDraft {
  return { state, wg: writes.row.wg_id, values, work, custom, labels, kept: null, captured: writes };
}

export function CaptureForm({
  org,
  wgs,
  name,
  open: controlledOpen,
  onOpenChange,
  id,
  preset = NO_PRESET,
  onClosed,
  onHolding,
  resume = null,
  onKeep,
  onBusy,
}: {
  /** A capture the owner kept while the form was closed (`lost` or `captured`, never `sending` or `writing`): the form
   *  starts with it. */
  readonly resume?: CaptureDraft | null;
  /** The owner keeps the capture (`CaptureDraft`; null once there is none, with how the request ended when its own
   *  step cleared it): with a request whose answer was lost the form's "Cancel" first says that the task may already be
   *  captured ("Try again" / "Close anyway"), and "Close anyway" leaves it to the owner. A step of a request names it
   *  (`from`, its task ID): the owner takes that step only while its draft is still of that request. */
  readonly onKeep?: (draft: CaptureDraft | null, settled?: CaptureSettled, from?: string) => void;
  /** Told whether a submit runs (from its first check to its last write): the dialog of "Create" then offers no "Start
   *  a new task". */
  readonly onBusy?: (busy: boolean) => void;
  readonly org: string;
  /** The workgroups the user may capture in (`wg:write`), the preselected one first. */
  readonly wgs: readonly string[];
  /** The name of a workgroup (shown when there is a choice). */
  readonly name: (wg: string) => string;
  /** When set, the page head owns the collapsed state and trigger. */
  readonly open?: boolean;
  readonly onOpenChange?: (open: boolean) => void;
  readonly id?: string;
  /** Where the form starts ("Create" of the header, WM-18): the topic chosen at first (the workgroup is the first of
   *  `wgs`, which the caller orders). */
  readonly preset?: CapturePreset;
  /** Called when the form closes: with the task it captured (shown as done), null after a plain "Cancel". */
  readonly onClosed?: (task: string | null) => void;
  /** Told whether the form holds work that a close would lose (`true`): a request on its way, a sealed request kept
   *  for its retry after a lost answer, or a captured task whose fields wait for "Save". The dialog of "Create" then
   *  ignores Escape (WM-18); only the form's own buttons close it. */
  readonly onHolding?: (holding: boolean) => void;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const titleOf = (failed: string) => error(failed).title;
  const wgId = useId();
  const [internalOpen, setInternalOpen] = useState(false);
  const open = controlledOpen ?? internalOpen;
  const setOpen = (next: boolean) => {
    setInternalOpen(next);
    onOpenChange?.(next);
  };
  // a capture whose answer was lost and that the owner kept (`resume`) starts the form as it was
  const [values, setValues] = useState<TicketValues>(
    resume !== null ? resume.values : preset.topic === null ? EMPTY_VALUES : { ...EMPTY_VALUES, topic: preset.topic },
  );
  // type and parent (work management, WM-18): written after the capture, judged by the hub (`core/work/capture.ts`)
  const workOn = useWorkOn();
  const [work, setWork] = useState<WorkValues>(resume?.work ?? EMPTY_WORK);
  // a captured task the owner kept (`captured`): what of it is written, and the write that failed
  const writes = resume?.captured ?? null;
  const [workWritten, setWorkWritten] = useState(writes?.workWritten ?? false);
  const [workLater, setWorkLater] = useState<string | null>(writes?.workFailed ?? null);
  // the chosen type is one the chosen topic's list holds, that list read (`CaptureWork.tsx`)
  const [workChecked, setWorkChecked] = useState(false);
  const ownTypes = useStore((state) => state.work.types[org]?.types ?? NO_OWN, app.store);
  const [chosen, setChosen] = useState(resume?.wg ?? '');
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);
  const [code, setCode] = useState<string | null>(null);
  const [kept, setKept] = useState<Kept | null>(resume?.kept ?? null);
  const [done, setDone] = useState<string | null>(null);
  // whether the task's sessions compact earlier (`CompactionChoice`); a request kept for its retry names its own
  const [early, setEarly] = useState(resume?.kept?.prepared.body.early_compaction ?? true);
  const [custom, setCustom] = useState<Readonly<Record<string, RawValue>>>(resume?.custom ?? {});
  const [labels, setLabels] = useState<readonly string[]>(resume?.labels ?? []);
  // the kept request may have captured the task: its answer was lost (a request that reached no refusal of the hub)
  const [lost, setLost] = useState(resume?.state === 'lost');
  // the error line is about a request whose answer was lost (its words say the task may exist)
  const [codeLost, setCodeLost] = useState(false);
  // the calm question after a lost answer: on "Cancel" with an owner that keeps the request (`cancel`), or on a submit
  // of a changed input (`changed`); it stays while its request is on its way (its buttons only marked busy), so the
  // focus stays on its first button and never falls to the body
  const [asking, setAsking] = useState<'cancel' | 'changed' | null>(null);
  const again = useRef<HTMLButtonElement>(null);
  const main = useRef<HTMLButtonElement>(null);
  const asked = asking !== null;
  const wasAsked = useRef(false);
  const form = useRef<HTMLFormElement>(null);
  // the field the person last edited, where "Back to the form" puts the focus (the title when it is gone)
  const edited = useRef<HTMLElement | null>(null);
  const backed = useRef(false);
  useEffect(() => {
    if (asked) again.current?.focus();
    else if (backed.current) {
      backed.current = false;
      const title = form.current!.querySelector<HTMLElement>('[data-testid="tickets.capture.title"]')!;
      (edited.current?.isConnected ? edited.current : title).focus();
    }
    // the question answered (a refusal, a captured task whose fields wait for "Save"): its focus moves to the form's
    // own button, never to the body
    else if (wasAsked.current && document.activeElement === document.body) main.current?.focus();
    wasAsked.current = asked;
  }, [asked]);
  /** "Back to the form" (and Escape in the question): no request goes; the kept one stays in doubt, so "Cancel" asks
   *  and a changed input asks again. */
  const back = () => {
    backed.current = true;
    setAsking(null);
  };
  const [later, setLater] = useState<string | null>(writes?.fieldsFailed ?? null);
  // the task captured while its custom values and labels are not written yet
  const [captured, setCaptured] = useState<TaskRow | null>(writes?.row ?? null);
  // a close loses work only while a request is on its way, a request in doubt is kept or a captured task waits for
  // "Save": a request the hub refused captured nothing, so Escape closes again
  const holding = busy || (kept !== null && lost) || captured !== null;
  useEffect(() => onHolding?.(holding), [onHolding, holding]);
  useEffect(() => onBusy?.(busy), [onBusy, busy]);
  // whether the form is mounted: the outcome of a request that arrives after the form went (the dialog closed by another
  // organization, a sign-out) reaches only the owner (`onKeep`), never the form's state
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  /** A state update that only a mounted form takes (`alive`). */
  const whileMounted = (update: () => void) => {
    if (alive.current) update();
  };
  // between requests the mounted form hands its state over (`CaptureDraft`): a captured task whose writes wait, or the
  // request whose answer was lost with the workgroup and values it was sealed from (its input); while a request is on
  // its way the owner holds it already, and the request's own steps decide (`submit`)
  useEffect(() => {
    if (onKeep === undefined || busy) return;
    if (captured !== null) {
      const waits = { workWritten, workFailed: workLater, fieldsFailed: later };
      onKeep(capturedDraft({ row: captured, ...waits }, values, work, custom, labels));
      return;
    }
    // only a request whose answer was lost: one the hub refused captured nothing
    if (kept === null || !lost) return onKeep(null);
    const [wg, sealed] = JSON.parse(kept.input) as [string, TicketValues];
    onKeep({ state: 'lost', wg, values: sealed, work, custom, labels, kept, captured: null });
  }, [onKeep, busy, kept, lost, work, custom, labels, captured, values, workWritten, workLater, later]);
  // a sub-task takes its parent's topic (WM-03): with a parent chosen the topic field shows it and cannot change
  const level = offeredLevel(work.type, ownTypes);
  const lockTopic = workOn && level === 'subtask' && work.parent !== null;
  const shown: TicketValues = lockTopic ? { ...values, topic: work.parent!.topic_id ?? '' } : values;
  // a sub-task always has a parent: it is not captured without one
  const parentMissing = workOn && level === 'subtask' && work.parent === null;
  // type and parent go only as a combination the topic's list allows: not while it is read or after a failed read
  const workUnchecked = workOn && !workWritten && !workChecked;
  // the dates go only in an order the hub takes (WM-22, `CaptureWork.tsx`): no capture while the start is after the due
  const datesBad = workOn && !workWritten && captureDatesProblem(work) !== null;
  // the story points go only as a whole number from 0 to 999 (WM-21, `CaptureWork.tsx`)
  const pointsBad = workOn && !workWritten && capturePoints(work) === undefined;
  const workBlocked = parentMissing || datesBad || pointsBad;
  const defs = useFieldDefs(org, shown.topic === '' ? null : shown.topic);
  const known = useLabels(org);
  const { state, userId } = useOrgView(org);
  const handling = useHandling(org);
  // the `handling` the request names: the choice, else the preselection once read, else none (module comment)
  const sent = handling.on ? handling.value : null;
  // a capture the owner gave back (`resume`) shows the handling its request was sealed with: the field says what
  // "Capture task" sends, and the same request goes again (not the organization's preselection, a new task)
  const restore = resume?.kept?.handling ?? null;
  const { choose } = handling;
  useEffect(() => {
    if (restore !== null) choose(restore);
  }, [choose, restore]);
  if (wgs.length === 0) return null;
  // the captured task keeps the workgroup, title, topic and the other ticket fields it was captured with: once captured
  // (its values failed), only the custom values and labels can change before "Save" writes them again
  const wg = captured !== null ? captured.wg_id : wgs.includes(chosen) ? chosen : wgs[0]!;
  const fixed = busy || captured !== null;
  const fields = defs.filter((def) => def.archived !== true);
  /** The custom values of the form as a set (`request_invalid` for a value that does not fit). */
  const customSet = (): TaskFieldSet => {
    let set: TaskFieldSet = withLabels(EMPTY_SET, labels);
    for (const def of fields) {
      const raw = custom[def.id];
      if (raw !== undefined) set = withValue(set, def.id, inputValue(def, raw));
    }
    return set;
  };
  /** Sends the form. After a lost answer, `old` sends the kept request as it was (the form shows its input again) and
   *  `fresh` captures the input as a new task; without either a changed input asks first (`asking` `changed`). */
  const submit = async (choice: 'old' | 'fresh' | null = null) => {
    // a second submit while one is on its way (a double click, Enter twice) starts nothing: `busy` disables the button
    // only after the next render, the ref at once
    if (sending.current || workUnchecked || workBlocked) return;
    // the kept request as it was: its workgroup and values
    const old = choice === 'old' && kept !== null ? (JSON.parse(kept.input) as [string, TicketValues]) : null;
    const wgSent = old?.[0] ?? wg;
    const values = old?.[1] ?? shown;
    const input = old !== null ? kept!.input : JSON.stringify([wgSent, values]);
    // the type and parent that follow the capture: the kept request's with the old input
    const workSent = old !== null ? kept!.work : work;
    // "Capture as a new task" is a new request whatever the input is now (also an input put back to the old one)
    const same =
      old !== null ||
      (choice !== 'fresh' &&
        kept?.input === input &&
        (kept.prepared.body.early_compaction ?? true) === early &&
        (kept.handling === sent || (kept.handling === null && !handling.picked)));
    // a changed input after a lost answer is never sent as a new task unasked: the question first
    if (captured === null && kept !== null && lost && !same && choice === null) {
      setAsking('changed');
      return;
    }
    sending.current = true;
    if (old !== null) {
      setChosen(old[0]);
      setValues(old[1]);
      setWork(kept!.work);
      setEarly(kept!.prepared.body.early_compaction ?? true);
      // the handling the kept request was sealed with; none chosen then is none chosen now (the preselection shows)
      choose(kept!.handling);
    }
    setBusy(true);
    setCode(null);
    setLater(null);
    setWorkLater(null);
    // whether this submit kept a request (`kept`), and whether that request went to the hub: only then can its answer be
    // lost (`answerInDoubt`)
    let keptNow = false;
    let posted = false;
    // the request handed to the owner when it went (`CaptureDraft` `sending`)
    let handed: CaptureDraft | null = null;
    // whether this submit captured the task: the question is answered then (once the form is no longer busy, so its
    // focus can move to the form's own button)
    let landed = false;
    try {
      const set = customSet();
      // a unique text another task of the topic holds is refused before the task is captured
      for (const def of fields) {
        const value = set.values[def.id];
        if (def.unique !== true || typeof value !== 'string') continue;
        // the workgroups to check are unknown (no usable log of the org): refused, never captured unchecked
        if (state === null || userId === null) throw new SendError('unique_unchecked');
        const wgsOfOrg = readableWorkgroups(state, userId);
        // a task captured already (its values failed before) does not count as a holder of its own value
        await checkUnique(app.tasks, {
          wgs: wgsOfOrg,
          topic: values.topic,
          field: def.id,
          value,
          task: captured?.task_id ?? null,
        });
      }
      // a task captured already (its values failed before) is not captured a second time
      let row = captured;
      // the request sealed for the capture (none for a task captured already)
      let prepared: PreparedCapture | PreparedTask | null = null;
      if (row === null) {
        const ticket = {
          org,
          wg: wgSent,
          meta: values,
          urgency: values.urgency,
          assigneeId: values.assignee === '' ? null : values.assignee,
          topicId: values.topic === '' ? null : values.topic,
          earlyCompaction: early,
        };
        // a to-do captured without `handling` stays the same request once the preselection is read (no second task
        // after a lost answer); only a choice of the person makes a new one (a request the owner kept and gave back,
        // `resume`, has its handling restored above), and after a lost answer only with the person's word (`fresh`)
        prepared = same
          ? kept!.prepared
          : sent === null || sent === 'todo'
            ? // a to-do: "To-do only" names its handling; nothing chosen (or the feature off) names none, nothing starts
              await prepareCapture(app.tasks, { ...ticket, ...(sent === 'todo' && { handling: sent }) })
            : // "One session" or "Orchestrator session": started with its first prompt
              await prepareStarted(app.tasks, { ...ticket, handling: sent });
      }
      // a form with an owner (the dialog of "Create") gone before any request of this submit went out (during the
      // uniqueness check or the sealing): nothing is sent, nothing is kept - the owner's draft stays as it was
      // (`CaptureDraft`); a form without one (the task overview, a workgroup's list) sends as before
      if (onKeep !== undefined && !alive.current) return;
      if (row === null) {
        const request = prepared!;
        const sealed: Kept = {
          input,
          handling: same ? kept!.handling : sent,
          prepared: request,
          work: same ? kept!.work : work,
        };
        setKept(sealed);
        keptNow = true;
        // posted: the owner holds the request from the moment it goes (`CaptureDraft`), so a form that goes before its
        // answer (another organization, Back or Forward) leaves it there with its task ID
        handed = {
          state: 'sending',
          wg: wgSent,
          values,
          work: sealed.work,
          custom,
          labels,
          kept: sealed,
          captured: null,
        };
        onKeep?.(handed);
        // a task with its first prompt is sent like the composer's (the device step first); a to-do is captured
        const posting = () => {
          posted = true;
        };
        const send = async (): Promise<TaskRow> => {
          if ('prompt' in request) return (await sendTask(app.tasks, request, { onPosting: posting })).task;
          posting();
          return sendCapture(app.tasks, request);
        };
        row = await send();
        // captured: the request is let go at once, mounted or not - nothing of it is offered again
        whileMounted(() => {
          setKept(null);
          setLost(false);
          landed = true;
          setCaptured(row);
        });
      }
      const task = row;
      // every later step names its request: the owner takes it only while its draft is still of this request
      const from = task.task_id;
      /** A write after the capture failed: the owner keeps it at once as a captured task whose writes wait
       *  (`CaptureDraft` `captured`), mounted or not - never left to the effect, which a form that goes in the same
       *  commit never runs -, and a mounted form also says it. */
      const writeFailed = (waits: Omit<CapturedWrites, 'row'>, say: () => void) => {
        onKeep?.(capturedDraft({ row: task, ...waits }, values, workSent, custom, labels), undefined, from);
        whileMounted(say);
      };
      // type and parent follow in one write of the hub fields (WM-18); the form keeps them until the hub took them, so
      // a refusal loses nothing and "Save" writes them again - also after another choice
      let workDone = workWritten;
      const hubFields =
        workOn && !workWritten
          ? captureFields(
              workSent.type,
              workSent.parent?.task_id ?? null,
              {
                start: workSent.start ? workSent.start : null,
                due: workSent.due ? workSent.due : null,
              },
              {
                sprint: captureSprint(workSent, offeredLevel(workSent.type, ownTypes)),
                points: capturePoints(workSent) ?? null,
              },
            )
          : {};
      // the owner holds the captured task while its writes are on their way (`writing`), never its request again
      if (Object.keys(hubFields).length > 0 || !sameSet(set, EMPTY_SET)) {
        const waits = { workWritten, workFailed: null, fieldsFailed: null };
        onKeep?.(capturedDraft({ row, ...waits }, values, workSent, custom, labels, 'writing'), undefined, from);
      }
      if (Object.keys(hubFields).length > 0) {
        try {
          await putFields(app.tasks, row, hubFields);
          workDone = true;
          whileMounted(() => setWorkWritten(true));
        } catch (failure) {
          const failed = sendErrorCode(failure);
          writeFailed({ workWritten: false, workFailed: failed, fieldsFailed: null }, () => setWorkLater(failed));
          return;
        }
      }
      // the custom values and labels follow as the task's first `task.fields`; the form keeps them until they are
      // written, so a failure loses nothing and "Save" writes them again
      if (!sameSet(set, EMPTY_SET)) {
        try {
          await writeTaskFields(app.tasks, row, set);
        } catch (failure) {
          const failed = sendErrorCode(failure);
          writeFailed({ workWritten: workDone, workFailed: null, fieldsFailed: failed }, () => setLater(failed));
          return;
        }
      }
      // every write is in: nothing of this capture is left with the owner, mounted or not
      onKeep?.(null, { outcome: 'captured', task: row.task_id }, from);
      if (!alive.current) return;
      setCaptured(null);
      setValues(EMPTY_VALUES);
      setWork(EMPTY_WORK);
      setWorkWritten(false);
      setCustom({});
      setLabels([]);
      setEarly(true);
      setOpen(false);
      setDone(row.task_id);
      onClosed?.(row.task_id);
    } catch (failure) {
      // a failure before a request was kept (a check of the form, a unique value) says its own words, never the lost
      // answer's, also while an earlier request is in doubt. Only a refusal of the hub captured nothing
      // (`answerInDoubt`); the same request whose answer was lost before stays in doubt, a new one ("Capture as a new
      // task") is judged by its own answer.
      const doubt = keptNow && (answerInDoubt(failure, posted) || (same && lost));
      // the request's own step tells the owner, mounted or not: in doubt it keeps it (`lost`), refused it lets it go
      if (handed !== null) {
        const from = draftTask(handed);
        if (doubt) onKeep?.({ ...handed, state: 'lost' }, undefined, from);
        else onKeep?.(null, { outcome: 'refused', code: sendErrorCode(failure) }, from);
      }
      whileMounted(() => {
        setCode(sendErrorCode(failure));
        if (keptNow) {
          setLost(doubt);
          // a question stays while its request is in doubt: "Try again" sends it once more; else it is answered
          setAsking((now) => (now === null || !doubt ? null : 'cancel'));
        }
        setCodeLost(doubt);
      });
    } finally {
      sending.current = false;
      whileMounted(() => {
        if (landed) setAsking(null);
        setBusy(false);
      });
    }
  };
  /** "Cancel" (and "Close anyway"): the form closes; a request kept for its retry stays with the form - or with the
   *  owner that keeps it (`onKeep`). */
  const close = () => {
    // a task captured already stays captured (without the values that failed): it is shown as done, and the form starts
    // empty next time (its input belongs to that task)
    if (captured !== null) {
      setDone(captured.task_id);
      setValues(EMPTY_VALUES);
      setCustom({});
      setLabels([]);
      setEarly(true);
      setCode(null);
    }
    setAsking(null);
    setWork(EMPTY_WORK);
    setWorkWritten(false);
    setWorkLater(null);
    setCaptured(null);
    setLater(null);
    setOpen(false);
    onClosed?.(captured?.task_id ?? null);
  };
  const completed = done !== null && (
    <p className="flex flex-wrap items-center gap-2 text-sm" role="status" data-testid="tickets.capture.done">
      <span>{t('tickets.capture.done')}</span>
      <Link
        className="flex min-h-11 items-center text-blue-800 underline"
        to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(done)}`}
        data-testid="tickets.capture.show"
      >
        {t('tickets.capture.show')}
      </Link>
    </p>
  );
  if (!open) {
    if (controlledOpen !== undefined) return <>{completed}</>;
    return (
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="min-h-11 rounded border border-blue-700 px-4 text-blue-800"
          onClick={() => {
            setOpen(true);
            setDone(null);
          }}
          data-testid="tickets.capture.open"
        >
          {t('tickets.capture.open')}
        </button>
        {completed}
      </div>
    );
  }
  return (
    <>
      {completed}
      <form
        id={id}
        className="flex flex-col gap-4 rounded-lg border border-gray-200 bg-white p-4"
        aria-labelledby={`${wgId}-heading`}
        // the fields' own check says why a value does not fit (the browser's would block silently)
        noValidate
        ref={form}
        // the field the person edits last (`edited`)
        onChange={(event) => {
          edited.current = event.target as HTMLElement;
        }}
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
        data-testid="tickets.capture"
      >
        <InfoRow
          info={
            <Info topic={t('tickets.capture.heading')} testId="tickets.capture.info">
              {t('tickets.capture.heading.info')}
            </Info>
          }
        >
          <h2 id={`${wgId}-heading`} className="font-semibold">
            {t('tickets.capture.heading')}
          </h2>
        </InfoRow>
        {handling.on && (
          <HandlingChoice
            value={handling.value}
            onChange={handling.choose}
            disabled={fixed}
            failed={handling.failed}
            onRetry={handling.retry}
            capture
            testId="tickets.capture.handling"
          />
        )}
        {wgs.length > 1 && (
          <div className="flex flex-col gap-1">
            <label htmlFor={wgId} className="text-sm font-medium">
              {t('tickets.field.workgroup')}
            </label>
            <PickerSelect
              id={wgId}
              className={INPUT}
              options={wgs.map((id) => ({ value: id, label: name(id) }))}
              value={wg}
              disabled={fixed}
              onChange={(next) => {
                setChosen(next);
                // a tree lives in one workgroup: a parent of another workgroup does not fit
                if (work.parent !== null) setWork({ ...work, parent: null });
              }}
              testId="tickets.capture.wg"
            />
          </div>
        )}
        <TicketForm
          org={org}
          wgs={[wg]}
          values={shown}
          onChange={(next) => {
            // a sprint is one of the topic's boards (WM-21): another topic clears it, the hub would refuse it
            if (next.topic !== values.topic && (work.sprint ?? '') !== '') setWork({ ...work, sprint: '' });
            setValues(next);
          }}
          disabled={fixed}
          prefix="tickets.capture"
          {...(lockTopic && { lockTopic: t('worknav.capture.topic-locked') })}
        />
        {workOn && (
          <CaptureWork
            org={org}
            wg={wg}
            topic={shown.topic}
            values={work}
            onChange={setWork}
            disabled={busy || workWritten}
            onChecked={setWorkChecked}
          />
        )}
        <CompactionChoice
          value={early}
          onChange={setEarly}
          disabled={fixed}
          orchestrator={sent === 'orchestrator'}
          testId="tickets.capture.compaction"
        />
        {captured !== null && (
          <p className="text-sm text-gray-700" role="status" data-testid="tickets.capture.captured">
            {t('ticketing.capture.captured')}
          </p>
        )}
        {fields.length > 0 && (
          // the rows stand in two columns; the search, the line of the filled fields and the note span both
          <fieldset
            className="grid grid-cols-1 gap-4 sm:grid-cols-2 [&>*]:col-span-full"
            data-testid="tickets.capture.custom"
          >
            <legend className="text-sm font-medium">{t('ticketing.custom.heading')}</legend>
            <Picker
              // the search belongs to the fields of one topic: another topic starts without it
              key={shown.topic}
              items={fields.map((def): CustomField => ({
                def,
                value: custom[def.id] ?? rawOf(def, undefined),
                onChange: (raw) => setCustom({ ...custom, [def.id]: raw }),
                disabled: busy,
                id: `${wgId}-${def.id}`,
              }))}
              getKey={fieldKey}
              text={fieldText}
              Row={CustomFieldRow}
              testId="tickets.capture.fields"
              label={t('ticketing.custom.search')}
              chosen={fieldFilled}
            />
          </fieldset>
        )}
        {known.some((label) => !label.archived) && (
          <div className="flex flex-col gap-1">
            <span className="text-sm font-medium">{t('ticketing.labels.heading')}</span>
            <LabelPicker
              labels={known}
              chosen={labels}
              onChange={setLabels}
              disabled={busy}
              testId="tickets.capture.labels"
            />
          </div>
        )}
        {later !== null && (
          <p className="text-sm text-red-800" role="alert" data-testid="tickets.capture.fields-error" data-code={later}>
            {/* the cause by name, as on the task page: too many labels, a text that does not fit, an older hub */}
            {t('ticketing.capture.fields-failed', {
              reason:
                later === 'labels_too_many' || later === 'text_invalid' || later === 'ticketing_unsupported'
                  ? valueError(t, titleOf, later)
                  : error(later).title,
            })}
          </p>
        )}
        {workLater !== null && (
          <p
            className="text-sm text-theme-danger-text"
            role="alert"
            data-testid="tickets.capture.work-error"
            data-code={workLater}
          >
            {/* the hub's refusal of the type or the parent in words (`409 conflict` `hierarchy`, `400` at a field) */}
            {t(workLater === 'conflict' ? 'worknav.capture.work-hierarchy' : 'worknav.capture.work-failed', {
              reason: error(workLater).title,
            })}
          </p>
        )}
        {code !== null && (
          <p
            className="text-sm text-red-800"
            role="alert"
            data-testid="tickets.capture.error"
            data-code={code}
            data-lost={codeLost}
          >
            {/* a lost answer is said as what it is: the task may exist already, never "could not be captured" */}
            {codeLost
              ? t('worknav.capture.lost-failed', { reason: error(code).title })
              : valueError(t, titleOf, code, {
                  invalid: 'tickets.capture.invalid',
                  failed: 'tickets.capture.failed',
                })}
          </p>
        )}
        {asking !== null ? (
          // the request's answer was lost: the task may be captured already. `cancel`: "Try again" sends the same
          // request (no second task), "Close anyway" closes (an owner offers to finish it when the form opens again);
          // `changed`: the input changed since, "Try again with the old input" sends the kept request as it was,
          // "Capture as a new task" captures the changed input as a second task. While a request is on its way the
          // question stays, its buttons only marked busy, so the focus stays in it. "Back to the form" (and Escape) leaves
          // it without a send - also while it cannot send - and the request stays in doubt.
          <div
            className="flex flex-col gap-2"
            onKeyDown={(event) => {
              if (event.key !== 'Escape') return;
              // never a send, never a close: back to the form (the dialog's own Escape does not see it)
              event.stopPropagation();
              if (!busy) back();
            }}
            data-testid="tickets.capture.lost"
            data-kind={asking}
          >
            <p className="text-sm" role="alert" data-testid="tickets.capture.lost.text">
              {t(asking === 'cancel' ? 'worknav.capture.lost' : 'worknav.capture.changed')}
            </p>
            {/* a send waits for what the form needs first: never a button that silently does nothing */}
            {(workUnchecked || workBlocked) && (
              <p className="text-sm" role="status" data-testid="tickets.capture.lost.blocked">
                {t(
                  parentMissing
                    ? 'worknav.capture.blocked-parent'
                    : datesBad
                      ? 'timeline.dates.problem.blocked'
                      : pointsBad
                        ? 'backlog.field.points.blocked'
                        : 'worknav.capture.blocked-types',
                )}
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <button
                ref={again}
                type="button"
                className="min-h-11 rounded bg-blue-700 px-4 text-white aria-disabled:opacity-50"
                aria-disabled={busy || workUnchecked || workBlocked}
                onClick={() => void submit('old')}
                data-testid="tickets.capture.lost.retry"
              >
                {t(asking === 'cancel' ? 'worknav.retry' : 'worknav.capture.changed-old')}
              </button>
              <button
                type="button"
                className="min-h-11 rounded border border-gray-300 px-4 aria-disabled:opacity-50"
                aria-disabled={busy || (asking === 'changed' && (workUnchecked || workBlocked))}
                onClick={() => {
                  if (busy) return;
                  if (asking === 'cancel') close();
                  else void submit('fresh');
                }}
                data-testid="tickets.capture.lost.close"
              >
                {t(asking === 'cancel' ? 'worknav.capture.lost-close' : 'worknav.capture.changed-new')}
              </button>
              <button
                type="button"
                className="min-h-11 rounded border border-gray-300 px-4 aria-disabled:opacity-50"
                aria-disabled={busy}
                onClick={() => {
                  if (!busy) back();
                }}
                data-testid="tickets.capture.lost.back"
              >
                {t('worknav.capture.back')}
              </button>
            </div>
          </div>
        ) : (
          <div className="flex flex-wrap gap-2">
            <button
              ref={main}
              type="submit"
              className="min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50"
              disabled={busy || values.title.trim() === '' || workBlocked || workUnchecked}
              data-testid="tickets.capture.submit"
            >
              {t(captured !== null ? 'ticketing.capture.save' : 'tickets.capture.submit')}
            </button>
            <button
              type="button"
              className="min-h-11 rounded border border-gray-300 px-4"
              disabled={busy}
              onClick={() => {
                // with an owner that keeps it, a request whose answer was lost is never dropped silently: ask first
                if (onKeep !== undefined && kept !== null && lost) setAsking('cancel');
                else close();
              }}
              data-testid="tickets.capture.cancel"
            >
              {t('tickets.capture.cancel')}
            </button>
          </div>
        )}
      </form>
    </>
  );
}
