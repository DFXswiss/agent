// Tab "History" of a task (ADR-455 section 1): who changed which field when, old → new, newest first – the pages of the
// hub over the task's audit rows and its sealed `task.meta` / `task.fields` events (`core/tasks/history.ts`). Each
// entry names the actor (a person by the member directory – for an agent account the person behind it, marked "by
// agent" –, an agent session, a device, the platform), the time (the kit's relative time with the exact local time on
// demand) and what it changed: one line per field with both values, in bold as the design's title column; created,
// captured or imported, closed, reopened, linked and unlinked read as sentences. A sealed value the browser holds no
// key for shows as "locked", a value never recorded as "not recorded", an event that failed verification as one that
// is not shown. The tab reads and shows the ten newest entries, an entry at most ten of its changes, and "Show all"
// with the hub's number of entries leads to the full list, `/o/:org/t/:task/history`
// (`screens/task/HistoryScreen.tsx`), whose rows are the same with every change.
import { Card } from '../../calm/Card';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { CARD_BODY } from '../../screens/task/look';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { TimeLabel } from '../../calm/TimeLabel';
import { AGENT, DEVICE } from '../../../core/log/state';
import type { FieldDef } from '../../../core/tasks/fields';
import {
  HISTORY_TOTAL_MAX,
  type HistoryChange,
  type HistoryEntry,
  historyEntry,
  historyEvent,
  type HistoryRecord,
  type HistoryValue,
  loadHistoryPage,
} from '../../../core/tasks/history';
import { readNamesOf, ruleProfile } from '../../../core/work/rule-names';
import { STATUSES } from '../../../core/tasks/tickets';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { personName } from '../../names/names';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useDefsByTopic, useLabels, valueText } from '../../screens/tasks/fieldkit';
import { type PagedList, usePagedList } from '../../screens/members/usePagedList';
import { FailedRead } from '../../screens/task/work/TaskOfPage';
import { useDirectory, useOrgView } from '../../screens/tasks/hooks';
import { topicLabel, useTopics } from '../../screens/tasks/tickets';
import { useAppEnv } from '../../shell/context';
import { statusLabel, type WorkRow } from '../../../core/work/naming';
import { useWorkNames, useWorkOn } from '../../work/hooks';
import { useLabeler } from '../../work/TaskName';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tickets';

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
  'unverified',
  'unchanged',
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
 * organization's scope (invariant 16), or a name not read yet. The newest name of each rule shown is read, only while
 * the hub has work management on and only by a member of the organization; a failed read leaves "A rule", the change
 * itself stays as the hub recorded it.
 */
function useRuleNamesOf(org: string, entries: readonly HistoryEntry[]): (rule: string) => string {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const workOn = useWorkOn();
  const { state, userId } = useOrgView(org);
  const member = state !== null && userId !== null && state.member(userId) !== null;
  const ruled = [...new Set(entries.flatMap((entry) => entry.rule ?? []))].sort().join(' ');
  useEffect(() => {
    if (!workOn || !member || ruled === '') return;
    void readNamesOf(app.tasks, org, ruled.split(' '));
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
  /** The pages of the hub read so far. */
  readonly list: PagedList<HistoryRecord>;
  /** The number of all entries the hub named with the newest page; null: not known, or more than it counts. */
  readonly total: number | null;
  /** The entries read, the newest first, with their texts. */
  readonly items: readonly HistoryItem[];
  /** Reads the pages read so far again. */
  readonly again: () => void;
}

const recordKey = (record: HistoryRecord): string => record.id;

/** The history of `taskId` in pages of `limit` entries. */
export function useTaskHistory(orgId: string, taskId: string, limit: number): TaskHistory {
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
  // a live change of the task (its activity, state, status) reads the pages again and keeps the last answer meanwhile;
  // one reading at a time: the changes that arrive while one runs ask for one more, started when it answered, so a busy
  // task never restarts its reading for good
  const row = tasks[taskId];
  const change = `${round} ${row?.last_activity_at ?? ''} ${row?.state ?? ''} ${row?.status ?? ''}`;
  const [version, setVersion] = useState<string | null>(null);
  const [total, setTotal] = useState<number | null>(null);
  const read = useCallback(
    async (before: string | null) => {
      const page = await loadHistoryPage(app.tasks, orgId, wg, taskId, before, limit);
      setTotal(page.total > HISTORY_TOTAL_MAX ? null : page.total);
      return page;
    },
    [app, orgId, wg, taskId, limit],
  );
  const list = usePagedList(read, recordKey, version, version !== null);
  const { answered } = list;
  useEffect(() => {
    if (wg !== '' && (version === null || answered === version)) setVersion(change);
  }, [wg, version, answered, change]);
  // the events of the pages as the store holds them now: a key that arrives later opens one shown as locked
  const scope = useStore((store) => store.events[wg], app.store);
  const { rows } = list;
  const entries = useMemo(() => {
    const principals = state?.principals;
    const people = {
      kindOf: (id: string) => principals?.get(id)?.kind ?? 'user',
      isAgent: (id: string) => principals?.get(id)?.kind === AGENT,
    };
    const stored = (seq: number) => historyEvent(scope, taskId, seq);
    return (rows ?? []).map((record) => historyEntry(record, stored, people));
  }, [rows, scope, state, taskId]);
  const defs = useMemo(
    () => new Map([...byTopic.values()].flat().map((def): [string, FieldDef] => [def.id, def])),
    [byTopic],
  );
  const unreadable = new Set(
    (rows ?? []).flatMap((record) =>
      record.source === 'audit' && record.unreadable ? [record.row.detail.other_task_id] : [],
    ),
  );
  const ruleName = useRuleNamesOf(orgId, entries);
  const who = (entry: HistoryEntry): string => {
    // a change a rule made (WM-15b): the rule by its sealed name, "A rule" where it cannot be named here
    if (entry.rule !== undefined && workOn) return ruleName(entry.rule);
    // an event that failed verification names nobody
    if (entry.actor === null && entry.source === 'event') return t('ticketing.value.none');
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
  const what = (change: HistoryChange): string =>
    EVENTS.has(change.field)
      ? t(`ticketing.history.event.${change.field}`, { old: value(change.old), new: value(change.new) })
      : t('ticketing.history.change', {
          field: fieldName(change.field),
          old: value(change.old),
          new: value(change.new),
        });
  return {
    list,
    total,
    items: entries.map((entry) => ({
      entry,
      now,
      who: who(entry),
      byAgent: t('ticketing.history.by-agent'),
      what: entry.changes.map(what),
    })),
    again: () => setRound(round + 1),
  };
}

/** A failed read beside the entries read before: of a further page, or of the ones shown. Null: none failed. */
export function HistoryFailed({ history }: { readonly history: TaskHistory }) {
  const { list } = history;
  if (list.rows === null || list.code === null) return null;
  return (
    <FailedRead
      textKey="ticketing.history.failed"
      code={list.code}
      retry={list.paging.failed ? list.paging.loadMore : history.again}
      retryKey="ticketing.history.retry"
      testId="task.history.more-failed"
    />
  );
}

/** What stands instead of the entries: that they load, why their read failed ("Try again"), or that there is none. */
export function HistoryState({ history }: { readonly history: TaskHistory }) {
  const { t } = useI18n();
  const { list } = history;
  if (list.rows === null && list.code !== null)
    return (
      <FailedRead
        textKey="ticketing.history.failed"
        code={list.code}
        retry={history.again}
        retryKey="ticketing.history.retry"
        testId="task.history.error"
      />
    );
  if (list.rows === null)
    return (
      <p className="text-gray-600" data-testid="task.history.loading">
        {t('ticketing.history.loading')}
      </p>
    );
  return (
    <p className="text-gray-700" data-testid="task.history.empty">
      {t('ticketing.history.empty')}
    </p>
  );
}

export function HistoryTab({ orgId, taskId }: TaskTabProps) {
  const { t } = useI18n();
  const history = useTaskHistory(orgId, taskId, OVERVIEW_LIMIT);
  const { list, items, total } = history;
  const page = `/o/${encodeURIComponent(orgId)}/t/${encodeURIComponent(taskId)}/history`;
  return (
    // the design's card "History": its title, the entries as its rows
    <Card title={t('ticketing.history.heading')} titleId={`${taskId}-history`} headBelow={16} testId="task.history">
      <div className={CARD_BODY} aria-busy={list.rows === null && list.code === null} data-testid="task.history.body">
        <HistoryFailed history={history} />
        {items.length === 0 ? (
          <HistoryState history={history} />
        ) : (
          <Overview total={total} more={list.more} allTo={page} testId="task.history.overview">
            <div className="-mx-4">
              <HistoryHead />
              <OverviewList
                items={items.slice(0, OVERVIEW_LIMIT).map((item): HistoryItem => ({ ...item, allTo: page }))}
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
  /** One line per change of the entry. */
  readonly what: readonly string[];
  /** On the tab: the page that shows every change of an entry of more than ten. */
  readonly allTo?: string;
}

export const historyItemKey = (item: HistoryItem): string => item.entry.key;
export const sameHistoryItem = (a: HistoryItem, b: HistoryItem): boolean =>
  a.entry.at === b.entry.at &&
  a.now === b.now &&
  a.who === b.who &&
  a.what.join('\n') === b.what.join('\n') &&
  a.entry.byAgent === b.entry.byAgent;
export const historyAttributes = (item: HistoryItem) => ({
  'data-testid': 'task.history.entry',
  'data-field': item.entry.changes.map((change) => change.field).join(' '),
  'data-source': item.entry.source,
});

export function HistoryRow({ item }: RowProps<HistoryItem>) {
  const { t } = useI18n();
  const { entry, allTo } = item;
  const lines = allTo === undefined ? item.what : item.what.slice(0, OVERVIEW_LIMIT);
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
      <div className="col-span-2 flex min-w-0 flex-col gap-1 font-semibold text-gray-900 md:col-span-1">
        {lines.map((line, index) => (
          <p
            key={entry.changes[index]!.field}
            className="whitespace-pre-wrap [overflow-wrap:anywhere]"
            data-testid="task.history.what"
          >
            {line}
          </p>
        ))}
        {allTo !== undefined && item.what.length > OVERVIEW_LIMIT && (
          <Link
            to={allTo}
            className="inline-flex min-h-11 items-center self-start font-normal underline md:min-h-8"
            data-testid="task.history.changes"
          >
            {t('ticketing.history.more')}
          </Link>
        )}
      </div>
    </div>
  );
}

/** The columns of a history row and of its head: the time and who on one line and the change below on a phone; from
 *  `md` the card table's three columns When, Who and Change. */
const COLUMNS = 'grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 md:grid-cols-[160px_200px_minmax(0,1fr)] md:gap-x-4';
