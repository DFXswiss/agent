// Tab "History" of a task (ADR-455 section 1): who changed which field when, old → new, oldest first – the join of the
// task's audit rows and its verified `task.meta` / `task.fields` events (`core/tasks/history.ts`). Each entry names the
// actor (a person by the member directory – for an agent account the person behind it, marked "by agent" –, an agent
// session, a device, the platform), the time, the field and
// both values; created, captured or imported, closed, reopened, linked and unlinked read as sentences. A sealed value
// the browser holds no key for shows as "locked", an initial value an older hub did not record as "not recorded". When
// the audit had more pages than are read, the tab says how far it read.
import { useEffect, useMemo, useState } from 'react';
import { formatEventTime, localTimeZone } from '../../../core/i18n';
import { AGENT, DEVICE } from '../../../core/log/state';
import type { FieldDef } from '../../../core/tasks/fields';
import {
  type HistoryEntry,
  historyEntries,
  type HistorySource,
  type HistoryValue,
  loadHistory,
  selectHistoryEvents,
} from '../../../core/tasks/history';
import { sendErrorCode } from '../../../core/tasks/send';
import { STATUSES } from '../../../core/tasks/tickets';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useDefsByTopic, useLabels, valueText } from '../../screens/tasks/fieldkit';
import { useDirectory, useOrgView } from '../../screens/tasks/hooks';
import { topicLabel, useTopics } from '../../screens/tasks/tickets';
import { useAppEnv } from '../../shell/context';
import '../../../core/i18n/lazy/ticketing';

type Loaded =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly code: string }
  | ({ readonly status: 'ready' } & HistorySource);

const LOADING: Loaded = { status: 'loading' };

/** The sentences of an event of the task (no old → new). */
const EVENTS = new Set(['created', 'captured', 'imported', 'closed', 'reopened', 'linked', 'unlinked', 'sealed']);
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

export function HistoryTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const tasks = useStore((state) => state.tasks.tasks, app.store);
  const wg = tasks[taskId]?.wg_id ?? '';
  const { state } = useOrgView(orgId);
  const directory = useDirectory(orgId, state !== null);
  const topics = useTopics(orgId);
  const byTopic = useDefsByTopic(orgId);
  const labels = useLabels(orgId);
  const now = useNow(false);
  const [round, setRound] = useState(0);
  // what was read, for the reading it belongs to (a new reading shows "loading" until it answers)
  const reading = `${orgId} ${wg} ${taskId} ${round}`;
  const [answer, setAnswer] = useState<{ readonly reading: string; readonly loaded: Loaded } | null>(null);
  const loaded: Loaded = answer?.reading === reading ? answer.loaded : LOADING;
  useEffect(() => {
    if (wg === '') return;
    let live = true;
    const done = (next: Loaded) => {
      if (live) setAnswer({ reading, loaded: next });
    };
    loadHistory(app.tasks, orgId, wg, taskId)
      .then((source) => done({ status: 'ready', ...source }))
      .catch((failure: unknown) => done({ status: 'error', code: sendErrorCode(failure) }));
    return () => {
      live = false;
    };
  }, [app, orgId, wg, taskId, reading]);
  const events = useStore(
    useMemo(() => selectHistoryEvents(wg, taskId), [wg, taskId]),
    app.store,
  );
  const entries = useMemo(() => {
    if (loaded.status !== 'ready') return [];
    const principals = state?.principals;
    return historyEntries(loaded.rows, events, {
      kindOf: (id) => principals?.get(id)?.kind ?? 'user',
      isAgent: (id) => principals?.get(id)?.kind === AGENT,
    });
  }, [loaded, events, state]);
  const defs = useMemo(
    () => new Map([...byTopic.values()].flat().map((def): [string, FieldDef] => [def.id, def])),
    [byTopic],
  );
  const unreadable = new Set(loaded.status === 'ready' ? loaded.unreadable : []);
  const who = (entry: HistoryEntry): string => {
    if (entry.actor === null) return t('ticketing.history.platform');
    if (entry.actorKind === DEVICE) return t('ticketing.history.device');
    if (entry.actorKind === 'main_agent' || entry.actorKind === 'subagent') return t('ticketing.history.agent');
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
      case 'code':
        return t(
          (STATUSES as readonly string[]).includes(item.value)
            ? `tickets.status.${item.value}`
            : `tickets.urgency.${item.value}`,
        );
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
        const number = tasks[item.other]?.number;
        // the linked task as its number; one the hub refused to show "a task you cannot read" (ADR-455 section 4)
        const other =
          number !== undefined
            ? t('ticketing.history.number', { number })
            : unreadable.has(item.other)
              ? t('ticketing.history.unreadable')
              : t('ticketing.links.unknown');
        return t('ticketing.history.link', { side: t(`ticketing.link.${item.side}`), task: other });
      }
    }
  };
  const time = (at: number) => formatEventTime(at, { locale, timeZone: localTimeZone(), now });
  return (
    <section className="flex flex-col gap-3" data-testid="task.history" aria-busy={loaded.status === 'loading'}>
      <h2 className="font-semibold">{t('ticketing.history.heading')}</h2>
      {loaded.status === 'loading' && (
        <p className="text-gray-600" data-testid="task.history.loading">
          {t('ticketing.history.loading')}
        </p>
      )}
      {loaded.status === 'error' && (
        <div role="alert" className="flex flex-wrap items-center gap-2 text-red-800" data-testid="task.history.error">
          <span>{t('ticketing.history.failed', { reason: error(loaded.code).title })}</span>
          <button type="button" className="min-h-11 underline" onClick={() => setRound(round + 1)}>
            {t('ticketing.history.retry')}
          </button>
        </div>
      )}
      {loaded.status === 'ready' && !loaded.complete && (
        <p className="text-sm text-gray-700" data-testid="task.history.partial">
          {t('ticketing.history.partial', { count: loaded.rows.length })}
        </p>
      )}
      {loaded.status === 'ready' && entries.length === 0 && (
        <p className="text-gray-700" data-testid="task.history.empty">
          {t('ticketing.history.empty')}
        </p>
      )}
      {entries.length > 0 && (
        <ol className="flex flex-col gap-2" data-testid="task.history.list">
          {entries.map((entry) => (
            <li
              key={entry.key}
              className="flex flex-col gap-1 rounded border border-gray-200 p-2 text-sm"
              data-testid="task.history.entry"
              data-field={entry.field}
              data-source={entry.source}
            >
              <div className="flex flex-wrap items-center gap-x-2 text-xs text-gray-600">
                <time dateTime={new Date(entry.at).toISOString()} data-testid="task.history.time">
                  {time(entry.at)}
                </time>
                <span data-testid="task.history.who">{who(entry)}</span>
                {entry.byAgent && (
                  <span className="rounded bg-purple-100 px-2 text-purple-900" data-testid="task.history.by-agent">
                    {t('ticketing.history.by-agent')}
                  </span>
                )}
              </div>
              {EVENTS.has(entry.field) ? (
                <p data-testid="task.history.what">
                  {t(`ticketing.history.event.${entry.field}`, {
                    old: value(entry.old),
                    new: value(entry.new),
                  })}
                </p>
              ) : (
                <p className="whitespace-pre-wrap break-words" data-testid="task.history.what">
                  {t('ticketing.history.change', {
                    field: fieldName(entry.field),
                    old: value(entry.old),
                    new: value(entry.new),
                  })}
                </p>
              )}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
