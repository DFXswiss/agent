// The open pull requests older than 24 hours per responsible person, at the figure "Older than 24 h" of the page "Pull
// requests" (contracts/changes/PR-STALE-BY-PERSON.md; only while the hub sends `stale_people`, the feature
// `pulls_stale_by_person`): a compact table "responsible person - number" in the hub's order (the most first), the
// numbers the hub's, which add up to the figure - the client counts and sorts nothing (CONTRIBUTING "The frontend shows
// what the database holds"). A calm block (ADR-796): the first ten persons (`OVERVIEW_LIMIT`), the others closed until
// asked for (C6). Every person is named as the rows name them (`personName`: the decrypted name of the member
// directory, never an ID) and leads to the full list filtered to their pull requests older than 24 hours
// (`?age=stale&person=<id>`), whose rows carry the same person by the hub's rule (`personId`, `core/pulls/person.ts`):
// exactly the counted ones.
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import type { StalePerson } from '../../../core/pulls/state';
import { Disclosure } from '../../calm/Disclosure';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { useDirectory, useOrgView } from '../tasks/hooks';

const PERSON_LINK =
  'inline-flex min-h-11 items-center text-blue-800 underline underline-offset-4 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

/** The address of the full list filtered to the pull requests of `person` older than 24 hours. */
export const staleOf = (all: string, person: string): string =>
  `${all}?age=stale&person=${encodeURIComponent(person)}`;

export interface StalePeopleProps {
  readonly org: string;
  /** The hub's `stale_people`, in its order. */
  readonly people: readonly StalePerson[];
  /** The address of the full list. */
  readonly all: string;
}

export function StalePeople({ org, people, all }: StalePeopleProps) {
  const { t, locale } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const columns: readonly Column<StalePerson>[] = [
    {
      id: 'person',
      header: t('pulls.stale.people.person'),
      cell: (row) => (
        <Link
          className={PERSON_LINK}
          to={staleOf(all, row.person)}
          data-testid="pulls.stale.people.link"
          data-person={row.person}
        >
          {personName(t, directory, row.person)}
        </Link>
      ),
    },
    {
      id: 'count',
      header: t('pulls.stale.people.count'),
      align: 'end',
      cell: (row) => formatNumber(row.count, locale),
    },
  ];
  const table = (rows: readonly StalePerson[], testId: string) => (
    <ResponsiveTable
      label={t('pulls.stale.people.title')}
      columns={columns}
      rows={rows}
      getKey={(row) => row.person}
      limit={OVERVIEW_LIMIT}
      testId={testId}
    />
  );
  const rest = people.slice(OVERVIEW_LIMIT);
  return (
    <section className="flex min-w-0 flex-col gap-1" data-testid="pulls.stale.people">
      <h2 className="text-sm font-medium text-gray-700">{t('pulls.stale.people.title')}</h2>
      {table(people.slice(0, OVERVIEW_LIMIT), 'pulls.stale.people.table')}
      {rest.length > 0 && (
        <Disclosure
          summary={t('pulls.stale.people.more', { count: formatNumber(rest.length, locale) })}
          testId="pulls.stale.people.more"
        >
          <StaleRest rest={rest} table={table} />
        </Disclosure>
      )}
    </section>
  );
}

type Table = (rows: readonly StalePerson[], testId: string) => ReactNode;

/** The persons beyond the first ten (C6): the next ten, and the others again closed until asked for, ten at a time. */
function StaleRest({ rest, table }: { readonly rest: readonly StalePerson[]; readonly table: Table }) {
  const { t, locale } = useI18n();
  const further = rest.slice(OVERVIEW_LIMIT);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      {table(rest.slice(0, OVERVIEW_LIMIT), 'pulls.stale.people.rest')}
      {further.length > 0 && (
        <Disclosure
          summary={t('pulls.stale.people.more', { count: formatNumber(further.length, locale) })}
          testId="pulls.stale.people.further"
        >
          <StaleRest rest={further} table={table} />
        </Disclosure>
      )}
    </div>
  );
}
