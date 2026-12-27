// Tab "History" of a task (ADR-455 section 1): who changed which field when, old → new, newest first – the join of the
// task's audit rows and its verified `task.meta` / `task.fields` events (`core/tasks/history.ts`). Each entry names the
// actor (a person by the member directory – for an agent account the person behind it, marked "by agent" –, an agent
// session, a device, the platform), the time (the kit's relative time with the exact local time on demand), the field
// and both values, the change in bold as the design's title column; created, captured or imported, closed, reopened,
// linked and unlinked read as sentences. A sealed value the browser holds no key for shows as "locked", an initial
// value an older hub did not record as "not recorded". When a source had more pages than are read, a line names it and
// how far it read: the audit rows, the task's sealed field events, or both. The tab shows the ten newest entries, the
// newest first, and "Show all" to the full list of the history, `/o/:org/t/:task/history`
// (`screens/task/HistoryScreen.tsx`), which shows the same rows. Which value a change had before comes from the entries
// before it, so both read the whole history; no answer of the hub names its size, so the link names none.
import { Card } from '../../calm/Card';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { CARD_BODY } from '../../screens/task/look';
import { type ReactNode, useEffect, useMemo, useRef, useState } from 'react';
import { formatNumber } from '../../../core/i18n';
import { TimeLabel } from '../../calm/TimeLabel';
import { AGENT, DEVICE } from '../../../core/log/state';
import type { FieldDef } from '../../../core/tasks/fields';
import {
  type HistoryEntry,
  historyEntries,
  type HistorySource,
  type HistoryValue,
  loadHistory,
  selectHistoryEvents,
  showHistory,
} from '../../../core/tasks/history';
import { sendErrorCode } from '../../../core/tasks/send';
import { readRuleNames, ruleProfile } from '../../../core/work/automation';
import { STATUSES } from '../../../core/tasks/tickets';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { personName } from '../../names/names';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useDefsByTopic, useLabels, valueText } from '../../screens/tasks/fieldkit';
import { useDirectory, useOrgView } from '../../screens/tasks/hooks';
import { topicLabel, useTopics } from '../../screens/tasks/tickets';
import { useAppEnv } from '../../shell/context';
import { statusLabel, type WorkRow } from '../../../core/work/naming';
import { useWorkNames, useWorkOn } from '../../work/hooks';
import { useLabeler } from '../../work/TaskName';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tickets';

type Loaded =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly code: string }
  | ({ readonly status: 'ready' } & HistorySource);

const LOADING: Loaded = { status: 'loading' };

/** The sentences of an event of the task (no old → new). */
const EVENTS = new Set([
  'created',
  'captured',
  'imported',
  'closed',
  'reopened',
  'linked',
  'unlinked',
  'sealed',
  'earliest',
]);
/** The words of the fields of the hub and of `task.meta`. */
const FIELD_KEYS: Readonly<Record<string, string>> = {
  status: 'tickets.field.status',
  urgency: 'tickets.field.urgency',
  person: 'tickets.field.person',
  topic: 'tickets.field.topic',
  title: 'tickets.field.title',
  description: 'tickets.field.description',
  github_org: 'tickets.field.github-org',
  github_repo: 'tickets.field.github-repo',
  labels: 'ticketing.labels.heading',
};

/**
 * The words of the rules whose runs made changes of the history (ADR-906 section 8; WM-15b): each by its sealed name
 * (`rule.profile`), else "A rule" - a rule saved without a name, a name this browser cannot open, a reader without the
 * organization's scope (invariant 16), or names not read yet. The names are read to the start once per visit of the tab
 * that shows a rule's change, only while the hub has work management on and only by a member of the organization; a
 * failed read leaves "A rule", the change itself stays as the hub recorded it.
 */
function useRuleNamesOf(org: string, entries: readonly HistoryEntry[]): (rule: string) => string {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const workOn = useWorkOn();
  const { state, userId } = useOrgView(org);
  const member = state !== null && userId !== null && state.member(userId) !== null;
  const ruled = entries.some((entry) => entry.rule !== undefined);
  useEffect(() => {
    if (!workOn || !member || !ruled) return;
    void readRuleNames(app.tasks, org).catch(() => undefined);
  }, [app, org, workOn, member, ruled]);
  const scope = useStore((store) => store.events[org], app.store);
  return (rule) => {
    const profile = member ? ruleProfile(scope, rule) : null;
    return profile?.kind === 'named'
      ? t('ticketing.history.rule', { name: profile.name })
      : t('ticketing.history.rule.unnamed');
  };
}

/** The history of a task as the tab and the full list show it. */
export interface TaskHistory {
  readonly loaded: Loaded;
  /** Every entry read, the newest first; `item` gives one its texts. */
  readonly entries: readonly HistoryEntry[];
  readonly item: (entry: HistoryEntry) => HistoryItem;
  /** Reads both sources again from the start. */
  readonly again: () => void;
}

export function useTaskHistory(orgId: string, taskId: string): TaskHistory {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const tasks = useStore((state) => state.tasks.tasks, app.store);
  const wg = tasks[taskId]?.wg_id ?? '';
  const { state } = useOrgView(orgId);
  const directory = useDirectory(orgId, state !== null);
  const topics = useTopics(orgId);
  const byTopic = useDefsByTopic(orgId);
  const labels = useLabels(orgId);
  const labeler = useLabeler(orgId);
  const workOn = useWorkOn();
  const workNames = useWorkNames(orgId);
  const now = useNow(false);
  const [round, setRound] = useState(0);
  // while the tab is shown it shows the task's history events as paged lists (core/store/focus.ts): the bounded event
  // store keeps them before everything else, so title pages other views pull do not empty the shown history
  useEffect(() => (wg === '' ? undefined : showHistory(app.store, wg, taskId)), [app, wg, taskId]);
  // what was read, for the task it belongs to (another task, or "Try again", shows "loading" until it answers); a live
  // change of the task (its activity, state, status) reads the audit rows again and keeps the last reading meanwhile
  const row = tasks[taskId];
  const base = `${orgId} ${wg} ${taskId} ${round}`;
  const reading = `${base} ${row?.last_activity_at ?? ''} ${row?.state ?? ''} ${row?.status ?? ''}`;
  const [answer, setAnswer] = useState<{ readonly base: string; readonly loaded: Loaded } | null>(null);
  const loaded: Loaded = answer?.base === base ? answer.loaded : LOADING;
  // a reading is never thrown away by a live change of the task (on a busy task every change would restart it and
  // "loading" could last for good), and readings never pile up: per task (`base`) at most one runs, and the live
  // changes that arrive meanwhile ask for one more, started when it answers (so each answer is the newest)
  const shown = useRef<{ readonly base: string; running: boolean; again: boolean } | null>(null);
  useEffect(() => {
    if (wg === '') return;
    if (shown.current?.base !== base) shown.current = { base, running: false, again: false };
    const run = shown.current;
    if (run.running) {
      run.again = true;
      return;
    }
    const read = () => {
      run.running = true;
      void loadHistory(app.tasks, orgId, wg, taskId)
        .then(
          (source): Loaded => ({ status: 'ready', ...source }),
          (failure: unknown): Loaded => ({ status: 'error', code: sendErrorCode(failure) }),
        )
        .then((next) => {
          run.running = false;
          if (shown.current !== run) return;
          setAnswer({ base, loaded: next });
          if (run.again) {
            run.again = false;
            read();
          }
        });
    };
    read();
  }, [app, orgId, wg, taskId, base, reading]);
  const events = useStore(
    useMemo(() => selectHistoryEvents(wg, taskId), [wg, taskId]),
    app.store,
  );
  const entries = useMemo(() => {
    if (loaded.status !== 'ready') return [];
    const principals = state?.principals;
    const oldestFirst = historyEntries(
      loaded.rows,
      events,
      {
        kindOf: (id) => principals?.get(id)?.kind ?? 'user',
        isAgent: (id) => principals?.get(id)?.kind === AGENT,
      },
      // per kind: a kind read to its start shows its first event as the change it was, not as "earliest"
      loaded.partialKinds,
      loaded.unverifiedEvents,
    );
    return oldestFirst.reverse();
  }, [loaded, events, state]);
  const defs = useMemo(
    () => new Map([...byTopic.values()].flat().map((def): [string, FieldDef] => [def.id, def])),
    [byTopic],
  );
  const unreadable = new Set(loaded.status === 'ready' ? loaded.unreadable : []);
  const ruleName = useRuleNamesOf(orgId, entries);
  const who = (entry: HistoryEntry): string => {
    // a change a rule made (WM-15b): the rule by its sealed name, "A rule" where it cannot be named here
    if (entry.rule !== undefined && workOn) return ruleName(entry.rule);
    if (entry.actor === null) return t('ticketing.history.platform');
    if (entry.actorKind === DEVICE) return t('ticketing.history.device');
    if (entry.actorKind === 'main_agent' || entry.actorKind === 'subagent') {
      // the person whose instruction the agent followed, when the hub names one (the entry is marked "by agent")
      return entry.onBehalfOf != null ? personName(t, directory, entry.onBehalfOf) : t('ticketing.history.agent');
    }
    // an agent account writes for its person: the person is named (the entry is marked "by agent")
    return personName(t, directory, state === null ? entry.actor : state.acting(entry.actor));
  };
  const fieldName = (field: string): string => {
    if (field.startsWith('field:')) return defs.get(field.slice(6))?.name ?? t('ticketing.field.unknown');
    // every field `core/tasks/history.ts` names that is no event and no `field:` is a key of FIELD_KEYS
    return t(FIELD_KEYS[field]!);
  };
  const value = (item: HistoryValue): string => {
    switch (item.type) {
      case 'none':
        return t('ticketing.value.none');
      case 'unrecorded':
        return t('ticketing.history.unrecorded');
      case 'locked':
        return t('ticketing.history.locked');
      case 'code': {
        // an own status by its name for a reader who can open it (the shared naming, invariant 16: the category else)
        const own =
          workOn && item.statusId !== undefined
            ? statusLabel({ status: item.value, status_id: item.statusId } as WorkRow, workNames).name
            : null;
        if (own !== null) return own;
        return t(
          (STATUSES as readonly string[]).includes(item.value)
            ? `tickets.status.${item.value}`
            : `tickets.urgency.${item.value}`,
        );
      }
      case 'person':
        return personName(t, directory, item.id);
      case 'topic':
        return topicLabel(t, topics, item.id);
      case 'text':
        return item.text;
      case 'value':
        return valueText(t, defs.get(item.field) ?? null, item.value);
      case 'labels':
        return item.ids.length === 0
          ? t('ticketing.value.none')
          : item.ids
              .map((id) => labels.find((label) => label.id === id)?.name ?? t('ticketing.label.unknown'))
              .join(', ');
      default: {
        const linked = tasks[item.other];
        const number = linked?.number;
        // the linked task as its number - work management on: as its key where its topic has keys (ADR-906 section 2;
        // WM-06) -; one the hub refused to show "a task you cannot read" (ADR-455 section 4)
        const label = linked === undefined ? null : labeler(linked);
        const other =
          label !== null && label.kind === 'key'
            ? label.text
            : number !== undefined
              ? t('ticketing.history.number', { number })
              : unreadable.has(item.other)
                ? t('ticketing.history.unreadable')
                : t('ticketing.links.unknown');
        return t('ticketing.history.link', { side: t(`ticketing.link.${item.side}`), task: other });
      }
    }
  };
  return {
    loaded,
    entries,
    item: (entry) => ({
      entry,
      now,
      who: who(entry),
      byAgent: t('ticketing.history.by-agent'),
      what: EVENTS.has(entry.field)
        ? t(`ticketing.history.event.${entry.field}`, { old: value(entry.old), new: value(entry.new) })
        : t('ticketing.history.change', {
            field: fieldName(entry.field),
            old: value(entry.old),
            new: value(entry.new),
          }),
    }),
    again: () => setRound(round + 1),
  };
}

/** What a reading says beside its entries: which source was cut, and how many events failed verification. Null: the
 *  reading is whole (or none is there yet). */
export function historyNotes(loaded: Loaded): (() => ReactNode) | null {
  if (loaded.status !== 'ready') return null;
  if (loaded.auditComplete && loaded.eventsComplete && loaded.unverified === 0) return null;
  return () => <HistoryNotes source={loaded} />;
}

function HistoryNotes({ source }: { readonly source: HistorySource }) {
  const { t, locale } = useI18n();
  return (
    <>
      {/* which source was cut: the audit rows, the task's sealed field events, or both */}
      {!source.auditComplete && (
        <p className="text-sm text-gray-700" data-testid="task.history.partial" data-source="audit">
          {t('ticketing.history.partial.audit', { count: formatNumber(source.rows.length, locale) })}
        </p>
      )}
      {!source.eventsComplete && (
        <p className="text-sm text-gray-700" data-testid="task.history.partial" data-source="event">
          {t('ticketing.history.partial.events', { count: formatNumber(source.events, locale) })}
        </p>
      )}
      {/* events that failed verification are never shown: a line says how many were left out */}
      {source.unverified > 0 && (
        <p className="text-sm text-gray-700" data-testid="task.history.unverified">
          {t('ticketing.history.unverified', { count: formatNumber(source.unverified, locale) })}
        </p>
      )}
    </>
  );
}

/** What stands instead of the entries: that they load, why their read failed ("Try again"), or that there is none. */
export function HistoryState({ history }: { readonly history: TaskHistory }) {
  const { t, error } = useI18n();
  const { loaded } = history;
  if (loaded.status === 'loading')
    return (
      <p className="text-gray-600" data-testid="task.history.loading">
        {t('ticketing.history.loading')}
      </p>
    );
  if (loaded.status === 'error')
    return (
      <div role="alert" className="flex flex-wrap items-center gap-2 text-red-800" data-testid="task.history.error">
        <span>{t('ticketing.history.failed', { reason: error(loaded.code).title })}</span>
        <button type="button" className="min-h-11 underline" onClick={history.again}>
          {t('ticketing.history.retry')}
        </button>
      </div>
    );
  return (
    <p className="text-gray-700" data-testid="task.history.empty">
      {t('ticketing.history.empty')}
    </p>
  );
}

export function HistoryTab({ orgId, taskId }: TaskTabProps) {
  const { t } = useI18n();
  const history = useTaskHistory(orgId, taskId);
  const { loaded, entries } = history;
  const notes = historyNotes(loaded);
  return (
    // the design's card "History": its title, the entries as its rows; no number beside the title, the hub may cut
    // the history (its notes "partial", rule E-58)
    <Card title={t('ticketing.history.heading')} titleId={`${taskId}-history`} headBelow={16} testId="task.history">
      <div className={CARD_BODY} aria-busy={loaded.status === 'loading'} data-testid="task.history.body">
        {notes?.()}
        {entries.length === 0 ? (
          <HistoryState history={history} />
        ) : (
          <Overview
            total={null}
            more={entries.length > OVERVIEW_LIMIT}
            allTo={`/o/${encodeURIComponent(orgId)}/t/${encodeURIComponent(taskId)}/history`}
            testId="task.history.overview"
          >
            <div className="-mx-4">
              <HistoryHead />
              <OverviewList
                items={entries.slice(0, OVERVIEW_LIMIT).map(history.item)}
                getKey={historyItemKey}
                Row={HistoryRow}
                rowAttributes={historyAttributes}
                label={t('ticketing.history.heading')}
                framed={false}
                testId="task.history.list"
              />
            </div>
          </Overview>
        )}
      </div>
    </Card>
  );
}

/** The card table's head: quiet column names on the card's surface with a line below them. */
export function HistoryHead() {
  const { t } = useI18n();
  return (
    <div
      className={`${COLUMNS} hidden border-b border-gray-200 px-4 pb-2 pt-2 text-xs font-medium text-gray-500 md:grid`}
      aria-hidden="true"
    >
      <span>{t('task.history.col.when')}</span>
      <span>{t('task.history.col.who')}</span>
      <span>{t('task.history.col.change')}</span>
    </div>
  );
}

/** One entry of the list with its texts. */
export interface HistoryItem {
  readonly entry: HistoryEntry;
  /** The clock of the list's relative times. */
  readonly now: number;
  readonly who: string;
  readonly byAgent: string;
  readonly what: string;
}

export const historyItemKey = (item: HistoryItem): string => item.entry.key;
export const sameHistoryItem = (a: HistoryItem, b: HistoryItem): boolean =>
  a.entry.at === b.entry.at &&
  a.now === b.now &&
  a.who === b.who &&
  a.what === b.what &&
  a.entry.byAgent === b.entry.byAgent;
export const historyAttributes = (item: HistoryItem) => ({
  'data-testid': 'task.history.entry',
  'data-field': item.entry.field,
  'data-source': item.entry.source,
});

export function HistoryRow({ item }: RowProps<HistoryItem>) {
  const { entry } = item;
  return (
    <div className={`${COLUMNS} items-baseline gap-y-1 text-sm`}>
      {/* the kit's relative time with the exact local time on demand (the design's time) */}
      <TimeLabel at={entry.at} now={item.now} testId="task.history.time" />
      <span className="flex min-w-0 flex-wrap items-center gap-x-2 text-xs text-gray-500 md:text-sm md:text-gray-900">
        <span data-testid="task.history.who">{item.who}</span>
        {entry.byAgent && (
          <span className="text-gray-500" data-testid="task.history.by-agent">
            {item.byAgent}
          </span>
        )}
      </span>
      <p
        className="col-span-2 whitespace-pre-wrap font-semibold text-gray-900 [overflow-wrap:anywhere] md:col-span-1"
        data-testid="task.history.what"
      >
        {item.what}
      </p>
    </div>
  );
}

/** The columns of a history row and of its head: the time and who on one line and the change below on a phone; from
 *  `md` the card table's three columns When, Who and Change. */
const COLUMNS = 'grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 md:grid-cols-[160px_200px_minmax(0,1fr)] md:gap-x-4';
