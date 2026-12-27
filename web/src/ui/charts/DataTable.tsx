// The accessible data table of a chart (06-web.md section 9.1): one row per bucket, newest first (repository rule),
// times as `HH:MM:SS.mmm` (section 12.4), values with units, "–" for a bucket without data. The scrolling box is a
// named region that keyboard users reach. With a preview (`ChartPreview`) the time of a foreseen point carries the
// preview's mark and the time of now its label (`pointTime`), so the table says which values are foreseen.
//
// Bounded (ADR-086 section 1): the table renders at most `TABLE_ROWS` buckets, which is every bucket of a range of the
// line charts (its length divided by its step: the hub's ranges of the monitoring, `agent_hub.monitoring.read.RANGES`,
// and `HISTORY_RANGES` of "My subscriptions"), so the table stays a real table; points beyond that (a hub answering
// with more, up to its 20 000, or the hourly bars of 30 and 90 days on "My subscriptions": 721 and 2161 hours,
// SUB-HOURS) are not rendered and the table says how many it shows – the newest first, the older hours' values under
// the mouse and the keyboard of the chart. The points of a preview come on top of that bound (ADR-091 section 3d: now
// and at most one per reset or release within the preview's length, the chart's range), and on a centred axis
// (`ChartPreview.span`) the one step before it that holds its left end.
import '../../core/i18n/lazy/monitoring';
import { useMemo } from 'react';
import { formatNumber } from '../../core/i18n';
import { useI18n } from '../i18n';
import { pointKind, pointTime } from './preview';
import type { ChartProps } from './types';

/** A total of the hub (`ChartProps.totals`) as the chart writes its values; "–" where the hub sent none. */
const totalOf = (value: number | null | undefined, format: (value: number) => string): string =>
  typeof value === 'number' ? format(value) : '–';

/** The most buckets of a chart range (30 and 90 days: 360). */
export const TABLE_ROWS = 360;

export function DataTable(props: ChartProps & { readonly timeLabel: string }) {
  const { t, locale } = useI18n();
  const { x } = props.data;
  const { preview } = props;
  const rows = useMemo(() => {
    // the bound counts the measured buckets: the points of a preview come on top of them, and on a centred axis the
    // step that holds its left end
    const edge = preview?.span === undefined ? 0 : 1;
    const most = TABLE_ROWS + edge + x.filter((seconds) => pointKind(seconds, preview) !== 'measured').length;
    const newest: { seconds: number; index: number }[] = [];
    for (let index = x.length - 1; index >= 0 && newest.length < most; index -= 1) {
      newest.push({ seconds: x[index]!, index });
    }
    return newest;
  }, [x, preview]);
  return (
    <div
      className="max-h-64 overflow-auto"
      // the table scrolls: keyboard users reach it, and it is named (axe scrollable-region-focusable)
      tabIndex={0}
      role="region"
      aria-label={props.title}
      data-testid="monitoring.chart.table"
    >
      {x.length > rows.length && (
        <p className="px-2 py-1 text-sm text-gray-600" data-testid="monitoring.chart.table.cut">
          {t('monitoring.chart.table.cut', {
            shown: formatNumber(rows.length, locale),
            total: formatNumber(x.length, locale),
          })}
        </p>
      )}
      <table className="w-full text-left text-sm">
        <caption className="sr-only">{props.title}</caption>
        <thead>
          <tr>
            <th scope="col" className="px-2 py-1">
              {props.timeLabel}
            </th>
            {props.labels.map((label) => (
              <th key={label} scope="col" className="px-2 py-1">
                {label}
              </th>
            ))}
            {props.totals !== undefined && (
              <th scope="col" className="px-2 py-1" data-testid="monitoring.chart.table.total">
                {props.totals.label}
              </th>
            )}
            {props.columns?.map((column) => (
              <th key={column.label} scope="col" className="px-2 py-1">
                {column.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(({ seconds, index }) => (
            <tr
              key={seconds}
              className="border-t border-gray-100"
              data-testid="monitoring.chart.table.row"
              data-kind={pointKind(seconds, props.preview)}
            >
              <th scope="row" className="px-2 py-1 font-normal tabular-nums">
                {pointTime(seconds, props.preview, props.formatTime(seconds))}
              </th>
              {props.data.series.map((series) => {
                const value = series.values[index]!;
                return (
                  <td key={series.metric} className="px-2 py-1 tabular-nums">
                    {value === null ? '–' : props.format(value)}
                  </td>
                );
              })}
              {props.totals !== undefined && (
                <td className="px-2 py-1 tabular-nums" data-testid="monitoring.chart.table.total.value">
                  {totalOf(props.totals.values[index], props.format)}
                </td>
              )}
              {props.columns?.map((column) => (
                <td key={column.label} className="px-2 py-1 tabular-nums" data-testid="monitoring.chart.table.column">
                  {totalOf(column.values[index], column.format)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
