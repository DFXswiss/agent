// The items of the operations page (06-web.md section 7.8) as the page (the ten worst) and its list page show them: what
// an item is called, its colour as the ring with its word, its state in words with the few figures the hub stores beside
// it, and the age of the measurement. A device is named here and led to its own page, and an operations source to the
// page of the sources, a firing alert to the page of the alert rules; those hold everything else of them (REVIEW.md
// "Every view in one place"). An item whose time has ended is grey, and its state reads as the last known one.
import '../../../core/i18n/lazy/platform-alerts';
import '../../../core/i18n/lazy/platform-operations';
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { formatPercent } from '../../../core/monitoring/units';
import {
  type Colour,
  colourAt,
  decidingResult,
  type FiringAlert,
  firingAlert,
  type HubClock,
  hubTime,
  isAhead,
  isAlerting,
  isLastKnown,
  isSource,
  kindWord,
  type Operations,
  type OperationsItem,
  stateWord,
  steadyNow,
} from '../../../core/platform/operations';
import { Info } from '../../calm/Info';
import { type Column, ROW_HIT } from '../../calm/ResponsiveTable';
import { StateLabel } from '../../calm/StateLabel';
import { CLOCK_MS, TimeLabel, type TimeLabelProps } from '../../calm/TimeLabel';
import { TimeSentence } from '../../calm/TimeSentence';
import type { Tone } from '../../calm/tone';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { ruleName, subject } from '../platform-alerts/words';

export const COLOUR_TONE: Readonly<Record<Colour, Tone>> = {
  green: 'good',
  yellow: 'warn',
  red: 'bad',
  grey: 'neutral',
};

/** An item as it stands at the moment of the page's clock. */
export interface OperationsRow {
  readonly item: OperationsItem;
  /** The hub's clock, which its ages count to. */
  readonly clock: HubClock;
  readonly colour: Colour;
  /** Its time has ended: what it says is the last known. */
  readonly old: boolean;
}

export const operationsRows = ({ items, clock }: Operations, now: number): readonly OperationsRow[] =>
  items.map((item) => ({ item, clock, colour: colourAt(item, now), old: isLastKnown(item, now) }));

export const rowKey = (row: OperationsRow): string => row.item.key;
export const rowAttributes = (row: OperationsRow) => ({
  'data-testid': 'platform-operations.item',
  'data-kind': row.item.kind,
  'data-colour': row.colour,
});

/** How a time of the hub is shown: how long ago it was on the hub's clock, for this browser's may be wrong and may be set
 *  while the page stands open. One the hub dated in its future has no age, so it stands as the exact time it names. */
function useAge(at: number, clock: HubClock): Pick<TimeLabelProps, 'at' | 'now' | 'variant'> {
  const now = hubTime(clock, useNow(true, CLOCK_MS, steadyNow));
  return { at, now, variant: isAhead(at, now) ? 'exact' : 'relative' };
}

/** A sentence about a time of the hub, above the row's link, which covers the row (`ROW_HIT`). */
function Since({ at, clock, ...sentence }: SinceProps) {
  return (
    <span className="relative z-[1]">
      <TimeSentence {...sentence} {...useAge(at, clock)} />
    </span>
  );
}

interface SinceProps {
  readonly at: number;
  readonly clock: HubClock;
  readonly text: (time: string) => string;
  readonly testId: string;
}

/** The page that holds everything else of an item: a device has its own, the operations sources share theirs, and so do
 *  the alert rules. */
function pageOf(item: OperationsItem): string | null {
  if (isSource(item)) return '/platform/operations/sources';
  if (isAlerting(item)) return '/platform/alerts';
  return item.kind === 'device' && item.ref !== null ? `/platform/fleet/${encodeURIComponent(item.ref)}` : null;
}

/** What an item is called: its name with its number among those of one name, else its kind. */
function ItemName({ item }: { readonly item: OperationsItem }) {
  const { t, locale } = useI18n();
  const kind = t(`platform-operations.kind.${kindWord(item.kind)}`);
  const { number } = item.value;
  const alert = firingAlert(item);
  const own = alert === null ? item.name : ruleName(t, alert);
  const plain = own ?? (item.kind === 'device' ? t('platform-operations.unnamed') : kind);
  const name =
    typeof number === 'number'
      ? t('platform-operations.numbered', { name: plain, number: formatNumber(number, locale) })
      : plain;
  const page = pageOf(item);
  return (
    <span className="flex min-w-0 flex-col">
      {page !== null ? (
        <Link className={`${ROW_HIT} [overflow-wrap:anywhere]`} to={page} data-testid="platform-operations.item.link">
          {name}
        </Link>
      ) : (
        <span className="[overflow-wrap:anywhere]" data-testid="platform-operations.item.name">
          {name}
        </span>
      )}
      {name !== kind && (
        <span className="text-xs font-normal text-gray-600" data-testid="platform-operations.item.kind">
          {kind}
        </span>
      )}
    </span>
  );
}

/** What a firing alert is about, since when it fires, and that more of its rule do than the hub lists one by one. */
function AlertFigures({ alert, clock }: { readonly alert: FiringAlert; readonly clock: HubClock }) {
  const { t } = useI18n();
  const about = subject(t, alert);
  return (
    <>
      {about !== '' && (
        <span className="min-w-0 [overflow-wrap:anywhere]" data-testid="platform-operations.item.about">
          {about}
        </span>
      )}
      {alert.since !== null && (
        <Since
          text={(time) => t('platform-operations.value.since', { time })}
          at={alert.since}
          clock={clock}
          testId="platform-operations.item.since"
        />
      )}
      {alert.more && <span data-testid="platform-operations.item.more">{t('platform-operations.value.more')}</span>}
    </>
  );
}

/** The figures of an item the page has words for, each with the field of its `value` (08-monitoring.md section 8.2). */
function Figures({ item, clock }: { readonly item: OperationsItem; readonly clock: HubClock }) {
  const { t, locale } = useI18n();
  const { used_percent: used, waiting, version, last_seen_at: seen, last_success_at: good } = item.value;
  const { not_judged: open, rules, elsewhere } = item.value;
  const at = typeof seen === 'string' ? Date.parse(seen) : typeof good === 'string' ? Date.parse(good) : NaN;
  const result = decidingResult(item);
  return (
    <>
      {typeof open === 'number' && typeof rules === 'number' && (
        <span data-testid="platform-operations.item.not-judged">
          {t('platform-operations.value.not_judged', {
            count: formatNumber(open, locale),
            total: formatNumber(rules, locale),
          })}
        </span>
      )}
      {item.kind === 'alerts' && typeof elsewhere === 'number' && elsewhere > 0 && (
        // a note, no state: these rules never have data in the hub
        <span data-testid="platform-operations.item.elsewhere">
          {t('platform-operations.value.elsewhere', { count: formatNumber(elsewhere, locale) })}
        </span>
      )}
      {result !== null && (
        <span data-testid="platform-operations.item.result">{t(`platform-operations.result.${result}`)}</span>
      )}
      {typeof used === 'number' && (
        <span>{t('platform-operations.value.used', { percent: formatPercent(used / 100, locale) })}</span>
      )}
      {typeof waiting === 'number' && waiting > 0 && (
        <span>{t('platform-operations.value.waiting', { count: formatNumber(waiting, locale) })}</span>
      )}
      {typeof version === 'string' && <span>{t('platform-operations.value.version', { version })}</span>}
      {Number.isFinite(at) && (
        <Since
          text={(time) => t(`platform-operations.value.${typeof seen === 'string' ? 'seen' : 'good'}`, { time })}
          at={at}
          clock={clock}
          testId="platform-operations.item.last"
        />
      )}
    </>
  );
}

function ItemState({ row: { item, clock, old } }: { readonly row: OperationsRow }) {
  const { t } = useI18n();
  const alert = firingAlert(item);
  const quiet = item.kind === 'alerts' && item.state === 'ok';
  const state = t(quiet ? 'platform-operations.state.quiet' : `platform-operations.state.${stateWord(item.state)}`);
  // an evaluation that has ended says nothing about now: "last known: no alert is firing" would read as an all-clear
  const ended = item.kind === 'alerts' && old;
  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-x-2 text-sm text-gray-700">
      <span data-testid="platform-operations.item.state" data-state={item.state}>
        {ended ? t('platform-operations.state.unknown') : old ? t('platform-operations.state.last', { state }) : state}
      </span>
      {alert === null ? <Figures item={item} clock={clock} /> : <AlertFigures alert={alert} clock={clock} />}
    </span>
  );
}

/** How long ago an item was measured, with the hub's exact time on demand. */
function Age({ at, clock }: { readonly at: number; readonly clock: HubClock }) {
  return (
    <span className="relative z-[1]">
      <TimeLabel {...useAge(at, clock)} testId="platform-operations.item.age" />
    </span>
  );
}

function Never() {
  const { t } = useI18n();
  return (
    <span className="text-sm text-gray-600" data-testid="platform-operations.item.age">
      {t('platform-operations.never')}
    </span>
  );
}

/** The columns of an item. */
export function useOperationsColumns(): readonly Column<OperationsRow>[] {
  const { t } = useI18n();
  return useMemo(
    (): readonly Column<OperationsRow>[] => [
      {
        id: 'item',
        header: t('platform-operations.column.item'),
        kind: 'title',
        cell: ({ item }) => <ItemName item={item} />,
      },
      {
        id: 'colour',
        header: t('platform-operations.column.colour'),
        kind: 'status',
        cell: ({ colour }) => (
          <StateLabel
            label={t(`platform-operations.colour.${colour}`)}
            tone={COLOUR_TONE[colour]}
            code={colour}
            testId="platform-operations.item.colour"
          />
        ),
      },
      {
        id: 'state',
        header: t('platform-operations.column.state'),
        cell: (row) => <ItemState row={row} />,
      },
      {
        id: 'age',
        header: t('platform-operations.column.age'),
        kind: 'time',
        cell: ({ item: { measuredAt }, clock }) =>
          measuredAt === null ? <Never /> : <Age at={measuredAt} clock={clock} />,
      },
    ],
    [t],
  );
}

/** The (i) of both pages: what a colour means and that nothing old is green. */
export function OperationsInfo() {
  const { t } = useI18n();
  return (
    <Info topic={t('platform-operations.title')} testId="platform-operations.info">
      {t('platform-operations.info.colours')}
      {t('platform-operations.info.grey')}
    </Info>
  );
}
