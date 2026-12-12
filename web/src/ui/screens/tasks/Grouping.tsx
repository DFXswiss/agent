// Grouping of the task dashboard (ADR-455 section 5a): the choice "Group by" (topic, label, status, urgency, person or a
// single-choice field of the topic filter) with the one-click "Group by topic" beside the view switch, the names of
// the groups and the header of a group (its name and count; a click collapses or expands it). The list (`TaskTable`)
// and the table (`TableView`) group their loaded rows with `core/tasks/grouping.ts`; a saved view keeps the grouping
// and the collapsed groups.
import { useId, useMemo } from 'react';
import { formatNumber } from '../../../core/i18n';
import type { FieldDef } from '../../../core/tasks/fields';
import {
  COLLAPSED_MAX,
  collapsedKeys,
  type Group,
  GROUP_BYS,
  LOCKED,
  NO_VALUE,
  personGroups,
  UNKNOWN,
} from '../../../core/tasks/grouping';
import type { Label } from '../../../core/tasks/labels';
import { type PeopleCounts, PERSON, type PersonCount } from '../../../core/tasks/people';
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
  /** By responsible person (`PERSON`): the hub's counts per person, null while not read or failed (`people.ts`). */
  readonly people?: PeopleCounts | null;
}

/** The groups of `groups` in the order of the grouping `group` (by person: `personGroups`). */
export function arranged<T>(groups: Group<T>[], group: GroupProps): Group<T>[] {
  return group.by === PERSON ? personGroups(groups, group.people ?? null) : groups;
}

/** The hub's figures and the state of a grouping by person above its groups: failed, or not every person named. */
export function PeopleStatus({ people, failed }: { readonly people: PeopleCounts | null; readonly failed: boolean }) {
  const { t, locale } = useI18n();
  if (failed) {
    return (
      <p role="alert" className="text-sm text-red-800" data-testid="tasks.group.person.failed">
        {t('ticketing.group.person.failed')}
      </p>
    );
  }
  if (people === null || people.complete) return null;
  return (
    <p role="status" className="text-sm text-gray-700" data-testid="tasks.group.person.incomplete">
      {t('ticketing.group.person.incomplete', { max: formatNumber(people.order.length, locale) })}
    </p>
  );
}

/** The word of the group without a value, by grouping. */
const EMPTY: Readonly<Record<string, string>> = { topic: 'topic', labels: 'labels', assignee: 'assignee' };

/** The choice "Group by" and the one-click "Group by topic". */
export function GroupControl({
  value,
  onChange,
  fields,
  person = false,
}: {
  readonly value: Grouping;
  readonly onChange: (value: Grouping) => void;
  /** The custom fields of the topic filter: its single-choice fields can group. */
  readonly fields: readonly FieldDef[];
  /** Offer the grouping by responsible person (the hub has `work_management` on). */
  readonly person?: boolean;
}) {
  const { t, locale } = useI18n();
  const id = useId();
  // the built-ins and the single-choice fields of the topic filter (`value` is a grouping that applies, `groupingFor`)
  const singles = fields.filter((field) => field.type === 'single' && field.archived !== true);
  const choices = [
    ...GROUP_BYS.map((by) => ({ by, name: t(`ticketing.column.${by}`) })),
    ...(person ? [{ by: PERSON, name: t('ticketing.group.person') }] : []),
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
        case PERSON:
          return people.find((person) => person.id === key)?.name ?? t('names.person.unknown');
        default:
          return options.get(key) ?? t('ticketing.option.unknown');
      }
    };
  }, [t, topicsBy, labels, people, fields, by]);
}

/**
 * The header of a group: its name and count; a click collapses or expands it. By responsible person with the hub's
 * figures of the person (`person`): the open tasks and those active now, and how many of them are loaded when not all.
 */
export function GroupHeader({
  group,
  name,
  count,
  collapsed,
  onToggle,
  person = null,
}: {
  readonly group: string;
  readonly name: string;
  readonly count: number;
  readonly collapsed: boolean;
  readonly onToggle: () => void;
  readonly person?: PersonCount | null;
}) {
  const { t, locale } = useI18n();
  const text =
    person === null
      ? t('ticketing.group.header', { name, count: formatNumber(count, locale) })
      : t('ticketing.group.person.header', {
          name,
          open: formatNumber(person.open, locale),
          active: formatNumber(person.active, locale),
        });
  return (
    <button
      type="button"
      className="flex min-h-11 w-full min-w-0 items-center gap-2 text-left font-semibold"
      aria-expanded={!collapsed}
      onClick={onToggle}
      data-testid="tasks.group.header"
      data-group={group}
      {...(person !== null && { 'data-open': person.open, 'data-active': person.active })}
    >
      <span aria-hidden="true">{collapsed ? '▸' : '▾'}</span>
      <span className="min-w-0 break-words">{text}</span>
      {person !== null && count !== person.open && (
        <span className="text-sm font-normal text-gray-700" data-testid="tasks.group.header.shown">
          {t('ticketing.group.person.shown', { shown: formatNumber(count, locale) })}
        </span>
      )}
    </button>
  );
}
