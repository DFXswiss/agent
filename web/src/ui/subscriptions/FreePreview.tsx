// The chart "net free over time" with its preview (ADR-091 section 3d, `FreeChart`): the course and, while the switch
// "Preview" is on, its continuation on the same time axis (`ChartPreview`: dashed steps on a light background with
// the caption "Preview · without further use", the line "now" in the middle of the axis – as much of the range before
// it as of the preview after it, `centred` –, a dot where a line reaches 100 %; tooltip and data table mark the
// foreseen values) and below the chart the milestones of every line over the next 7 days.
//
// The milestones (`PreviewMilestones`): per line of the chart (category and provider) when it reaches 50 %, 75 % and
// 100 % free if nothing more is used from now on – the time as the page writes a release (the time of day, with the date
// when it is not today, and the time to it from the page's clock: `release` of `texts.ts`), "already now" for a mark it
// holds at the start of the preview, "not within 7 days" for one it does not reach in the preview (the hub's
// `milestones` of each line, `core/subscriptions/summary.ts`). A line without a figure has none. Each line is a small
// table named by the line, with the colour and the dashes of its line in the chart. The tables are closed behind the
// line "When free again – without further use" (a `Disclosure`, owner 2026-12-11, ADR-796 section 8).
import type { ReactNode } from 'react';
import { logTime } from '../../core/calm/time';
import { localTimeZone } from '../../core/i18n';
import type { ChartData } from '../../core/monitoring/series';
import { centred, type Preview } from '../../core/subscriptions/summary';
import { Disclosure } from '../calm/Disclosure';
import { Chart } from '../charts/Chart';
import { seriesColor, useChartColors } from '../charts/colors';
import type { ChartAxis } from '../charts/types';
import { useUnits } from '../screens/monitoring/units';
import { useTexts } from './texts';

/** The top of the axis: a share in percent. */
const TOP = 100;

export function ChartWithPreview({
  title,
  data,
  labels,
  ahead,
  marks,
  now,
  info,
  axis,
}: {
  readonly title: string;
  readonly data: ChartData;
  /** The label of every line of the chart, in its order. */
  readonly labels: readonly string[];
  /** The preview `data` is continued by, as long as the range; null while the switch is off. */
  readonly ahead: Preview | null;
  /** The preview of the next 7 days the milestones are read from; null while the switch is off. */
  readonly marks: Preview | null;
  /** The page's clock (`PreviewMilestones`). */
  readonly now: number;
  /** The (i) of the chart beside its title. */
  readonly info: ReactNode;
  /** The time axis the chart below shares while the switch is off (`useCourse`); with the preview, its `span`. */
  readonly axis?: ChartAxis | undefined;
}) {
  const { t, locale, percent } = useTexts();
  const units = useUnits();
  return (
    <>
      <Chart
        id="subscriptions-free"
        title={title}
        info={info}
        data={data}
        labels={labels}
        format={percent}
        // the time of a point without milliseconds, the date in front when it is not today (ADR-796)
        formatTime={(seconds) => logTime(seconds * 1000, { locale, timeZone: localTimeZone(), now: Date.now() })}
        formatTick={units.tick}
        yMax={TOP}
        axis={ahead === null ? axis : undefined}
        preview={
          ahead === null
            ? undefined
            : {
                from: ahead.from / 1000,
                caption: t('subscriptions.preview.caption'),
                short: t('subscriptions.preview.short'),
                now: t('subscriptions.preview.now'),
                mark: t('subscriptions.preview.mark'),
                top: TOP,
                span: centred(ahead),
              }
        }
      />
      {marks !== null && <PreviewMilestones preview={marks} labels={labels} now={now} />}
    </>
  );
}

export function PreviewMilestones({
  preview,
  labels,
  now,
}: {
  readonly preview: Preview;
  /** The label of every line of the chart, in its order. */
  readonly labels: readonly string[];
  /** The page's clock (`SubscriptionsScreen`): the time to a mark is counted from it, as the page writes a release;
   *  it moves on between two reads. */
  readonly now: number;
}) {
  const { t, release, freeText } = useTexts();
  // the colour of each line as the chart draws it in the page's theme
  const colors = useChartColors();
  const shown = [...preview.lines.keys()].flatMap((line, index) => {
    // every line of the preview has its milestones (`parseSummary` keeps both together)
    const found = preview.milestones.get(line)!;
    return found === null ? [] : [{ line, index, found }];
  });
  if (shown.length === 0) return null;
  // folded behind its line (owner, 2026-12-11, ADR-796 section 8): the charts and the subscriptions that need an action
  // fit the first screen and a half; the tables open in place
  return (
    <Disclosure summary={t('subscriptions.preview.title')} testId="subscriptions.preview.milestones">
      <div className="flex flex-wrap gap-x-8 gap-y-2" data-testid="subscriptions.preview.milestones.tables">
        {shown.map(({ line, index, found }) => (
          <table key={line} className="text-sm" data-testid="subscriptions.preview.line" data-line={line}>
            <caption className="text-left font-medium">
              <span
                aria-hidden="true"
                className="mr-2 inline-block w-5 border-t-2 border-dashed align-middle"
                style={{ borderColor: seriesColor(colors, index) }}
              />
              {labels[index]}
            </caption>
            <tbody>
              {found.map(({ mark, at }) => (
                <tr key={mark} data-testid="subscriptions.preview.mark" data-mark={mark}>
                  <th scope="row" className="pr-4 text-left font-normal tabular-nums">
                    {freeText(mark)}
                  </th>
                  <td className="tabular-nums">
                    {at === null
                      ? t('subscriptions.preview.never')
                      : at === preview.from
                        ? t('subscriptions.preview.already')
                        : release('subscriptions.preview.at', at, now)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}
      </div>
    </Disclosure>
  );
}
