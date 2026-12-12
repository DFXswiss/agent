// The situation view by person (06-web.md section 4.0a, ADR-095 section 5): one row per person with open main agents
// in the workgroups the user reads (`GET /v1/orgs/{org}/people/agents`, 50 at a time, again after a reconnect) – the
// person's name (the signed directory), main agents, waiting for a decision, stuck, running, active subagents – the
// user's own row first ("You"), the others of the loaded pages by name. The start page shows the first ten rows and
// "Show all {n}" (`PeopleView`, ADR-796 C3); every person stands on the sub-page `/o/:org/people`
// (`PeopleScreen.tsx`), which shares the rows and the reading of the people with this file. A row opens the person's
// agents (`AgentList.tsx`). Works on a phone: one column, controls at least 44 px.
import { memo, useEffect, useMemo } from 'react';
import { loadPeople, orderPeople } from '../../../../core/agents/people';
import { formatNumber } from '../../../../core/i18n';
import type { OrgState } from '../../../../core/log/state';
import { peopleList, personOpen, setPersonOpen } from '../../../../core/agents/state';
import type { ListStatus, PersonRow as Person } from '../../../../core/store/slices/mainAgents';
import type { Directory } from '../../../../core/tasks/directory';
import { Overview as CalmOverview, OVERVIEW_LIMIT, OverviewList } from '../../../calm/Overview';
import { useLiveReload } from '../../../hooks/useLiveReload';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { RowAttributes, RowProps } from '../../../lists/WindowedList';
import { personName } from '../../../names/names';
import { useIdentities } from '../../../settings/sections/github/identities';
import { useAppEnv } from '../../../shell/context';
import { AgentList } from './AgentList';

/** The counters of a person row: test ID suffix and field. */
const COUNTS: readonly [string, keyof Person][] = [
  ['agents', 'agents'],
  ['needs_decision', 'needs_decision'],
  ['blocked', 'blocked'],
  ['working', 'working'],
  ['subagents', 'subagents_active'],
];

export interface PersonRowProps {
  /** The row is the content of an item of the calm overview list (the first rows of the start page), which frames
   *  its items itself; otherwise the content of a row of the shared windowed list, with its own line. */
  readonly plain?: boolean;
  readonly org: string;
  readonly person: Person;
  readonly name: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  readonly now: number;
}

function Row({ org, person, name, state, userId, directory, now, plain = false }: PersonRowProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  // in the store: a refresh, a moved window or a remount of the view keeps the row open
  const open = useStore((store) => personOpen(store.mainAgents, org, person.owner_id), app.store);
  const setOpen = (next: boolean) => setPersonOpen(app.store, org, person.owner_id, next);
  return (
    <div
      className={`flex flex-col gap-2 ${plain ? '' : 'border-b border-gray-100 px-2 py-2'}`}
      data-testid="agents.person"
      data-owner={person.owner_id}
    >
      <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
        <span className="font-medium" data-testid="agents.person.name">
          {name}
        </span>
        <ul className="flex flex-wrap gap-x-3 gap-y-1 text-sm text-gray-700">
          {COUNTS.map(([suffix, field]) => (
            <li key={suffix}>
              <span className="font-semibold text-gray-900" data-testid={`agents.person.count.${suffix}`}>
                {formatNumber(person[field] as number, locale)}
              </span>{' '}
              {t(`mainagent.people.count.${suffix}`)}
            </li>
          ))}
        </ul>
        <button
          type="button"
          className="min-h-11 self-start rounded border border-gray-300 px-3 text-sm"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          data-testid="agents.person.toggle"
        >
          {open ? t('mainagent.people.toggle.hide') : t('mainagent.people.toggle.show')}
        </button>
      </div>
      {open && (
        <AgentList
          org={org}
          owner={person.owner_id}
          person={name}
          state={state}
          userId={userId}
          directory={directory}
          now={now}
        />
      )}
    </div>
  );
}

/** A row renders again only when its own props change. */
export const PersonRow = memo(Row);

/** One of the first person rows of the start page, as the content of an item of the calm overview list. */
function OverviewPerson({ item }: RowProps<PersonRowProps>) {
  return <PersonRow {...item} plain />;
}

const personKey = (item: PersonRowProps): string => item.person.owner_id;
const OVERVIEW_ITEM = { 'data-testid': 'agents.people.overview.item' } as const;
const overviewItem = (): RowAttributes => OVERVIEW_ITEM;

/**
 * The person rows of `org`, kept current (loaded when shown and again after a reconnect), in the order of the page:
 * the user's own row first, the others of the loaded pages by name.
 */
export function usePeople(org: string, userId: string, directory: Directory) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  // the GitHub identities the agents act as are named from the user's identity records
  useIdentities();
  const people = useStore((store) => peopleList(store.mainAgents, org), app.store);
  useEffect(() => {
    void loadPeople(app.tasks, org);
  }, [app, org]);
  useLiveReload(app.store, () => void loadPeople(app.tasks, org, false, true));
  const nameOf = useMemo(
    () => (owner: string) => (owner === userId ? t('mainagent.people.you') : personName(t, directory, owner)),
    [t, directory, userId],
  );
  const order = useMemo(() => orderPeople(people.owners, userId, nameOf), [people.owners, userId, nameOf]);
  return { people, order, nameOf };
}

/** A failed read of the people, with "Try again" (`more`: the next page failed, the loaded rows stay). */
export function PeopleError({
  org,
  code,
  more,
}: {
  readonly org: string;
  readonly code: string;
  readonly more: boolean;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  return (
    <div role="alert" className="flex flex-wrap items-center gap-2 text-red-800" data-testid="agents.people.error">
      <span>{error(code).title}</span>
      <button
        type="button"
        className="min-h-11 underline"
        onClick={() => void loadPeople(app.tasks, org, more)}
        data-testid="agents.people.reload"
      >
        {t('attention.reload')}
      </button>
    </div>
  );
}

/** What stands in place of the rows while there are none: "Loading …", or that nobody has an open agent. */
export function PeopleWaiting({ status, rows }: { readonly status: ListStatus; readonly rows: number }) {
  const { t } = useI18n();
  return (
    <>
      {(status === 'idle' || (status === 'loading' && rows === 0)) && (
        <p className="text-sm text-gray-600" data-testid="agents.people.loading">
          {t('mainagent.people.loading')}
        </p>
      )}
      {status === 'ready' && rows === 0 && (
        <p className="text-sm text-gray-600" data-testid="agents.people.empty">
          {t('mainagent.people.empty')}
        </p>
      )}
    </>
  );
}

export interface PeopleViewProps {
  readonly org: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  readonly now: number;
  /** The sub-page with every person (`/o/:org/people`). */
  readonly allTo: string;
}

/**
 * The people on the start page (ADR-796 C3): the first ten rows in the page's order and the way to the sub-page with
 * all of them. "Show all {n}" names the number of people only once the hub delivered them all – the plain number of
 * its rows (rule E-58); while it has a further page the link names no number.
 */
export function PeopleView({ org, state, userId, directory, now, allTo }: PeopleViewProps) {
  const { t } = useI18n();
  const { people, order, nameOf } = usePeople(org, userId, directory);
  // the rows of the calm overview list (the same objects while nothing of them changes)
  const rows = useMemo(
    (): readonly PersonRowProps[] =>
      order.map((owner) => ({
        org,
        person: people.rows[owner]!,
        name: nameOf(owner),
        state,
        userId,
        directory,
        now,
      })),
    [order, people.rows, nameOf, org, state, userId, directory, now],
  );
  return (
    <section
      className="flex flex-col gap-2"
      aria-labelledby="agents-people"
      data-testid="agents.people"
      data-total={order.length}
    >
      <h2 id="agents-people" className="font-semibold">
        {t('mainagent.people.title')}
      </h2>
      {people.code !== null && <PeopleError org={org} code={people.code} more={order.length > 0} />}
      <PeopleWaiting status={people.status} rows={order.length} />
      <CalmOverview
        testId="agents.people.overview"
        limit={OVERVIEW_LIMIT}
        allTo={allTo}
        {...(people.nextAfter === null
          ? { total: order.length }
          : { remainder: { label: t('mainagent.people.show-all'), to: allTo } })}
      >
        {rows.length > 0 && (
          <OverviewList<PersonRowProps>
            items={rows}
            getKey={personKey}
            Row={OverviewPerson}
            label={t('mainagent.people.title')}
            limit={OVERVIEW_LIMIT}
            rowAttributes={overviewItem}
            testId="agents.people.list"
          />
        )}
      </CalmOverview>
    </section>
  );
}
