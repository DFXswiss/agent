// What the list page of the audit (`AuditScreen.tsx`) and the task tab "Audit" (`AuditTab.tsx`: the task filter fixed,
// the first ten rows and the link to the list page) share (06-web.md section 9.2): the rows with their names, the
// filter card, the cells of a row and the verification of the chain.
// Filters action (an action or a group), actor, workgroup, task, session, "On behalf of" (the person whose instruction
// an agent followed) and time live in the URL query, so a view can be linked; they apply on "Apply" and the hub
// applies every one of them, the time window too (rule E-58). Rows are newest
// first, or on the list page the oldest first (`?sort=oldest`, the hub's order; an older hub knows none), with the
// kit's log time (`TimeLabel` `log`: local HH:MM:SS, the date in front when not today), the actor's display name – an
// agent actor as "Main agent <name> #42 on behalf of <person>" / "Subagent #42.1 of <name> #42 on behalf of <person>"
// (section 4.0a; the name when the task's name is in the store, else the handle) –, action, result, the decrypted names
// of target, workgroup, task and device where the client has them, and a link to the referenced event. The list page
// reads on with the hub's cursor while it is scrolled. Admins verify the chain (`GET /v1/orgs/{org}/audit/verify`) and
// see the result as the hub stored it (ADR-1191): the hub's `state` (intact, not every row verified yet, broken, broken
// at the row of `broken_seq`), the last verified row with its time, the rows not verified yet, the newest re-check from
// row 1, the head and the newest checkpoint. When the hub proves the chain from a signed anchor (`proof` `from_anchor`,
// ADR-063 section 6), the page says so with the anchor's row and time, and its re-check line names the anchor's row as
// where re-checks start instead of row 1 (the stored re-check it shows may have started before the anchor).
//
// In the DFX Work design the filters are one card; a row names the action, its result as the ring with its word, the
// time, then actor, target, workgroup and details (the card table of the task tab leaves these out on a phone). No
// head of a column orders the rows: the two orders are the hub's, and a loaded part of the log is none to order. An ID
// the page has no name for is shortened (`ShortId`: eight characters in the monospace, the whole ID on hover and to
// copy), never a raw UUID in the text. "Verify chain" is the tool of the page's head, its answer above the rows.
import { type FormEvent, type ReactNode, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { SORT_KEY } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { loadAgents } from '../../../core/agents/list';
import { type AgentActor, agentActor } from '../../../core/monitoring/actors';
import { type HubView, NEWEST, OLDEST } from '../../../core/lists/view';
import type { ListPaging } from '../../../core/lists/window';
import { AGENT_NAME_KIND } from '../../../core/agents/naming';
import '../../../core/i18n/lazy/mainagent';
import {
  ACTION_GROUPS,
  type AuditActors,
  actorName,
  agentMarker,
  type AuditFilters,
  type AuditNames,
  type AuditRow,
  AUDIT_ACTIONS,
  eventLink,
  filterQuery,
  isUuid,
  NO_FILTERS,
  parseFilters,
  targetName,
  type VerifyResult,
  type VerifyState,
} from '../../../core/monitoring/audit';
import { DEVICE, USER } from '../../../core/log/state';
import { DEVICE_PROFILE, selectDeviceLabels } from '../../../core/org/devices';
import { auditView, loadAudit, verifyAudit, verifyState, viewKey } from '../../../core/store/slices/audit';
import { TITLE_KIND } from '../../../core/tasks/directory';
import { titles as pullTitles } from '../../../core/tasks/list';
import { pullOnce } from '../../../core/tasks/pull';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { type PickerOption, PickerSelect } from '../../lists/PickerSelect';
import type { RowAttributes, RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useWorkTasksOf } from '../../work/hooks';
import { Card } from '../../calm/Card';
import type { SortDef } from '../../calm/FullListPage';
import { asGiven } from '../../calm/orders';
import { ListFailed } from '../../calm/ReadState';
import type { Column } from '../../calm/ResponsiveTable';
import { SHORT_ID, ShortId } from '../../calm/ShortId';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import { TimeSentence } from '../../calm/TimeSentence';
import type { Tone } from '../../calm/tone';
import { BUTTON } from '../members/ActionDialog';
import { Dialog } from '../members/Dialog';
import { PAGE } from '../members/lists';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { knownPersonName, NoName, personName } from '../../names/names';
import { supportText } from '../../names/support';
import { authorsOf, ensureMarks, supportName } from '../../../core/support/names';
import { loadOrgSupport } from '../../../core/support/people';
import { agentLabelsSelector, agentNamesSelector, agentsOf, agentTasksOf, tasksOf, titlesSelector } from './select';
import '../../../core/i18n/lazy/names';

const pad = (value: number) => String(value).padStart(2, '0');

/** Unix ms as the value of a `datetime-local` input (local time, seconds). */
export function localInput(ms: number | null): string {
  if (ms === null) return '';
  const d = new Date(ms);
  const date = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  return `${date}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** The value of a `datetime-local` input as unix ms (local time), null when empty or invalid. */
export function fromLocalInput(text: string): number | null {
  const ms = text === '' ? Number.NaN : new Date(text).getTime();
  return Number.isNaN(ms) ? null : ms;
}

interface Draft {
  readonly action: string;
  readonly actor: string;
  readonly wg: string;
  readonly task: string;
  readonly session: string;
  readonly on_behalf_of: string;
  readonly from: string;
  readonly to: string;
}

const draftOf = (filters: AuditFilters): Draft => ({
  action: filters.action ?? '',
  actor: filters.actor ?? '',
  wg: filters.wg ?? '',
  task: filters.task ?? '',
  session: filters.session ?? '',
  on_behalf_of: filters.on_behalf_of ?? '',
  from: localInput(filters.from),
  to: localInput(filters.to),
});

/** The typed fields of the draft that are not well-formed (they block "Apply"); a `datetime-local` input only ever
 *  holds a valid time or nothing, and the action is a choice of known ones or the well-formed one of a link. */
function invalidFields(draft: Draft): string[] {
  const bad: string[] = [];
  for (const name of ['task', 'session'] as const) if (draft[name] !== '' && !isUuid(draft[name])) bad.push(name);
  return bad;
}

const filtersOf = (draft: Draft): AuditFilters => ({
  action: draft.action === '' ? null : draft.action,
  actor: draft.actor === '' ? null : draft.actor,
  wg: draft.wg === '' ? null : draft.wg,
  task: draft.task === '' ? null : draft.task,
  session: draft.session === '' ? null : draft.session,
  on_behalf_of: draft.on_behalf_of === '' ? null : draft.on_behalf_of,
  from: fromLocalInput(draft.from),
  // "until" names a whole second: every row within it is included
  to: draft.to === '' ? null : fromLocalInput(draft.to)! + 999,
});

/** The spans of the periods of the filter card. */
const PERIOD_MS: Readonly<Record<string, number>> = { day: 86_400_000, week: 7 * 86_400_000, month: 30 * 86_400_000 };

interface Option {
  readonly id: string;
  readonly name: string;
}

function Filters(props: {
  readonly filters: AuditFilters;
  readonly fixedTask: boolean;
  readonly actors: readonly Option[];
  readonly people: readonly Option[];
  readonly workgroups: readonly Option[];
  readonly onApply: (filters: AuditFilters) => void;
}) {
  const { t } = useI18n();
  const [draft, setDraft] = useState(() => draftOf(props.filters));
  const query = filterQuery(props.filters);
  // a new URL from elsewhere (back button, a link) replaces the draft; the form's own "Apply" keeps what is typed
  const applied = useRef(query);
  useEffect(() => {
    if (query !== applied.current) setDraft(draftOf(parseFilters(new URLSearchParams(query))));
    applied.current = query;
  }, [query]);
  const apply = (next: AuditFilters) => {
    applied.current = filterQuery(next);
    props.onApply(next);
  };
  const ids = { base: useId() };
  const bad = invalidFields(draft);
  const [period, setPeriod] = useState('');
  // the further filters are open while one of them is set (a link may name them), and stay open while the person keeps
  // them open: clearing the last of them never closes the part under the person's hands
  const [kept, setKept] = useState(false);
  const moreOpen =
    kept ||
    draft.on_behalf_of !== '' ||
    draft.session !== '' ||
    draft.from !== '' ||
    draft.to !== '' ||
    (!props.fixedTask && draft.task !== '');
  // the design's filter card: a field applies on change, as soon as every typed field is well-formed
  const set = (name: keyof Draft, value: string) => {
    const next = { ...draft, [name]: value };
    setDraft(next);
    if (invalidFields(next).length === 0) apply(filtersOf(next));
  };
  const look = (name: keyof Draft) =>
    `min-h-11 w-full min-w-0 rounded-[10px] border px-3 text-sm ${bad.includes(name) ? 'border-red-700' : 'border-gray-300'}`;
  const field = (name: keyof Draft) => ({
    id: `${ids.base}-${name}`,
    value: draft[name],
    'aria-invalid': bad.includes(name),
    className: look(name),
    'data-testid': `audit.filter.${name}`,
    onChange: (event: { target: { value: string } }) => set(name, event.target.value),
  });
  const choice = (name: keyof Draft, all: string, options: readonly PickerOption[]) => (
    <PickerSelect
      id={`${ids.base}-${name}`}
      className={look(name)}
      options={[{ value: '', label: all }, ...options]}
      value={draft[name]}
      onChange={(value) => set(name, value)}
      invalid={bad.includes(name)}
      testId={`audit.filter.${name}`}
    />
  );
  const named = (options: readonly Option[]) => options.map((item) => ({ value: item.id, label: item.name }));
  const label = (name: keyof Draft) => (
    <label htmlFor={`${ids.base}-${name}`} className="text-sm font-medium">
      {t(`audit.filter.${name}`)}
    </label>
  );
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (bad.length === 0) apply(filtersOf(draft));
  };
  // the period of the prototype's filter card: the last day, week or month up to now, as the time window "from"
  const choosePeriod = (value: string) => {
    setPeriod(value);
    const span = PERIOD_MS[value];
    const next = { ...draft, from: span === undefined ? '' : localInput(Date.now() - span), to: '' };
    setDraft(next);
    if (invalidFields(next).length === 0) apply(filtersOf(next));
  };
  const actions = [...ACTION_GROUPS, ...AUDIT_ACTIONS];
  const cell = 'flex min-w-0 flex-col gap-1';
  return (
    <form className="flex min-w-0 flex-col gap-4" onSubmit={submit} data-testid="audit.filters">
      <div className="grid min-w-0 grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className={cell}>
          {label('actor')}
          {choice('actor', t('audit.filter.anyone'), named(props.actors))}
        </div>
        <div className={cell}>
          {label('action')}
          {/* an action of a link that is no known one stays chosen */}
          {choice(
            'action',
            t('audit.filter.all'),
            [...(draft.action !== '' && !actions.includes(draft.action) ? [draft.action] : []), ...actions].map(
              (action) => ({ value: action, label: action }),
            ),
          )}
        </div>
        <div className={cell}>
          {label('wg')}
          {choice('wg', t('audit.filter.all'), named(props.workgroups))}
        </div>
        <div className={cell}>
          <label htmlFor={`${ids.base}-period`} className="text-sm font-medium">
            {t('audit.filter.period')}
          </label>
          <select
            id={`${ids.base}-period`}
            className="min-h-11 w-full min-w-0 rounded-[10px] border border-gray-300 px-3 text-sm"
            value={period}
            onChange={(event) => choosePeriod(event.target.value)}
            data-testid="audit.filter.period"
          >
            <option value="">{t('audit.filter.all')}</option>
            <option value="day">{t('audit.filter.period.day')}</option>
            <option value="week">{t('audit.filter.period.week')}</option>
            <option value="month">{t('audit.filter.period.month')}</option>
          </select>
        </div>
      </div>
      {/* the further filters of the hub (a person an agent acted for, a task, a session, an exact time window) stay
          one step away, as the prototype's "More filters" */}
      <details
        className="min-w-0"
        open={moreOpen}
        onToggle={(event) => setKept(event.currentTarget.open)}
        data-testid="audit.filter.more"
      >
        <summary className="inline-flex min-h-11 cursor-pointer items-center text-sm font-medium">
          {t('audit.filter.more')}
        </summary>
        <div className="grid min-w-0 grid-cols-1 gap-4 pt-2 sm:grid-cols-2 lg:grid-cols-4">
          <div className={cell}>
            {label('on_behalf_of')}
            {choice('on_behalf_of', t('audit.filter.anybody'), named(props.people))}
          </div>
          {!props.fixedTask && (
            <div className={cell}>
              {label('task')}
              <input {...field('task')} autoComplete="off" />
            </div>
          )}
          <div className={cell}>
            {label('session')}
            <input {...field('session')} autoComplete="off" />
          </div>
          <div className={cell}>
            {label('from')}
            <input {...field('from')} type="datetime-local" step={1} />
          </div>
          <div className={cell}>
            {label('to')}
            <input {...field('to')} type="datetime-local" step={1} />
          </div>
        </div>
      </details>
      {filterQuery(props.fixedTask ? { ...props.filters, task: null } : props.filters) !== '' && (
        <div className="flex items-end gap-2">
          <button
            type="button"
            className={BUTTON}
            onClick={() => {
              setDraft(draftOf(NO_FILTERS));
              setPeriod('');
              apply(NO_FILTERS);
            }}
            data-testid="audit.filter.reset"
          >
            {t('audit.filter.reset')}
          </button>
        </div>
      )}
      {bad.length > 0 && (
        <p className="text-sm text-red-800" role="alert" data-testid="audit.filter.invalid">
          {t('audit.filter.invalid')}
        </p>
      )}
    </form>
  );
}

/** The ring of each `state` the hub sends: ok only for an intact chain, bad for a broken one, neutral while the hub has
 * not verified every row yet. */
const STATE_TONE: Readonly<Record<VerifyState, Tone>> = {
  intact: 'good',
  pending: 'neutral',
  broken: 'bad',
  broken_row: 'bad',
};

/** The catalog text of each `state`; `broken_row` names the row of `broken_seq` (`audit.verify.broken-row`). */
const STATE_KEY: Readonly<Record<VerifyState, string>> = {
  intact: 'audit.verify.ok',
  pending: 'audit.verify.pending',
  broken: 'audit.verify.broken',
  broken_row: 'audit.verify.broken-row',
};

/** The hub's `state`; an older hub sends none, and the page then says what its `ok` says, as before. */
const shownState = (result: VerifyResult): VerifyState => result.state ?? (result.ok ? 'intact' : 'broken');

/** "Verify chain": the quiet tool of the audit card's head (admins only). */
export function VerifyButton({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const verify = useStore((state) => verifyState(state.audit, org), app.store);
  return (
    <button
      type="button"
      className={BUTTON}
      disabled={verify.status === 'loading'}
      onClick={() => void verifyAudit(app.tasks, org)}
      data-testid="audit.verify.run"
    >
      {t(verify.status === 'loading' ? 'audit.verify.running' : 'audit.verify.run')}
    </button>
  );
}

/** The answer of "Verify chain" (or its failure) at the top of the audit card, nothing before the first run. */
export function VerifyResultBlock({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const verify = useStore((state) => verifyState(state.audit, org), app.store);
  return (
    <div className="flex min-w-0 flex-col gap-2 px-4 pb-4 empty:hidden" data-testid="audit.verify">
      {verify.status === 'error' && verify.code !== null && (
        <span className="text-sm text-red-800" role="alert" data-testid="audit.verify.error">
          {t('audit.verify.failed', { code: verify.code })}
        </span>
      )}
      {verify.result !== null && verify.at !== null && <VerifyAnswer result={verify.result} at={verify.at} />}
    </div>
  );
}

/** The hub's answer as it came, `at` the time it arrived (client clock, for the relative times). */
function VerifyAnswer({ result, at }: { readonly result: VerifyResult; readonly at: number }) {
  const { t, locale } = useI18n();
  const number = (value: number) => formatNumber(value, locale);
  // a sentence with its time as the kit's exact local time (`TimeSentence`), its clock the time the answer arrived
  const timeIn = (text: string, sentence: (time: string) => string) => (
    <TimeSentence text={sentence} at={Date.parse(text)} variant="exact" now={at} testId="audit.verify.time" />
  );
  const state = shownState(result);
  // `parseVerify` refuses a `broken_row` without `broken_seq`, so the row is there whenever the state names one
  const row = result.stored === null ? null : result.stored.brokenSeq;
  // `parseVerify` gives an anchor exactly when the hub proves the chain from it (`proof` `from_anchor`)
  const anchor = result.anchor;
  const swept = result.stored?.swept ?? null;
  const verifiedSeq = result.stored?.verified.seq ?? 0;
  const checkpoint = result.checkpoint;
  return (
    <div
      role="status"
      className="flex flex-col gap-1 text-sm"
      data-testid="audit.verify.result"
      data-ok={String(result.ok)}
      data-state={state}
    >
      <StateLabel
        label={
          state === 'broken_row' && row !== null ? t(STATE_KEY.broken_row, { seq: number(row) }) : t(STATE_KEY[state])
        }
        tone={STATE_TONE[state]}
        wrap
        testId="audit.verify.verdict"
      />
      {anchor !== null && (
        <span data-testid="audit.verify.anchor">
          {timeIn(anchor.published_at, (time) => t('audit.verify.anchor', { seq: number(anchor.seq), time }))}
        </span>
      )}
      {result.stored !== null && (
        <>
          <span data-testid="audit.verify.verified">
            {result.stored.verified.at === null
              ? t('audit.verify.verified.none')
              : timeIn(result.stored.verified.at, (time) =>
                  t('audit.verify.verified', { seq: number(verifiedSeq), time }),
                )}
          </span>
          <span data-testid="audit.verify.unverified">
            {result.stored.unverified === 0
              ? t('audit.verify.unverified.none')
              : result.stored.unverified === 1
                ? t('audit.verify.unverified.one')
                : t('audit.verify.unverified', { count: number(result.stored.unverified) })}
          </span>
          <span data-testid="audit.verify.swept">
            {swept === null
              ? anchor === null
                ? t('audit.verify.swept.none')
                : t('audit.verify.swept.anchor.none', { anchor: number(anchor.seq) })
              : timeIn(swept.startedAt, (time) =>
                  anchor === null
                    ? t('audit.verify.swept', { seq: number(swept.seq), time })
                    : t('audit.verify.swept.anchor', { anchor: number(anchor.seq), seq: number(swept.seq), time }),
                )}
          </span>
        </>
      )}
      <span data-testid="audit.verify.head">
        {t('audit.verify.head', { seq: result.head.seq, hash: result.head.hash.slice(0, 16) })}
      </span>
      <span data-testid="audit.verify.checkpoint">
        {checkpoint === null
          ? t('audit.verify.no-checkpoint')
          : timeIn(checkpoint.published_at, (time) =>
              t('audit.verify.checkpoint', { seq: checkpoint.seq, time, key: checkpoint.hub_key_id }),
            )}
      </span>
    </div>
  );
}

/** One row with everything it shows resolved by the list (one selector per list, none per row). */
export interface AuditItem {
  readonly org: string;
  readonly row: AuditRow;
  /** The actor's display name (an agent actor's text), null when not known. */
  readonly actor: string | null;
  /** The target's display name, null when not known. */
  readonly target: string | null;
  readonly wg: string | null;
  readonly title: string | null;
  readonly device: string | null;
  /** `agentMarker`: undefined without agent, null for an agent that is not the user's. */
  readonly agent: string | null | undefined;
  /** The local day of the hub clock the row is shown on: its time names the date when it is of another day, so a row
   *  that is kept past midnight renders again. */
  readonly day: string;
}

/** The most rows the list page renders (ADR-086 section 1): two pages. An audit row is a heavy row
 *  (the action, the result with its ring, the time with its exact-time control, the actor with the agent marker, the
 *  target with its short ID and copy control, the task link, the device, the workgroup and "Details": about 30
 *  elements), so the list sets its window from that weight, below the 200 of a plain list (ADR-086 section 1, "Weight,
 *  not only rows"; 06-web.md: heavy rows fewer): with the window of 200 the volume gate measured 6 718 to 7 133 elements
 *  on `/o/:org/audit` and the task's tab "Audit", over the page budget of 6 000 (KOR-35). */
export const MAX_ROWS = 2 * PAGE;

export const keyOf = (item: AuditItem): string => String(item.row.seq);

export const attributes = (item: AuditItem): RowAttributes => ({
  'data-testid': 'audit.row',
  'data-seq': item.row.seq,
  'data-action': item.row.action,
});

type T = (key: string, params?: Record<string, string>) => string;

/**
 * "Main agent <name> #42 on behalf of <person>" / "Subagent #42.1 of <name> #42 …" of an agent actor (`label`: the
 * shown name of its main agent, null when not readable: then the handle alone).
 */
export function agentActorText(t: T, agent: AgentActor, label: string | null, person: (id: string) => string): string {
  const main = label === null ? agent.main : `${label} ${agent.main}`;
  const kind = agent.kind === 'main_agent' ? 'main' : 'subagent';
  const params = { agent: main, handle: agent.handle };
  return agent.onBehalfOf === null
    ? t(`mainagent.audit.${kind}.nobody`, params)
    : t(`mainagent.audit.${kind}`, { ...params, person: person(agent.onBehalfOf) });
}

/** A value of the audit that is an ID: shortened to its first characters in the monospace, the whole ID on hover and
 *  copied on a click (`ShortId`); never a raw UUID in the text of a row. */
function IdValue({ id }: { readonly id: string }) {
  return <ShortId id={id} testId="audit.row.id" dense />;
}

/** The details of a row as `name=value` pairs; `short`: an ID among the values shortened to its first eight characters
 *  (`SHORT_ID`), as the row shows them – the whole text is the tooltip. */
export function detailText(detail: readonly (readonly [string, unknown])[], short: boolean): string {
  return detail
    .map(([name, value]) => {
      const text = String(value);
      return `${name}=${short && isUuid(text) ? text.slice(0, SHORT_ID) : text}`;
    })
    .join(' ');
}

/** The details of a row: "Details" in the row, the details themselves and the referenced event in a dialog (the
 *  design: no column of code in the table). */
function AuditDetail({ org, row }: { readonly org: string; readonly row: AuditRow }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const detail = Object.entries(row.detail);
  const link = eventLink(org, row);
  if (detail.length === 0 && link === null) return null;
  return (
    <>
      <button
        type="button"
        className="inline-flex min-h-11 items-center whitespace-nowrap text-sm font-medium text-blue-800 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        data-testid="audit.row.detail.open"
      >
        {t('audit.row.details')}
      </button>
      {open && (
        <Dialog title={row.action} testId="audit.row.dialog" onClose={() => setOpen(false)} dismiss={t('audit.close')}>
          {detail.length > 0 && (
            <p
              className="text-sm text-gray-700 [overflow-wrap:anywhere]"
              title={detailText(detail, false)}
              data-testid="audit.row.detail"
            >
              {detailText(detail, true)}
            </p>
          )}
          {link !== null && (
            <Link className="self-start text-sm text-blue-800 hover:underline" to={link} data-testid="audit.row.event">
              {t('audit.row.event')}
            </Link>
          )}
        </Dialog>
      )}
    </>
  );
}

/** The time of a row (06-web.md section 12.4): the kit's absolute local HH:MM:SS, the date in front when not today. */
function AuditTime({ item }: RowProps<AuditItem>) {
  const { app } = useAppEnv();
  return <TimeLabel at={Date.parse(item.row.at)} variant="log" now={app.tasks.now()} testId="audit.row.time" />;
}

type Cell = (item: AuditItem) => ReactNode;

/** The cells of a row, for the table of the task tab and for a row of the list page. */
const cellsOf = (t: T): Readonly<Record<'action' | 'result' | 'actor' | 'target' | 'wg' | 'detail', Cell>> => ({
  action: (item) => (
    <span
      className="block min-w-0 truncate whitespace-nowrap md:max-w-[18rem]"
      title={item.row.action}
      data-testid="audit.row.action"
    >
      {item.row.action}
    </span>
  ),
  result: (item) => (
    <StateLabel
      label={t(`audit.result.${item.row.result}`)}
      tone={item.row.result === 'ok' ? 'good' : 'bad'}
      testId="audit.row.result"
      data={{ 'data-result': item.row.result }}
    />
  ),
  actor: (item) => {
    const actor = item.actor ?? t(`audit.actor.${item.row.actor_kind}`);
    const agent =
      item.agent === undefined
        ? null
        : item.agent === null
          ? t('audit.row.by-unknown-agent')
          : t('audit.row.by-agent', { name: item.agent });
    return (
      <span
        className="block min-w-0 truncate whitespace-nowrap md:max-w-[16rem]"
        title={agent === null ? actor : `${actor} · ${agent}`}
      >
        <span data-testid="audit.row.actor" data-actor-kind={item.row.actor_kind}>
          {actor}
        </span>
        {agent !== null && (
          <span className="text-xs text-gray-600" data-testid="audit.row.agent">
            {` · ${agent}`}
          </span>
        )}
      </span>
    );
  },
  target: (item) => {
    const { row } = item;
    const task = row.task_id;
    return (
      // one line: the target with its short ID, the task and the device beside it, each cut where it is long
      <span className="flex min-w-0 items-center gap-x-2 whitespace-nowrap [&>*]:min-w-0 [&>*]:truncate">
        {row.target_kind !== null && (
          <span className="inline-flex min-w-0 flex-nowrap items-center gap-x-2" data-testid="audit.row.target">
            {item.target ?? (
              <>
                {/* the kind gives way in a narrow cell, so the ID's copy control keeps its whole width */}
                <span className="min-w-0 truncate">{row.target_kind}</span>
                {row.target_id !== null && (
                  <>
                    {' '}
                    <span className="shrink-0">
                      <IdValue id={row.target_id} />
                    </span>
                  </>
                )}
              </>
            )}
          </span>
        )}
        {task !== null && (
          <Link
            // below `md` a touch target of 44 px each way, also for a short title (`!`: the line above lets its parts
            // shrink to nothing); from `md` one of at least 24 px beside the ID's copy control (WCAG 2.5.8; its line
            // keeps 20 px)
            className="inline-block min-w-0 py-3 hover:underline max-md:!min-w-11 md:-my-0.5 md:py-0.5"
            to={`/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(task)}`}
            data-testid="audit.row.task"
          >
            {item.title ?? <NoName t={t} text={t('names.task.unknown')} id={task} />}
          </Link>
        )}
        {row.device_id !== null && (
          <span data-testid="audit.row.device">
            {t('audit.row.device', { name: item.device ?? t('names.device.unknown') })}
          </span>
        )}
      </span>
    );
  },
  wg: (item) =>
    item.row.wg_id === null ? null : <span data-testid="audit.row.wg">{item.wg ?? t('names.workgroup.unknown')}</span>,
  detail: (item) => <AuditDetail org={item.org} row={item.row} />,
});

/** The columns of the card table of the task tab: the action as the row's title, its result as the ring with its word,
 *  the time, then the actor (with the agent marker), the target (with the task and the device), the workgroup and the
 *  details (with the referenced event), each left out on a phone. */
export function useAuditColumns(): readonly Column<AuditItem>[] {
  const { t } = useI18n();
  return useMemo((): readonly Column<AuditItem>[] => {
    const cells = cellsOf(t);
    const extra = (id: 'actor' | 'target' | 'wg' | 'detail', cell: Cell): Column<AuditItem> => ({
      id,
      header: t(`audit.column.${id}`),
      kind: 'extra',
      cell,
    });
    return [
      { id: 'action', header: t('audit.column.action'), kind: 'title', cell: cells.action },
      { id: 'result', header: t('audit.column.result'), kind: 'status', cell: cells.result },
      {
        id: 'time',
        header: t('audit.column.time'),
        kind: 'time',
        numeric: true,
        cell: (item) => <AuditTime item={item} />,
      },
      extra('actor', cells.actor),
      // the column that takes the width the others leave: its one line is cut there, the table never widens the page
      { ...extra('target', cells.target), fill: true },
      extra('wg', cells.wg),
      extra('detail', cells.detail),
    ];
  }, [t]);
}

/** A row of the list page: the action with its result and time, below them everything else, on every width. */
export function AuditLine({ item }: RowProps<AuditItem>) {
  const { t } = useI18n();
  const cells = cellsOf(t);
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm">
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 font-medium">
        {cells.action(item)}
        {cells.result(item)}
        <AuditTime item={item} />
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-gray-700">
        {cells.actor(item)}
        {cells.target(item)}
        {cells.wg(item)}
        {cells.detail(item)}
      </div>
    </div>
  );
}

/**
 * The audit rows of a view with everything a row shows. The titles of the rows' tasks are pulled once
 * per list (`core/tasks/list.ts` `titles`, newest `task.meta` pages per workgroup) and read with one selector; so are the names of the agents.
 */
function useAuditItems(
  org: string,
  rows: readonly AuditRow[],
  names: AuditNames & { readonly wg: (id: string) => string | null; readonly person: (id: string) => string },
  /** The agent actors of the loaded pages (session ID → agent). */
  actors: AuditActors,
): readonly AuditItem[] {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const tasks = useMemo(() => tasksOf(rows), [rows]);
  const tasksKey = tasks.map((ref) => `${ref.wg}/${ref.task}`).join(' ');
  const titles = useStore(
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `tasksKey` names the tasks
    useMemo(() => titlesSelector(tasks), [tasksKey]),
    app.store,
  );
  useEffect(() => {
    void pullTitles(
      app.tasks,
      tasks.map((ref) => ({ org_id: org, wg_id: ref.wg, task_id: ref.task, title_event_id: null })),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `tasksKey` names the tasks
  }, [app, org, tasksKey]);
  // a row names its task by its key while work management is on (ADR-906 section 2; WM-06): the names of the org and
  // the rows of its tasks, also of a task no list has loaded
  useWorkTasksOf(useMemo(() => tasks.map((ref) => ({ org, task: ref.task })), [org, tasks]));
  // the main agents named as actors: their names (and titles, for an automatic name) read with one selector
  const agentTasks = useMemo(() => agentTasksOf(rows, actors), [rows, actors]);
  const agentTasksKey = agentTasks.map((ref) => `${ref.wg}/${ref.task}`).join(' ');
  const labels = useStore(
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `agentTasksKey` names the tasks
    useMemo(() => agentLabelsSelector(agentTasks), [agentTasksKey]),
    app.store,
  );
  useEffect(() => {
    for (const ref of agentTasks) {
      for (const kind of [AGENT_NAME_KIND, TITLE_KIND]) {
        pullOnce(app.tasks, org, ref.wg, { kinds: [kind], task: ref.task }).catch(() => 0);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `agentTasksKey` names the tasks
  }, [app, org, agentTasksKey]);
  const agentIds = useMemo(() => agentsOf(rows), [rows]);
  const agentsKey = agentIds.join(' ');
  const agents = useStore(
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `agentsKey` names the agents
    useMemo(() => agentNamesSelector(agentIds), [agentsKey]),
    app.store,
  );
  const actorOf = useMemo(
    () => (row: AuditRow) => {
      const agent = agentActor(row, actors);
      if (agent === null) return actorName(row, names);
      return agentActorText(t, agent, labels.get(agent.task) ?? null, names.person);
    },
    [actors, labels, names, t],
  );
  // the local day of the hub clock at this render
  const day = new Date(app.tasks.now()).toDateString();
  return useMemo(
    () =>
      rows.map((row): AuditItem => ({
        org,
        row,
        actor: actorOf(row),
        target: targetName(row, names),
        wg: row.wg_id === null ? null : names.wg(row.wg_id),
        title: row.task_id === null ? null : (titles.get(row.task_id) ?? null),
        device: row.device_id === null ? null : names.device(row.device_id),
        agent: agentMarker(row, (id) => agents.get(id)!),
        day,
      })),
    [org, rows, names, titles, agents, actorOf, day],
  );
}

/** The audit of `org`, or of one `task` of it, under the filters of the address: the rows the hub sent, the filter card
 *  and what the view says of itself. `limit`: only the first rows, for a page that shows anything else as well; the list
 *  page alone has an order. */
export function useAuditView(org: string, task: string | null, limit?: number) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [search, setSearch] = useSearchParams();
  const { state, userId } = useOrgView(org);
  const ready = state !== null;
  const directory = useDirectory(org, ready);
  const labels = useStore(selectDeviceLabels(org), app.store);
  const parsed = parseFilters(search);
  const filters: AuditFilters = task === null ? parsed : { ...parsed, task };
  const query = filterQuery(filters);
  const sort = search.get(SORT_KEY) === OLDEST ? OLDEST : NEWEST;
  const order = useMemo(
    (): HubView | undefined => (limit === undefined ? { sort, text: '', filters: {} } : undefined),
    [sort, limit],
  );
  const key = viewKey(org, filters, limit, order?.sort);
  const ordered = useStore((s) => s.audit.ordered[org] === true, app.store);
  const sorts = useMemo(
    () =>
      [NEWEST, OLDEST].map((id): SortDef<AuditItem> => ({ id, label: t(`calm.list.sort.${id}`), compare: asGiven })),
    [t],
  );
  const view = useStore((s) => auditView(s.audit, key), app.store);
  useEffect(() => {
    if (ready) pullOnce(app.tasks, org, org, { kinds: [DEVICE_PROFILE] }).catch(() => 0);
  }, [app, org, ready]);
  // the names of the user's own agents for the "by agent" marker (11-agent-access.md section 7): read on every open of
  // the view, never only once per sign-in (owner rule 2026-12-10)
  useEffect(() => {
    void loadAgents(app.tasks);
  }, [app]);
  // the support people of the organization (`GET /v1/orgs/{org}/support`): read again on every open of the view and
  // change of the organization, so a renamed or removed person is not named by an earlier read
  useEffect(() => {
    void loadOrgSupport(app.tasks, org);
  }, [app, org]);
  useEffect(() => {
    void loadAudit(app.tasks, org, parseFilters(new URLSearchParams(query)), false, limit, order);
  }, [app, org, query, limit, order]);
  const apply = (next: AuditFilters) => {
    const params = new URLSearchParams(filterQuery(task === null ? next : { ...next, task: null }));
    for (const name of ['tab', SORT_KEY]) {
      const kept = search.get(name);
      if (kept !== null) params.set(name, kept);
    }
    setSearch(params);
  };
  // persons of DFX support (ADR-096): "Support <Name> #XXXX", the support authors of the verified platform log
  const support = useStore((s) => s.support, app.store);
  const platform = useStore((s) => s.orgs.platform, app.store);
  const names = useMemo(
    () => ({
      member: (id: string) => {
        const known = knownPersonName(t, directory, id);
        if (known !== undefined) return known;
        const person = supportName(app.store.getState(), org, id);
        return person === null ? null : supportText(t, person, true);
      },
      device: (id: string) => labels.get(id) ?? null,
      wg: (id: string) => directory.workgroups.get(id) ?? null,
      person: (id: string) => personName(t, directory, id),
    }),
    // `support` and `platform` change what `supportName` reads
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [app, org, directory, labels, t, support, platform],
  );
  const wgName = (id: string) => names.wg(id) ?? t('names.workgroup.unknown');
  const principals = state === null ? [] : [...state.principals.values()].filter((p) => p.removedSeq === null);
  const actors = principals
    .map((p) => ({
      id: p.id,
      name:
        (p.role === DEVICE ? labels.get(p.id) : knownPersonName(t, directory, p.id)) ??
        t(p.role === DEVICE ? 'names.device.unknown' : 'names.person.unknown'),
    }))
    .sort((a, b) => a.name.localeCompare(b.name));
  const workgroups = state === null ? [] : [...state.workgroups.keys()].map((id) => ({ id, name: wgName(id) }));
  const people = principals
    .filter((p) => p.kind === USER)
    .map((p) => ({ id: p.id, name: personName(t, directory, p.id) }))
    .sort((a, b) => a.name.localeCompare(b.name));
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const rows = view.rows;
  useEffect(() => {
    const people = rows.flatMap((row) =>
      row.actor_kind === 'user' && row.actor_id !== null && authorsOf(platform?.state ?? null).has(row.actor_id)
        ? [row.actor_id]
        : [],
    );
    if (people.length === 0) return;
    void ensureMarks(app.store, people);
  }, [app, rows, platform]);
  const loading = view.status === 'loading';
  const paging: ListPaging = {
    hasMore: view.next !== null,
    loading,
    failed: view.status === 'error',
    loadMore: () => void loadAudit(app.tasks, org, filters, true, limit, order),
  };
  const none = loading ? 'audit.loading' : 'audit.empty';
  return {
    /** The filters of the address as its query, the fixed task among them. */
    query,
    admin,
    /** The hub answered this view: the rows are its list, also when there is none. */
    ready: rows.length > 0 || view.status === 'ready',
    items: useAuditItems(org, rows, names, view.actors),
    /** The orders of the list page, none while the hub knows none. */
    sorts: ordered ? sorts : undefined,
    /** The hub has more rows than the loaded ones. */
    more: view.next !== null,
    paging,
    filterCard: (
      <Card testId="audit.filters.card">
        <div className="p-4">
          <Filters
            filters={filters}
            fixedTask={task !== null}
            actors={actors}
            people={people}
            workgroups={workgroups}
            onApply={apply}
          />
        </div>
      </Card>
    ),
    /** The page that could not be read, the first or a further one, with "Try again" for that page. */
    failure: view.status === 'error' && (
      <ListFailed
        code={view.code}
        reload={() => void loadAudit(app.tasks, org, filters, view.next !== null, limit, order)}
        testId="audit.error"
        failed="audit.failed"
      />
    ),
    /** What stands in place of the rows while there is none; nothing after a failed read, and where a page without a
     *  row names a next one (03-api.md, `GET /v1/orgs/{org}/audit`): the list is not empty then. */
    none: (loading || (view.next === null && view.status !== 'error')) && (
      <p className="text-sm text-gray-600" {...(loading && { role: 'status' })} data-testid={none}>
        {t(none)}
      </p>
    ),
  };
}
