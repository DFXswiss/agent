// The nights in which a measured repository got no measuring run (ADR-2852), as both of their places show them: the card
// of `MeasuringScreen.tsx` the newest ones, `AllNightsScreen.tsx` every one. The hub keeps each night with its reason;
// the page only says it in a sentence.
import '../../../core/i18n/lazy/measuring';
import { type Night, nameOf } from '../../../core/measuring/runs';
import { formatDay } from '../../../core/work/days';
import { Card } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { Overview, OverviewList } from '../../calm/Overview';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { Code } from './measuringRuns';

/** The newest nights the page shows; more would make it higher than a landing page may be (06-web.md, C2). */
const NIGHTS_SHOWN = 3;
/** The reasons with a sentence of their own, as `agent_hub.measuring.nights` names them. */
export const NIGHT_REASONS = [
  'no_task',
  'run_under_way',
  'not_read',
  'lists_not_read',
  'lists_moved',
  'start_failed',
  'no_pass',
] as const;
const KNOWN: ReadonlySet<string> = new Set(NIGHT_REASONS);

/** The key of the sentence of a reason. */
export const nightReason = (reason: string): string => `measuring.night.reason.${KNOWN.has(reason) ? reason : 'other'}`;

/** One night, as both places show it. */
export function NightLine({ item }: RowProps<Night>) {
  const { t, locale } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm" data-testid="measuring.night" data-reason={item.reason}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{nameOf(item)}</span>
        <time dateTime={item.night} className="text-gray-700">
          {formatDay(item.night, locale)}
        </time>
      </div>
      <p className="text-gray-900">{t(nightReason(item.reason))}</p>
      {!KNOWN.has(item.reason) && <Code code={item.reason} />}
    </div>
  );
}

interface NightsProps {
  readonly nights: readonly Night[];
  /** Whether the hub has more than `nights`. */
  readonly more: boolean;
  /** The list page of every night. */
  readonly allTo: string;
}

/** The newest nights and the way to every one. The hub names no total of them, so the link names none. */
export function Nights({ nights, more, allTo }: NightsProps) {
  const { t } = useI18n();
  const wayOn =
    more || nights.length > NIGHTS_SHOWN ? { remainder: { label: t('measuring.nights.all.open'), to: allTo } } : {};
  return (
    <Card
      title={t('measuring.nights')}
      info={
        <Info topic={t('measuring.nights')} testId="measuring.nights.info">
          {t('measuring.nights.intro')}
        </Info>
      }
      testId="measuring.nights"
    >
      <div className="border-t border-gray-200 pb-2 [&_[data-testid='measuring.nights.newest.more']]:px-4">
        <Overview {...wayOn} testId="measuring.nights.newest">
          <OverviewList<Night>
            items={nights}
            getKey={(item) => item.id}
            Row={NightLine}
            label={t('measuring.nights')}
            limit={NIGHTS_SHOWN}
            framed={false}
            testId="measuring.nights.list"
          />
        </Overview>
      </div>
    </Card>
  );
}
