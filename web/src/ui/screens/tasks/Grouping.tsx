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
import type { TaskRow } from '../../../core/store/slices/tasks';
import { fieldColumn } from '../../../core/tasks/table';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import { useLabeler } from '../../work/TaskName';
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
  /** A filter of the browser narrows the rows (the hub's figures do not know it): no group without rows. */
  readonly narrowed?: boolean;
}

/** The groups of `groups` in the order of the grouping `group` (by person: `personGroups`). */
export function arranged<T>(groups: Group<T>[], group: GroupProps): Group<T>[] {
  return group.by === PERSON ? personGroups(groups, group.people ?? null, group.narrowed ?? false) : groups;
}

/** A row of a grouped list: a task in one of its groups (a task with two labels is a row of each). */
export interface GroupEntry<T> {
  readonly group: string;
  readonly id: string;
  readonly row: T;
}

export const entryKey = <T,>(entry: GroupEntry<T>): string => `${entry.group}|${entry.id}`;

/** The task of an entry: the same one in every group it stands in. */
export const entryTask = <T,>(entry: GroupEntry<T>): string => entry.id;

/** The rows of the groups in the order shown; a collapsed group has none. */
export const groupEntries = <T,>(
  groups: readonly Group<T>[],
  collapsed: readonly string[],
  idOf: (row: T) => string,
): GroupEntry<T>[] =>
  groups
    .filter((group) => !collapsed.includes(group.key))
    .flatMap((group) => group.rows.map((row) => ({ group: group.key, id: idOf(row), row })));

/**
 * The groups a window of `shown` rows stands for: those of its rows and the collapsed ones between them, before the
 * first row of all only at the start of the list and after the last one only at its end - so the headers in the
 * document are bounded as the rows are. `held`: the group whose header has the focus, which no move takes away.
 */
export function shownGroups<T>(
  groups: readonly Group<T>[],
  shown: readonly GroupEntry<T>[],
  { atStart, atEnd, held }: { readonly atStart: boolean; readonly atEnd: boolean; readonly held: string | null },
): readonly Group<T>[] {
  const at = shown.map((entry) => groups.findIndex((group) => group.key === entry.group));
  const from = atStart || at.length === 0 ? 0 : Math.min(...at);
  const to = atEnd || at.length === 0 ? groups.length - 1 : Math.max(...at);
  return groups.filter((group, index) => (index >= from && index <= to) || group.key === held);
}

/**
 * The hub's figures and the state of a grouping by person above its groups: failed, not every person named, or a
 * filter of the browser that narrows the rows but not the hub's figures (`narrowed`).
 */
export function PeopleStatus({
  people,
  failed,
  narrowed = false,
  counting = false,
}: {
  readonly people: PeopleCounts | null;
  readonly failed: boolean;
  readonly narrowed?: boolean;
  /** The hub is counting the figures (KEPT-COUNTS): no figure yet, said calmly. */
  readonly counting?: boolean;
}) {
  const { t, locale } = useI18n();
  if (failed) {
    return (
      <p role="alert" className="text-sm text-red-800" data-testid="tasks.group.person.failed">
        {t('ticketing.group.person.failed')}
      </p>
    );
  }
  if (counting) {
    return (
      <p role="status" className="text-sm text-gray-700" data-testid="tasks.group.person.counting">
        {t('ticketing.group.person.counting')}
      </p>
    );
  }
  if (people === null) return null;
  return (
    <>
      {!people.complete && (
        <p role="status" className="text-sm text-gray-700" data-testid="tasks.group.person.incomplete">
          {t('ticketing.group.person.incomplete', { max: formatNumber(people.order.length, locale) })}
        </p>
      )}
      {narrowed && (
        <p role="status" className="text-sm text-gray-700" data-testid="tasks.group.person.narrowed">
          {t('ticketing.group.person.narrowed')}
        </p>
      )}
    </>
  );
}

/** How a task is named in the alert of `UnresolvedOpeners`: its number, else its ID. */
const taskName = (row: TaskRow): string => (typeof row.number === 'number' ? `#${row.number}` : row.task_id);

/**
 * By person: the tasks whose opener can never be known (`attributionOf`: no user or agent of the verified log opened
 * them) - a defect, named here and put into no group, never into a group "without a person".
 */
export function UnresolvedOpeners({ rows }: { readonly rows: readonly TaskRow[] }) {
  const { t } = useI18n();
  // work management on: a task by its key where its topic has keys (ADR-906 section 2; WM-06)
  const labeler = useLabeler(rows[0]?.org_id ?? '');
  if (rows.length === 0) return null;
  const name = (row: TaskRow): string => {
    const label = labeler(row);
    return label !== null && label.kind === 'key' ? label.text : taskName(row);
  };
  return (
    <p role="alert" className="text-sm text-red-800" data-testid="tasks.group.person.unresolved">
      {t('ticketing.group.person.unresolved', { tasks: rows.map(name).join(', ') })}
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
      <PickerSelect
        id={id}
        className="min-h-11 min-w-0 max-w-full rounded border border-gray-300 px-2"
        options={[
          { value: '', label: t('ticketing.group.off') },
          ...choices.map((choice) => ({ value: choice.by, label: choice.name })),
        ]}
        value={value.by ?? ''}
        onChange={(by) => onChange({ by: by === '' ? null : by, collapsed: [] })}
        testId="tasks.group.by"
        overlay
      />
      <button
        type="button"
        className={`min-h-11 rounded border border-gray-300 px-4 text-sm ${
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
 * figures of the person (`person`): the open tasks and those active now, and how many of the open ones are shown
 * (`shown`: the open rows of the group, `openRows` - never its completed ones) when not all.
 */
export function GroupHeader({
  group,
  name,
  count,
  collapsed,
  onToggle,
  person = null,
  shown = count,
  buttonRef,
  describedBy,
}: {
  readonly group: string;
  readonly name: string;
  readonly count: number;
  readonly collapsed: boolean;
  readonly onToggle: () => void;
  readonly person?: PersonCount | null;
  readonly shown?: number;
  /** The header as the control of a collapsed drop target (WM-06: it holds the focus of a move into the group). */
  readonly buttonRef?: (node: HTMLElement | null) => void;
  /** The ID of what the header names besides its own text (a row waiting in the collapsed group). */
  readonly describedBy?: string;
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
      ref={buttonRef}
      type="button"
      className="flex min-h-11 w-full min-w-0 items-center gap-2 text-left font-semibold"
      aria-expanded={!collapsed}
      aria-describedby={describedBy}
      onClick={onToggle}
      data-testid="tasks.group.header"
      data-group={group}
      {...(person !== null && { 'data-open': person.open, 'data-active': person.active })}
    >
      <span aria-hidden="true">{collapsed ? '▸' : '▾'}</span>
      <span className="min-w-0 break-words">{text}</span>
      {person !== null && shown !== person.open && (
        <span className="text-sm font-normal text-gray-700" data-testid="tasks.group.header.shown">
          {t('ticketing.group.person.shown', { shown: formatNumber(shown, locale) })}
        </span>
      )}
    </button>
  );
}
