// The ticket filters of both task lists (E-41, ADR-107 sections 2 and 7): the situation of the open tasks (the start
// page's tiles, HOT-53), status, urgency, person and topic go to the hub (the list key,
// `core/tasks/filters.ts`); GitHub organisation and repository are sealed and filtered in the browser over the loaded
// rows with the bounded scan of the title search (`scan.ts`).
import { useId, useMemo } from 'react';
import { formatNumber } from '../../../core/i18n';
import { filterKey, MINE, NONE, type Order, type Overview, OVERVIEWS } from '../../../core/tasks/filters';
import { STATUSES, URGENCIES } from '../../../core/tasks/tickets';
import { useI18n } from '../../i18n';
import type { FilterChip } from '../../calm/FilterBar';
import { usePeopleOf, useTopicsOf } from './tickets';
import '../../../core/i18n/lazy/tickets';

/** The chosen ticket filters ("" = any). */
export interface TicketFilterValues {
  /** A situation of the open tasks (`answer`, `person`, `merge`, `decision`, `stuck`, `result`, `todo`, `working`) or "". */
  readonly overview: string;
  readonly status: string;
  readonly urgency: string;
  /** A user ID, `none` or "". */
  readonly assignee: string;
  /** A topic ID, `none` or "". */
  readonly topic: string;
  readonly githubOrg: string;
  readonly githubRepo: string;
}

export const NO_FILTERS: TicketFilterValues = {
  overview: '',
  status: '',
  urgency: '',
  assignee: '',
  topic: '',
  githubOrg: '',
  githubRepo: '',
};

/** Whether any ticket filter is set. */
export const ticketFiltered = (values: TicketFilterValues): boolean =>
  Object.values(values).some((value) => value.trim() !== '');

/**
 * The list key of the hub filters with the state filter `state` and the order `order` (latest activity, the default,
 * stays out of the key: the list is the same one the other screens load); `mine`: "My tasks" of the dashboard, the
 * tasks the reader created or is assigned to (the hub applies and counts it).
 */
export const hubKey = (
  state: string | null,
  values: TicketFilterValues,
  order: Order = 'activity',
  mine = false,
): string | null =>
  filterKey({
    state,
    status: values.status || null,
    urgency: values.urgency || null,
    assignee: values.assignee || null,
    topic: values.topic || null,
    overview: values.overview || null,
    mine: mine ? MINE : null,
    order: order === 'activity' ? null : order,
  });

const NO_SKIP: ReadonlySet<string> = new Set();

/**
 * The ticket filters that are set, each as a chip of the filter bar that clears it (ADR-796 C5; `ui/calm/FilterBar.tsx`): the situation of the
 * open tasks, status, urgency, person, topic, GitHub organisation and repository in the words their controls use.
 * `skip` leaves out the ones another control names already (the filter bar's own chips, a counter's situation).
 */
export function useTicketChips(
  org: string,
  values: TicketFilterValues,
  onChange: (values: TicketFilterValues) => void,
  skip: ReadonlySet<string> = NO_SKIP,
  orgs?: readonly string[],
): FilterChip[] {
  const { t } = useI18n();
  const orgList = useMemo(() => orgs ?? [org], [orgs, org]);
  const people = usePeopleOf(orgList);
  const topicsBy = useTopicsOf(orgList);
  // a person or topic the page cannot name (a view that names one that is gone) is said in words, never as its ID
  const named = (found: { readonly name: string } | undefined, none: string, unknown: string, value: string) =>
    value === NONE ? none : (found?.name ?? unknown);
  const words: Readonly<Record<keyof TicketFilterValues, readonly [string, (value: string) => string]>> = {
    overview: [t('tickets.field.overview'), (value) => t(`tickets.overview.${value}`)],
    status: [t('tickets.field.status'), (value) => t(`tickets.status.${value}`)],
    urgency: [t('tickets.field.urgency'), (value) => t(`tickets.urgency.${value}`)],
    assignee: [
      t('tickets.field.person'),
      (value) =>
        named(
          people.find((person) => person.id === value),
          t('tickets.filter.none-person'),
          t('tickets.filter.unknown-person'),
          value,
        ),
    ],
    topic: [
      t('tickets.field.topic'),
      (value) =>
        named(
          [...topicsBy.values()].flat().find((topic) => topic.id === value),
          t('tickets.filter.none-topic'),
          t('tickets.filter.unknown-topic'),
          value,
        ),
    ],
    githubOrg: [t('tickets.field.github-org'), (value) => value.trim()],
    githubRepo: [t('tickets.field.github-repo'), (value) => value.trim()],
  };
  return (Object.keys(words) as (keyof TicketFilterValues)[])
    .filter((name) => values[name].trim() !== '' && !skip.has(name))
    .map((name) => ({
      key: name,
      label: words[name][0],
      value: words[name][1](values[name]),
      onRemove: () => onChange({ ...values, [name]: '' }),
    }));
}

/** A select as wide as its longest choice up to 280 px from `sm` (as the selects of the filter card): a long name of a
 *  person or a topic never makes the page scroll sideways. */
const SELECT = 'min-h-11 min-w-0 max-w-full flex-1 rounded border border-gray-300 px-2 sm:max-w-[280px] sm:flex-none';
const FIELD = 'flex w-full min-w-0 max-w-full items-center gap-2 sm:w-auto';

/** The ticket filters another control of the screen shows already (the header of a shown table column). */
export type HiddenFilter = 'status' | 'urgency' | 'assignee' | 'topic' | 'githubOrg' | 'githubRepo';

const NOTHING_HIDDEN: ReadonlySet<HiddenFilter> = new Set();

/** The chosen value as an option of its own while no known choice is it (`label`: its words as unknown); none else. */
function unknown(
  value: string,
  known: readonly { readonly id: string }[],
  label: string,
): readonly { readonly value: string; readonly label: string }[] {
  return value === '' || value === NONE || known.some((item) => item.id === value) ? [] : [{ value, label }];
}

export function TicketFilters({
  org,
  orgs,
  values,
  onChange,
  hidden = NOTHING_HIDDEN,
  includeOverview = true,
  overviewCounts,
}: {
  readonly org: string;
  /** The organizations whose people and topics are offered (the task dashboard, ADR-108; default `org` alone). */
  readonly orgs?: readonly string[];
  readonly values: TicketFilterValues;
  readonly onChange: (values: TicketFilterValues) => void;
  /** Filters left out here: the table shows them in the header of their column (never the same filter twice). */
  readonly hidden?: ReadonlySet<HiddenFilter>;
  /** The organization overview shows this select behind "More filters" of its filter bar; board mode leaves it out. */
  readonly includeOverview?: boolean;
  /** Hub counts shown beside overview options once the counter request has completed. */
  readonly overviewCounts?: Readonly<Record<Overview, number>> | undefined;
}) {
  const { t, locale } = useI18n();
  const id = useId();
  const orgList = useMemo(() => orgs ?? [org], [orgs, org]);
  const people = usePeopleOf(orgList);
  const topicsBy = useTopicsOf(orgList);
  const topics = useMemo(() => [...topicsBy.values()].flat(), [topicsBy]);
  const overviewOptions = OVERVIEWS.map((value) => {
    const label = t(`tickets.overview.${value}`);
    const count = overviewCounts?.[value];
    return { value, label: count === undefined ? label : `${label} (${formatNumber(count, locale)})` };
  });
  const set = (patch: Partial<TicketFilterValues>) => onChange({ ...values, ...patch });
  const select = (
    name: 'overview' | 'status' | 'urgency' | 'assignee' | 'topic',
    label: string,
    options: readonly { readonly value: string; readonly label: string }[],
  ) =>
    (name === 'overview' ? !includeOverview : hidden.has(name)) ? null : (
      <div className={FIELD}>
        <label htmlFor={`${id}-${name}`} className="text-sm">
          {label}
        </label>
        <select
          id={`${id}-${name}`}
          className={SELECT}
          value={values[name]}
          onChange={(event) => set({ [name]: event.target.value } as Partial<TicketFilterValues>)}
          data-testid={`tickets.filter.${name}`}
        >
          <option value="">{t('tickets.filter.any')}</option>
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </div>
    );
  const text = (name: 'githubOrg' | 'githubRepo', label: string, placeholder: string, testId: string) =>
    hidden.has(name) ? null : (
      <div className="flex w-full min-w-0 flex-col gap-1 sm:w-auto">
        <label htmlFor={`${id}-${name}`} className="text-sm">
          {label}
        </label>
        <input
          id={`${id}-${name}`}
          type="search"
          className="min-h-11 rounded border border-gray-300 px-2"
          value={values[name]}
          placeholder={placeholder}
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          onChange={(event) => set({ [name]: event.target.value } as Partial<TicketFilterValues>)}
          data-testid={testId}
        />
      </div>
    );
  return (
    <div className="flex flex-wrap items-end gap-x-4 gap-y-2" data-testid="tickets.filters">
      {select('overview', t('tickets.field.overview'), overviewOptions)}
      {select(
        'status',
        t('tickets.field.status'),
        STATUSES.map((value) => ({ value, label: t(`tickets.status.${value}`) })),
      )}
      {select(
        'urgency',
        t('tickets.field.urgency'),
        URGENCIES.map((value) => ({ value, label: t(`tickets.urgency.${value}`) })),
      )}
      {select('assignee', t('tickets.field.person'), [
        { value: NONE, label: t('tickets.filter.none-person') },
        ...people.map((person) => ({ value: person.id, label: person.name })),
        // a person the page cannot name (a saved view's): named as unknown in the select, never by its ID
        ...unknown(values.assignee, people, t('tickets.filter.unknown-person')),
      ])}
      {select('topic', t('tickets.field.topic'), [
        { value: NONE, label: t('tickets.filter.none-topic') },
        ...topics.map((topic) => ({ value: topic.id, label: topic.name })),
        ...unknown(values.topic, topics, t('tickets.filter.unknown-topic')),
      ])}
      {text(
        'githubOrg',
        t('tickets.field.github-org'),
        t('tickets.filter.github-org.placeholder'),
        'tickets.filter.github-org',
      )}
      {text(
        'githubRepo',
        t('tickets.field.github-repo'),
        t('tickets.filter.github-repo.placeholder'),
        'tickets.filter.github-repo',
      )}
    </div>
  );
}
