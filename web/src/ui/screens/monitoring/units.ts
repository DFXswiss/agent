// Value formatters of the monitoring screen with the active locale (core/monitoring/units.ts) and the unit words of
// the message catalog. The formatters are made once per locale and catalog (every row of the tree uses them) and the
// time zone is read once per page load.
import '../../../core/i18n/lazy/monitoring';
import { useMemo } from 'react';
import { logTime } from '../../../core/calm/time';
import { formatMoney, formatNumber, type I18n, localTimeZone } from '../../../core/i18n';
import type { Locale } from '../../../core/i18n/locale';
import {
  formatBytes,
  formatCores,
  formatDuration,
  formatLoad,
  formatPercent,
  formatRate,
} from '../../../core/monitoring/units';
import { formatPsi } from '../../../core/monitoring/memory';
import type { ChartUnit } from '../../../core/monitoring/series';
import { useI18n } from '../../i18n';

export interface Units {
  readonly bytes: (value: number) => string;
  readonly rate: (value: number) => string;
  readonly cores: (value: number) => string;
  readonly percent: (value: number) => string;
  /** A pressure share (PSI) in percent 0…100, as the kernel reports it, in #385's format of the memory pressure. */
  readonly psi: (value: number) => string;
  /** A plain number with two decimals (the load). */
  readonly load: (value: number) => string;
  readonly duration: (seconds: number) => string;
  readonly money: (usd: number) => string;
  readonly number: (value: number) => string;
  readonly time: (epochMs: number) => string;
  /** An axis tick (unix seconds) of a chart spanning `spanSeconds`: hours and minutes, with the date beyond a day and
   *  with the seconds on an axis shorter than `SHORT_AXIS` (a short job), so its ticks and ends never read alike. */
  readonly tick: (seconds: number, spanSeconds: number) => string;
  readonly of: (unit: ChartUnit) => (value: number) => string;
}

/** The longest axis whose ticks name seconds (`Units.tick`): below 5 minutes the ticks of the wide chart stand less
 *  than a minute apart, and the two ends of a narrow chart may fall into one minute. */
export const SHORT_AXIS = 300;

/** What a tick names besides hours and minutes: the date beyond a day, the seconds on a short axis. */
type TickKind = 'date' | 'plain' | 'seconds';

const tickKind = (spanSeconds: number): TickKind =>
  spanSeconds > 86_400 ? 'date' : spanSeconds < SHORT_AXIS ? 'seconds' : 'plain';

/** Axis tick formats per locale, time zone and kind (`TickKind`). */
const ticks = new Map<string, Intl.DateTimeFormat>();

function tickFormat(locale: Locale, timeZone: string, kind: TickKind): Intl.DateTimeFormat {
  const key = `${locale} ${timeZone} ${kind}`;
  let format = ticks.get(key);
  if (format === undefined) {
    format = new Intl.DateTimeFormat(locale, {
      timeZone,
      hourCycle: 'h23',
      hour: '2-digit',
      minute: '2-digit',
      ...(kind === 'date' && { day: '2-digit', month: '2-digit' }),
      ...(kind === 'seconds' && { second: '2-digit' }),
    });
    ticks.set(key, format);
  }
  return format;
}

export function useUnits(): Units {
  const { t, locale } = useI18n();
  return useMemo(() => makeUnits(t, locale), [t, locale]);
}

function makeUnits(t: I18n['t'], locale: Locale): Units {
  const timeZone = localTimeZone();
  const units: Omit<Units, 'of'> = {
    bytes: (value) => formatBytes(value, locale),
    rate: (value) => formatRate(value, locale),
    cores: (value) => t('monitoring.unit.cores', { value: formatCores(value, locale) }),
    percent: (value) => formatPercent(value, locale),
    psi: (value) => formatPsi(value, locale),
    load: (value) => formatLoad(value, locale),
    duration: formatDuration,
    money: (usd) => formatMoney(usd, locale),
    number: (value) => formatNumber(value, locale),
    // the words of `TimeLabel`'s log time (no milliseconds on a page, 06-web.md section 12.4): a chart's tooltip and
    // data table are text, where the label itself cannot stand
    time: (epochMs) => logTime(epochMs, { locale, timeZone, now: Date.now() }),
    tick: (seconds, spanSeconds) => tickFormat(locale, timeZone, tickKind(spanSeconds)).format(seconds * 1000),
  };
  const byUnit = {
    bytes: units.bytes,
    rate: units.rate,
    cores: units.cores,
    ratio: units.percent,
    psi: units.psi,
    load: units.load,
  };
  return { ...units, of: (unit) => byUnit[unit] };
}
