// The main chart of the page "Pull Requests" (ADR-1516 section 16): a bar per responsible person with the number of open
// pull requests of the set filter, the largest first, across the whole width of its card (ADR-3757).
//
// - The bars, their order and their numbers are the hub's (`people` of `open-counts`), and together they are its total;
//   the page leaves none out and adds none up. Those without a responsible person and those of workgroups the reader
//   does not read have bars of their own, named by the word the filter has for them (`usePersonLabel`).
// - A bar is the link to its pull requests: the list of every open pull request with this person in its filter.
// - The largest bar takes the width of the drawing, every other one its share of it, and the number stands at its end.
//   From `md` the name stands beside the bar, on a phone above it, so a long name costs the bar no width.
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import type { PersonOpen } from '../../../core/repos/openCounts';
import { useI18n } from '../../i18n';
import { usePersonLabel } from './OpenPullsScreen';

const BAR =
  'group grid min-h-11 min-w-0 content-center items-center gap-x-4 gap-y-1 rounded py-1 text-sm text-gray-900 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8 md:grid-cols-[12rem_minmax(0,1fr)]';

export function PersonBars({
  org,
  label,
  people,
  to,
}: {
  readonly org: string;
  /** What the bars show, for a screen reader. */
  readonly label: string;
  /** The hub's bars, at least one. */
  readonly people: readonly PersonOpen[];
  /** The list of the pull requests of a bar. */
  readonly to: (person: string) => string;
}) {
  const { locale } = useI18n();
  const name = usePersonLabel(org);
  const largest = people[0]!.open;
  return (
    <div role="group" aria-label={label} className="flex min-w-0 flex-col px-4 pb-4" data-testid="pulls.one.bars.chart">
      {people.map(({ person, open }) => (
        <Link
          key={person}
          to={to(person)}
          className={BAR}
          data-testid="pulls.one.bar"
          data-person={person}
          data-count={open}
        >
          {/* its text is its name (WCAG 2.5.3): "<person>: <number>" for a screen reader */}
          <span className="relative min-w-0 group-hover:underline [overflow-wrap:anywhere]">
            {name(person)}
            <span className="sr-only">: </span>
          </span>
          {/* the space at the end holds the number of the largest bar */}
          <span className="block min-w-0 pr-14">
            <span
              className="relative block h-5 min-w-0.5 rounded-sm bg-blue-700"
              style={{ width: `${(open / largest) * 100}%` }}
            >
              <span className="absolute inset-y-0 left-full flex items-center pl-2 font-semibold tabular-nums">
                {formatNumber(open, locale)}
              </span>
            </span>
          </span>
        </Link>
      ))}
    </div>
  );
}
