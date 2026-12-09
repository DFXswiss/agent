// Grouping of the task dashboard (ADR-455 section 5a): the choice "Group by" (topic, label, status, urgency, person or a
// single-choice field of the topic filter) with the one-click "Group by topic" beside the view switch, the names of
// the groups and the header of a group (its name and count; a click collapses or expands it). The list (`TaskTable`)
// and the table (`TableView`) group their loaded rows with `core/tasks/grouping.ts`; a saved view keeps the grouping
// and the collapsed groups.
import { useId, useMemo } from 'react';
import { formatNumber } from '../../../core/i18n';
import type { FieldDef } from '../../../core/tasks/fields';
import { COLLAPSED_MAX, collapsedKeys, GROUP_BYS, LOCKED, NO_VALUE, UNKNOWN } from '../../../core/tasks/grouping';
import type { Label } from '../../../core/tasks/labels';
import { fieldColumn } from '../../../core/tasks/table';
import { useI18n } from '../../i18n';
import { topicLabel, usePeopleOf, useTopicsOf } from './tickets';
import '../../../core/i18n/lazy/names';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

/** The grouping of the dashboard: none, or a grouping with its collapsed groups. */
export interface Grouping {
  readonly by: string | null;
  readonly collapsed: readonly string[];
}

export const NO_GROUPING: Grouping = { by: null, collapsed: [] };

/** What the list and the table need to group: the grouping, its names and collapsing a group. */
export interface GroupProps {
  readonly by: string;
  readonly collapsed: readonly string[];
  readonly name: (key: string) => string;
  readonly onToggle: (key: string) => void;
}

/** The word of the group without a value, by grouping. */
const EMPTY: Readonly<Record<string, string>> = { topic: 'topic', labels: 'labels', assignee: 'assignee' };

/** The choice "Group by" and the one-click "Group by topic". */
export function GroupControl({
  value,
  onChange,
  fields,
}: {
  readonly value: Grouping;
  readonly onChange: (value: Grouping) => void;
  /** The custom fields of the topic filter: its single-choice fields can group. */
  readonly fields: readonly FieldDef[];
}) {
  const { t, locale } = useI18n();
  const id = useId();
  // the built-ins and the single-choice fields of the topic filter (`value` is a grouping that applies, `groupingFor`)
  const singles = fields.filter((field) => field.type === 'single' && field.archived !== true);
  const choices = [
    ...GROUP_BYS.map((by) => ({ by, name: t(`ticketing.column.${by}`) })),
    ...singles.map((field) => ({ by: fieldColumn(field.id), name: field.name })),
  ];
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="tasks.group">
      <label htmlFor={id} className="text-sm">
        {t('ticketing.group.label')}
      </label>
      <select
        id={id}
        className="min-h-11 min-w-0 max-w-full rounded border border-gray-300 px-2"
        value={value.by ?? ''}
        onChange={(event) => onChange({ by: event.target.value === '' ? null : event.target.value, collapsed: [] })}
        data-testid="tasks.group.by"
      >
        <option value="">{t('ticketing.group.off')}</option>
        {choices.map((choice) => (
          <option key={choice.by} value={choice.by}>
            {choice.name}
          </option>
        ))}
      </select>
      <button
        type="button"
        className={`min-h-11 rounded border border-gray-300 px-3 text-sm ${
          value.by === 'topic' ? 'bg-blue-700 text-white' : 'bg-white'
        }`}
        aria-pressed={value.by === 'topic'}
        onClick={() => onChange(value.by === 'topic' ? NO_GROUPING : { by: 'topic', collapsed: [] })}
        data-testid="tasks.group.topic"
      >
        {t('ticketing.group.topic')}
      </button>
      {/* a further collapse is refused (`toggleCollapsed`): a view keeps at most COLLAPSED_MAX collapsed groups */}
      {value.by !== null && collapsedKeys(value.collapsed).length >= COLLAPSED_MAX && (
        <p role="status" className="text-sm text-gray-700" data-testid="tasks.group.collapsed-max">
          {t('ticketing.group.collapsed-max', { max: formatNumber(COLLAPSED_MAX, locale) })}
        </p>
      )}
    </div>
  );
}

/** The name of a group of the grouping `by` in the organizations `orgs`. */
export function useGroupName(
  orgs: readonly string[],
  by: string,
  fields: readonly FieldDef[],
  labels: ReadonlyMap<string, readonly Label[]>,
): (key: string) => string {
  const { t } = useI18n();
  const topicsBy = useTopicsOf(orgs);
  const people = usePeopleOf(orgs);
  return useMemo(() => {
    const topics = [...topicsBy.values()].flat();
    const allLabels = [...labels.values()].flat();
    // the option labels of the topic's fields (a field grouping's keys are option IDs)
    const options = new Map(
      fields.flatMap((item) => (item.options ?? []).map((option): [string, string] => [option.id, option.label])),
    );
    return (key: string): string => {
      if (key === NO_VALUE) return t(`ticketing.group.empty.${EMPTY[by] ?? 'value'}`);
      // values not read yet, or locked: no value is known, so the row is in no group of a value
      if (key === UNKNOWN) return t('ticketing.value.loading');
      if (key === LOCKED) return t('ticketing.group.locked');
      switch (by) {
        case 'topic':
          return topicLabel(t, topics, key);
        case 'labels':
          return allLabels.find((label) => label.id === key)?.name ?? t('ticketing.label.unknown');
        case 'status':
          return t(`tickets.status.${key}`);
        case 'urgency':
          return t(`tickets.urgency.${key}`);
        case 'assignee':
          return people.find((person) => person.id === key)?.name ?? t('names.person.unknown');
        default:
          return options.get(key) ?? t('ticketing.option.unknown');
      }
    };
  }, [t, topicsBy, labels, people, fields, by]);
}

/** The header of a group: its name and count; a click collapses or expands it. */
export function GroupHeader({
  group,
  name,
  count,
  collapsed,
  onToggle,
}: {
  readonly group: string;
  readonly name: string;
  readonly count: number;
  readonly collapsed: boolean;
  readonly onToggle: () => void;
}) {
  const { t, locale } = useI18n();
  return (
    <button
      type="button"
      className="flex min-h-11 w-full min-w-0 items-center gap-2 text-left font-semibold"
      aria-expanded={!collapsed}
      onClick={onToggle}
      data-testid="tasks.group.header"
      data-group={group}
    >
      <span aria-hidden="true">{collapsed ? '▸' : '▾'}</span>
      <span className="min-w-0 break-words">
        {t('ticketing.group.header', { name, count: formatNumber(count, locale) })}
      </span>
    </button>
  );
}
