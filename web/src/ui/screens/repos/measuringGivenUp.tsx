// The rows of develop the hub starts no further measuring run for (ADR-2852, "The renewal between the nights"), as the
// card of `MeasuringScreen.tsx` shows them: they are about to be too old or are already, and every try to renew them failed. The
// hub counts the tries and names the reason of the last one; the page only says it in a sentence.
import '../../../core/i18n/lazy/measuring';
import { formatNumber } from '../../../core/i18n';
import { type GivenUp, type GivenUpRow, nameOf } from '../../../core/measuring/runs';
import { Card } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { OverviewList } from '../../calm/Overview';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { Code } from './measuringRuns';

/** The rows the page shows, the first that is too old first; more would make it higher than a landing page may be. */
const ROWS_SHOWN = 5;
/** The reasons with a sentence of their own, as `agent_hub.measuring.renewal` names them. */
const KNOWN: ReadonlySet<string> = new Set([
  'no_room',
  'too_late',
  'not_finished',
  'not_entered',
  'not_merged',
  'pull_closed',
  'not_taken',
  'stopped',
]);

function GivenUpLine({ item }: RowProps<GivenUpRow>) {
  const { t, locale } = useI18n();
  const known = KNOWN.has(item.reason);
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm" data-testid="measuring.given" data-reason={item.reason}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{item.entry}</span>
        <span className="text-gray-700">{t(`measuring.given.list.${item.list}`)}</span>
        <span className="min-w-0 text-gray-700 [overflow-wrap:anywhere]">{nameOf(item)}</span>
        <span className="inline-flex items-center gap-x-1 text-gray-700">
          {t('measuring.given.due')} <TimeLabel at={Date.parse(item.dueAt)} variant="exact" />
        </span>
        <span className="text-gray-700">{t('measuring.given.tries', { tries: formatNumber(item.tries, locale) })}</span>
      </div>
      <p className="text-gray-900">{t(`measuring.given.reason.${known ? item.reason : 'other'}`)}</p>
      {!known && <Code code={item.reason} />}
    </div>
  );
}

/** The rows given up, with the number of those the card does not show. */
export function GivenUpRows({ given }: { readonly given: GivenUp }) {
  const { t, locale } = useI18n();
  const more = given.total - Math.min(given.rows.length, ROWS_SHOWN);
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
      <div className="border-t border-gray-200 pb-2">
        <OverviewList<GivenUpRow>
          items={given.rows}
          getKey={(item) => `${nameOf(item)} ${item.list} ${item.entry}`}
          Row={GivenUpLine}
          label={t('measuring.given')}
          limit={ROWS_SHOWN}
          framed={false}
          testId="measuring.given.list"
        />
        {more > 0 && (
          <p className="px-4 py-2 text-sm text-gray-700" data-testid="measuring.given.more">
            {t('measuring.given.more', { count: formatNumber(more, locale) })}
          </p>
        )}
      </div>
    </Card>
  );
}
