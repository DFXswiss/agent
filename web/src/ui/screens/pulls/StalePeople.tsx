// The open pull requests older than 24 hours per responsible person (contracts/changes/PR-STALE-BY-PERSON.md; only
// while the hub sends `stale_people`, the feature `pulls_stale_by_person`), at the figure "Older than 24 h" of the page
// "Pull requests": closed until asked for (C6), behind "By responsible person" (`?people=1` opens it, so a link leads to
// it), the calm overview block (`Overview`): a compact table "responsible person - number" of the first ten persons in
// the hub's order (the most first) and, when there are more, "Show all {n}" to the sub-page of every person
// (`PullsPeopleScreen`, C3/C4). The numbers are the
// hub's and add up to the figure - the client counts and sorts nothing (CONTRIBUTING "The frontend shows what the
// database holds"). Every person is named as the rows name them (`personName`: the decrypted name of the member
// directory, never an ID) and leads to the full list filtered to their pull requests older than 24 hours
// (`?age=stale&person=<id>`), whose rows carry the same person by the hub's rule (`personId`, `core/pulls/person.ts`):
// exactly the counted ones.
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import type { StalePerson } from '../../../core/pulls/state';
import { Disclosure } from '../../calm/Disclosure';
import { Overview } from '../../calm/Overview';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { useDirectory, useOrgView } from '../tasks/hooks';

export const PERSON_LINK =
  'inline-flex min-h-11 items-center text-blue-800 underline underline-offset-4 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

/** The key of the address that opens the table (`?people=1`). */
export const PEOPLE_KEY = 'people';

/** The address of the full list filtered to the pull requests of `person` older than 24 hours. */
export const staleOf = (all: string, person: string): string => `${all}?age=stale&person=${encodeURIComponent(person)}`;

export interface StalePeopleProps {
  readonly org: string;
  /** The hub's `stale_people`, in its order. */
  readonly people: readonly StalePerson[];
  /** The address of the full list. */
  readonly all: string;
  /** The address of the sub-page of every person. */
  readonly every: string;
}

export function StalePeople(props: StalePeopleProps) {
  const { t } = useI18n();
  return (
    <Disclosure summary={t('pulls.stale.people.open')} urlKey={PEOPLE_KEY} testId="pulls.stale.people">
      <PeopleTable {...props} />
    </Disclosure>
  );
}

/** The two columns: each person named as the rows name them, a link to `to(person)`, and the hub's number. */
function usePeopleColumns(org: string, to: (person: string) => string): readonly Column<StalePerson>[] {
  const { t, locale } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  return [
    {
      id: 'person',
      header: t('pulls.stale.people.person'),
      cell: (row) => (
        <Link
          className={PERSON_LINK}
          to={to(row.person)}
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
}

/** The first ten persons and the way to all of them (module comment); built only while the disclosure is open. */
function PeopleTable({ org, people, all, every }: StalePeopleProps) {
  const { t } = useI18n();
  const columns = usePeopleColumns(org, (person) => staleOf(all, person));
  // the calm overview block: the first ten rows and, beyond them, "Show all {n}" to the sub-page (`Overview`)
  return (
    <Overview total={people.length} allTo={every} testId="pulls.stale.people.overview">
      <ResponsiveTable
        label={t('pulls.stale.people.title')}
        columns={columns}
        rows={people}
        getKey={(row) => row.person}
        testId="pulls.stale.people.table"
      />
    </Overview>
  );
}

export interface StalePeopleSectionProps {
  readonly org: string;
  /** The hub's `stale_people`, in its order. */
  readonly people: readonly StalePerson[];
  /** The address that chooses a person as the one page's responsible person. */
  readonly choose: (person: string) => string;
}

/** Every person of the hub's `stale_people` on the one page "Pull Requests" (ADR-1516 section 9): open, every person
 *  in the hub's order in the table of `usePeopleColumns`, whose rows stay in a frame of their own from `md` (`capped`);
 *  each name chooses that person as the page's responsible person (`choose`). */
export function StalePeopleSection({ org, people, choose }: StalePeopleSectionProps) {
  const { t } = useI18n();
  const columns = usePeopleColumns(org, choose);
  return (
    <ResponsiveTable
      label={t('pulls.stale.people.title')}
      columns={columns}
      rows={people}
      getKey={(row) => row.person}
      limit={people.length}
      capped
      listId="pulls.people"
      testId="pulls.stale.people.table"
    />
  );
}
