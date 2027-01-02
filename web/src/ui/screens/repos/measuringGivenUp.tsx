// The rows of develop that need a person (ADR-2852, "The renewal between the nights"), as both of their places show
// them: the card of `MeasuringScreen.tsx` the first ones, `AllGivenUpScreen.tsx` every one. They are about to be too old
// or are already, and either their new result waits in a pull request for its merge, or every try to renew them failed,
// or the hub does not hold the lists a run begins with, or no device takes the test VM of their run.
// The hub counts the rows and the tries and names the pull request and the reason; the page only says it in a sentence.
import '../../../core/i18n/lazy/measuring';
import { formatNumber } from '../../../core/i18n';
import { type GivenUp, type GivenUpRow, nameOf, TO_MERGE } from '../../../core/measuring/runs';
import { Card } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { Overview, OverviewList } from '../../calm/Overview';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { Code, PullLink } from './measuringRuns';

/** The rows the page shows, the first that is too old first, as many as of the nights: they stand on it beside the runs
 *  and the nights, and a landing page may be 1.5 screens high (06-web.md, C2). */
const ROWS_SHOWN = 3;
/** The reasons with a sentence of their own, as `agent_hub.measuring.renewal` names them. */
const KNOWN: ReadonlySet<string> = new Set([
  TO_MERGE,
  'no_room',
  'too_late',
  'not_finished',
  'not_entered',
  'not_merged',
  'pull_closed',
  'not_taken',
  'stopped',
  'lists_not_read',
  'lists_refused',
  'not_placed',
  'source_missing',
]);

/** The key of the sentence of a reason. */
export const givenUpReason = (reason: string): string =>
  `measuring.given.reason.${KNOWN.has(reason) ? reason : 'other'}`;

/** What tells one row from every other one. */
export const givenUpKey = (item: GivenUpRow): string => `${nameOf(item)} ${item.list} ${item.entry}`;

/** One row, as both places show it. */
export function GivenUpLine({ item }: RowProps<GivenUpRow>) {
  const { t, locale } = useI18n();
  // the new result is there: the time is the one to merge it by, and how many runs it took says nothing any more
  const toMerge = item.reason === TO_MERGE;
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm" data-testid="measuring.given" data-reason={item.reason}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{item.entry}</span>
        <span className="text-gray-700">{t(`measuring.given.list.${item.list}`)}</span>
        <span className="min-w-0 text-gray-700 [overflow-wrap:anywhere]">{nameOf(item)}</span>
        <span className="inline-flex items-center gap-x-1 text-gray-700">
          {t(toMerge ? 'measuring.given.merge' : 'measuring.given.due')} <TimeLabel at={Date.parse(item.dueAt)} />
        </span>
        {!toMerge && (
          <span className="text-gray-700">
            {t('measuring.given.tries', { tries: formatNumber(item.tries, locale) })}
          </span>
        )}
        <PullLink repo={item.repo} number={item.number} testId="measuring.given.pull" />
      </div>
      <p className="text-gray-900">{t(givenUpReason(item.reason))}</p>
      {!KNOWN.has(item.reason) && <Code code={item.reason} />}
    </div>
  );
}

/** The first of these rows and the way to every one (`allTo`), with the hub's number of them. */
export function GivenUpRows({ given, allTo }: { readonly given: GivenUp; readonly allTo: string }) {
  const { t } = useI18n();
  return (
    <Card
      title={t('measuring.given')}
      info={
        <Info topic={t('measuring.given')} testId="measuring.given.info">
          {t('measuring.given.intro')}
        </Info>
      }
      testId="measuring.given.card"
    >
      <div className="border-t border-gray-200 pb-2 [&_[data-testid='measuring.given.first.more']]:px-4">
        <Overview total={given.total} bound={Infinity} limit={ROWS_SHOWN} allTo={allTo} testId="measuring.given.first">
          <OverviewList<GivenUpRow>
            items={given.rows}
            getKey={givenUpKey}
            Row={GivenUpLine}
            label={t('measuring.given')}
            limit={ROWS_SHOWN}
            framed={false}
            testId="measuring.given.list"
          />
        </Overview>
      </div>
    </Card>
  );
}
