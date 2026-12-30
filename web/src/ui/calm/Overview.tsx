// The overview of a calm landing page (ADR-796: at most 1.5 screens on a desktop, 3 on a phone, at most 10 items per
// list): up to six summary figures (label, value, an optional hint and tone), then the first rows of a list as the
// caller renders them (`OverviewList` or a `ResponsiveTable`), then the link "Show all {n}" to the sub-page when the
// list has more ("Show all" while nobody knows how many, "Show all, more than {n}" past the bound of the hub's count),
// and an optional folded line for a remainder group ("12 unused subscriptions") that opens in place or leads to its own
// page. A list of an overview carries `data-calm-list` and its items `data-calm-item`, so a guard can count them. This
// is the one preview of a list on a page that shows anything else as well: at most ten entries, and one link with the
// hub's total to the page of the list, which takes the chosen filters along (`filters`).
import '../../core/i18n/lazy/calm';
import type { ComponentType, ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { type AddressChanges, addressWith } from '../../core/calm/query';
import { formatNumber } from '../../core/i18n';
import { COUNTED_MAX } from '../../core/org/pages';
import { useI18n } from '../i18n';
import type { RowAttributes, RowProps } from '../lists/WindowedList';
import { Metric } from '../screens/monitoring/parts';
import { Disclosure } from './Disclosure';
import { RingMark, TONE_RING } from './ring';
import { type Tone, TONE_TEXT } from './tone';

/** The most items a list of a landing page shows, and the most summary figures of an overview. */
export const OVERVIEW_LIMIT = 10;
export const OVERVIEW_FIGURES = 6;

export interface Figure {
  /** The qualifier of the figure's test id (`<testId>.figure.<id>`). */
  readonly id: string;
  readonly label: string;
  /** The value as the page shows it (numbers formatted by the caller in the UI locale). */
  readonly value: ReactNode;
  readonly hint?: string;
  readonly tone?: Tone;
  /** The design's ring tile: the ring of this tone before the label (the prototype's `tileCard` with `ring`). */
  readonly ring?: Tone;
}

/** The remainder group: a line that leads to its own page (`to`) or opens its content in place. */
export type Remainder =
  | { readonly label: string; readonly to: string }
  | { readonly label: string; readonly content: ReactNode; readonly urlKey?: string };

export interface OverviewProps {
  /** The summary figures; only the first six are shown. */
  readonly figures?: readonly Figure[];
  /** The first rows of the list, rendered by the caller. */
  readonly children?: ReactNode;
  /** The size of the whole list as the hub names it, never a number the page counted itself: the link to the sub-page
   *  (`allTo`) names it and appears when it is above `limit`, or while the hub has more than the rows shown (`more`): a
   *  page of the hub may end before the rows asked for. Null or absent: the hub's answer has no total; the link then
   *  stands without a number (C3). */
  readonly total?: number | null;
  /** The most entries the hub counts exactly (default `COUNTED_MAX`, 10,000; `Infinity` for a list it counts to its
   *  end). A total above it is no number of the list: the link says "more than" this bound (C3). */
  readonly bound?: number;
  readonly more?: boolean;
  /** The entries the list shows here, at most `OVERVIEW_LIMIT`. */
  readonly limit?: number;
  readonly allTo?: string;
  /** The filters chosen on this page, taken along to the sub-page (by the keys of its address; null or '': none). */
  readonly filters?: AddressChanges;
  /** What the link to the sub-page carries in the history entry (`location.state`), for example where it was shown. */
  readonly allState?: unknown;
  readonly remainder?: Remainder;
  /** The figures side by side in one wrapping row, each as wide as it is, instead of the grid of the summary: for a
   *  figure that stands beside the controls of its chart (the start page of net free, ADR-1189). */
  readonly inline?: boolean;
  /** Prefix of the test ids: `<testId>.figures`, `.figure.<id>`, `.show-all`, `.remainder`. */
  readonly testId?: string;
  /** The element around it carries the test id `testId` itself: only the parts have one here, so no id stands twice. */
  readonly inner?: boolean;
}

const LINK = 'inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline';

export function Overview(props: OverviewProps) {
  const { figures = [], total = null, limit = OVERVIEW_LIMIT, allTo, remainder, testId = 'calm.overview' } = props;
  const { t, locale } = useI18n();
  const { bound = COUNTED_MAX } = props;
  const over = total !== null && total > bound;
  const whole = allTo !== undefined && (props.more === true || (total !== null && total > limit));
  return (
    <section className="flex min-w-0 flex-col gap-4" data-testid={props.inner === true ? undefined : testId}>
      {/* the summary as the design's tiles: as many as fit in a row (at least 180 px each, 140 px below `md`), equal
          heights, the label above and the number at the foot; on a phone the label and the number share one line. An
          inline summary keeps its figures side by side, each as wide as it is. */}
      {figures.length > 0 && (
        <dl
          className={
            props.inline === true
              ? 'flex min-w-0 flex-wrap gap-x-6 gap-y-4'
              : 'grid min-w-0 auto-rows-fr grid-cols-[repeat(auto-fit,minmax(140px,1fr))] gap-2 md:grid-cols-[repeat(auto-fit,minmax(180px,1fr))] md:gap-4'
          }
          data-testid={`${testId}.figures`}
        >
          {figures.slice(0, OVERVIEW_FIGURES).map((figure) =>
            props.inline === true ? (
              <Metric key={figure.id} label={figure.label} testId={`${testId}.figure.${figure.id}`}>
                <span
                  className={`block break-words text-xl font-semibold ${TONE_TEXT[figure.tone ?? 'neutral']}`}
                  data-tone={figure.tone ?? 'neutral'}
                >
                  {figure.value}
                </span>
                {figure.hint !== undefined && <span className="block text-xs text-gray-600">{figure.hint}</span>}
              </Metric>
            ) : (
              <div
                key={figure.id}
                className="relative grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 rounded-lg border border-gray-200 bg-white px-4 py-2 has-[[aria-current=true]]:border-blue-700 has-[[aria-pressed=true]]:border-blue-700 has-[[aria-current=true]]:bg-blue-50 has-[[aria-pressed=true]]:bg-blue-50 has-[button:hover]:border-gray-400 md:min-h-24 md:grid-cols-1 md:grid-rows-[auto_1fr] md:items-stretch md:p-4"
                data-testid={`${testId}.figure.${figure.id}`}
              >
                <dt className="flex min-w-0 items-start gap-2 text-xs leading-4 text-gray-600 md:min-h-8">
                  {figure.ring !== undefined && <RingMark kind={TONE_RING[figure.ring]} />}
                  <span className="min-w-0">{figure.label}</span>
                </dt>
                <dd className="min-w-0 tabular-nums md:self-end">
                  <span
                    className={`block break-words text-xl font-bold tracking-tight md:text-[32px] md:leading-none ${TONE_TEXT[figure.tone ?? 'neutral']}`}
                    data-tone={figure.tone ?? 'neutral'}
                  >
                    {figure.value}
                  </span>
                  {figure.hint !== undefined && <span className="block text-xs text-gray-600">{figure.hint}</span>}
                </dd>
              </div>
            ),
          )}
        </dl>
      )}
      {props.children}
      {/* the ways on to the whole list and to a remainder group stand side by side where there is room: two lines of
          links below a list of ten are longer than what they say */}
      {(whole || (remainder !== undefined && 'to' in remainder)) && (
        <div className="flex min-w-0 flex-wrap gap-x-6" data-testid={`${testId}.more`}>
          {whole && (
            <Link
              className={LINK}
              to={addressWith(allTo, props.filters ?? {})}
              state={props.allState}
              data-testid={`${testId}.show-all`}
              {...(over ? { 'data-over': bound } : total !== null && { 'data-total': total })}
            >
              {total === null
                ? t('calm.overview.show-all.more')
                : over
                  ? t('calm.overview.show-all.over', { count: formatNumber(bound, locale) })
                  : t('calm.overview.show-all', { count: formatNumber(total, locale) })}
            </Link>
          )}
          {remainder !== undefined && 'to' in remainder && (
            <Link className={LINK} to={remainder.to} data-testid={`${testId}.remainder`}>
              {remainder.label}
            </Link>
          )}
        </div>
      )}
      {remainder !== undefined && !('to' in remainder) && (
        <Disclosure
          summary={remainder.label}
          testId={`${testId}.remainder`}
          {...(remainder.urlKey !== undefined && { urlKey: remainder.urlKey })}
        >
          {remainder.content}
        </Disclosure>
      )}
    </section>
  );
}

export interface OverviewListProps<T> {
  /** The items in their order; only the first `limit` are shown. */
  readonly items: readonly T[];
  readonly getKey: (item: T) => string;
  /** One row (a component defined at module level). */
  readonly Row: ComponentType<RowProps<T>>;
  /** The accessible name of the list. */
  readonly label: string;
  /** Default and at most `OVERVIEW_LIMIT`, which `tests/scripts/ten-entries.test.ts` holds; the list never leaves an
   *  entry out that its caller asked for. */
  readonly limit?: number;
  readonly rowAttributes?: (item: T) => RowAttributes;
  /** False: no frame of its own, for rows inside a card (the design's card table with a head of columns). */
  readonly framed?: boolean;
  /** The test id of the list; its items are `<testId>.item`. */
  readonly testId?: string;
}

/** The first rows of a list on a landing page: at most `limit` (10), never a window – the rest is the sub-page's. */
export function OverviewList<T>(props: OverviewListProps<T>) {
  const { items, getKey, Row, label, limit = OVERVIEW_LIMIT, rowAttributes, testId = 'calm.overview.list' } = props;
  return (
    <ul
      aria-label={label}
      className={
        props.framed === false
          ? 'flex min-w-0 flex-col divide-y divide-gray-200'
          : 'flex min-w-0 flex-col divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white'
      }
      data-calm-list=""
      data-testid={testId}
    >
      {items.slice(0, limit).map((item) => {
        const { className = '', ...data } = rowAttributes?.(item) ?? {};
        return (
          <li
            key={getKey(item)}
            className={`min-h-11 min-w-0 px-4 py-2 ${className}`}
            data-calm-item=""
            data-testid={`${testId}.item`}
            {...data}
          >
            <Row item={item} />
          </li>
        );
      })}
    </ul>
  );
}
