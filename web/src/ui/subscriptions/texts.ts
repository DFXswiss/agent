// The texts of "My subscriptions" (rule E-30, KOR-68, ADR-642) shared by the page, its (i) and the
// usage overview: the time to a reset, the age of a read, the name of a window, the one name of a subscription (its
// e-mail address, `title`), a share left (every percentage in the format of the locale), and "usable" or "not usable"
// and when.
import { untilLabel } from '../../core/calm/time';
import {
  ageParts,
  type Failure,
  FAILURE_CAUSES,
  FULLEST,
  opening,
  providerName,
  shownEmail,
  type SubscriptionRow,
  unloaded,
  unverifiable,
} from '../../core/subscriptions/subscriptions';
import { formatPercent } from '../../core/monitoring/units';
import type { Figure } from '../../core/subscriptions/summary';
import { useMemo } from 'react';
import { useI18n } from '../i18n';
import { useClock } from '../settings/sections/model-quotas/summary';
import type { MissingReason, RowAddress } from '../../core/subscriptions/addresses';
import '../../core/i18n/lazy/calm';
import '../../core/i18n/lazy/subscriptions';
import '../../core/i18n/lazy/names';
import '../../core/i18n/lazy/subusage';

/** Older than this, a measurement is marked old. */
export const OLD_MS = 60 * 60 * 1000;
/** How often the shown ages and times to a reset move on. */
export const TICK_MS = 30_000;

export type { MissingReason };

/**
 * THE ONE NAME OF A SUBSCRIPTION (owner order of 2026-12-23: every subscription shows its e-mail address, a
 * placeholder name is not allowed; ADR-1892 section 6c as amended on 2026-12-23), for every
 * place that names a subscription - the subscriptions page, the usage screens, the access of a session, what a
 * subscription needs, its limits, the served subscriptions: its e-mail address, for every row alike - an own record by
 * the address it names (else the one stored for it, `storedAddress`), the own login of the second program by the
 * address its opened record names, a subscription of another owner (an organization's, a person's share, the operator's
 * pool) by the address its record carries sealed for the reader's organization, which the load of the row opened
 * (`core/subscriptions/addresses.ts`). Never a person's name and never a placeholder: where no address can be shown the
 * title says exactly why, with the subscription's ID and the step that repairs it (`missingText`; the visible ID is the
 * justified deviation from C4/C9 of ADR-1892 section 6c). A record that does not verify is never named by what it
 * claims (ADR-082 section 9.14): it says that its address cannot be read. The own name, the use or the program of a row
 * is its second line (`detail`).
 */
export function subscriptionNames(t: ReturnType<typeof useI18n>['t']) {
  /** Where no address can be shown (function comment): the reason, the ID and the step that repairs it. */
  const missingText = (reason: MissingReason, id: string, extra: { code?: string; label?: string } = {}): string =>
    reason === 'loading'
      ? t('subscriptions.address.loading')
      : t(`subscriptions.address.missing.${reason}`, { id, code: extra.code ?? '', label: extra.label ?? '' });
  /** The title of a subscription by its ID and the address its row carried (the served subscriptions, the access of a
   *  session, a use the list no longer names): the address, else why there is none. */
  const titleById = (id: string, address: RowAddress, label = ''): string =>
    address.status === 'found' ? address.email : missingText(address.reason, id, { label });
  /** The title of a row (function comment). */
  const title = (row: SubscriptionRow): string => {
    if (row.source === 'shared')
      return titleById(row.key, row.shared?.address ?? { status: 'missing', reason: 'unloaded' });
    if (row.source === 'operator') return missingText('file', row.key, { label: row.name ?? row.key });
    if (row.source === 'program') {
      // the own login of the second program: the address its opened record names (`programRow`)
      if (unverifiable(row)) return missingText('unverifiable', row.key);
      return titleById(row.key, row.program ?? { status: 'missing', reason: 'loading' }, providerName(row.provider));
    }
    if (opening(row)) return missingText('loading', row.key);
    if (unloaded(row)) return missingText('unloaded', row.key, { code: row.code ?? '' });
    return recordTitle(
      row.key,
      unverifiable(row) ? null : shownEmail(row),
      unverifiable(row) ? (row.code ?? '') : null,
    );
  };
  /** The title of a record its reader opened - an own one, or an organization's opened by its admin (the twin of
   *  `orgsubs.py`): the address it names; one that did not open (`code`) or names none says why with its ID. */
  function recordTitle(id: string, email: string | null, code: string | null): string {
    if (code !== null) return missingText('unverifiable', id, { code });
    return email ?? missingText('none', id);
  }
  /** The second line of a row: an own record's own name (or "own sessions" for the one of the own sessions), the
   *  program of the second program's login; null for every other row. */
  const detail = (row: SubscriptionRow): string | null => {
    if (row.source === 'program') return t('subscriptions.program.name', { program: providerName(row.provider) });
    if (row.source !== 'record') return null;
    const name = opening(row) || unverifiable(row) || unloaded(row) ? null : row.name;
    return name ?? (row.primary ? t('subscriptions.own') : null);
  };
  /** The title with the second line in brackets, as running text names a subscription (the access of a session, the
   *  limits of a subscription, what a subscription needs, the login of a subscription). */
  const fullName = (row: SubscriptionRow): string => {
    const name = title(row);
    const more = detail(row);
    return more === null || more === name ? name : t('subscriptions.title.detail', { title: name, detail: more });
  };
  return { missingText, titleById, title, recordTitle, detail, fullName };
}

/** Texts of the area with the time to a reset, the age of a read and the name of a window. */
export function useTexts() {
  const { t, locale } = useI18n();
  /** A share given in percent (0 … 100) in the format of the locale, with at most one decimal: "23.5%", "23,5 %"
   *  (ADR-796: numbers and percentages by locale). */
  const percent = (share: number): string => formatPercent(share / 100, locale);
  // the release time as the section "Model access and quotas" writes it (ADR-081 section 6)
  const clock = useClock();
  // the time to a reset as every calm page writes it (`untilLabel`, the wording of the time label: ADR-796 C7), so the
  // landing page and the full list say the same about one instant: "in 2 hr 14 min", "now" once it is reached
  const until = (at: number, now: number): string => untilLabel(at, { locale, now }, t);
  /** A release time: the time of day (with the date when it is not today) and the time until it. */
  const release = (key: string, at: number, now: number): string => t(key, { at: clock(at), in: until(at, now) });
  const age = (at: number, now: number): string => {
    const parts = ageParts(at, now);
    return t(`subscriptions.age.${parts.unit}`, { n: parts.value });
  };
  const windowName = (window: string): string =>
    window === FULLEST
      ? t('subscriptions.fullest')
      : window.startsWith('weekly:')
        ? t('subscriptions.window.model', { model: window.slice('weekly:'.length) })
        : t(`subscriptions.window.${window}`);
  // the one name of a subscription (`subscriptionNames`), the same functions while the locale stays
  const { missingText, titleById, title, recordTitle, detail, fullName } = useMemo(() => subscriptionNames(t), [t]);
  /** The status of a row in a word, with the code of a record that does not verify here ("not verifiable
   *  (header_invalid)"); one without a code - the hub's verdict alone, the second agent program's own login - without
   *  the bracket ("not verifiable"). */
  const statusText = (row: SubscriptionRow): string =>
    row.status === 'unverifiable' && row.code === null
      ? t('subscriptions.row.unverifiable')
      : t(`subscriptions.status.${row.status}`, { code: row.code ?? '' });
  /** Why the newest measurement of a subscription failed, as a sentence (the twin of `FAILURE_TEXTS` of the agent
   *  tool); without a cause (an older hub) or with one this client does not know, that its measurement failed. */
  const failureText = (failure: Failure | null): string =>
    t(
      failure !== null && FAILURE_CAUSES.some((cause) => cause === failure.cause)
        ? `subscriptions.failure.${failure.cause}`
        : 'subscriptions.failure.other',
    );
  /** The same with the age of the failed measurement, where the hub names its time. */
  const failureLine = (failure: Failure | null, now: number): string => {
    const at = failure?.at ?? null;
    return at === null
      ? failureText(failure)
      : `${failureText(failure)} · ${t('subscriptions.checked', { age: age(at, now) })}`;
  };
  /** A share left as text: "82% free". */
  const freeText = (free: number): string => t('subscriptions.free', { p: percent(free) });
  /** The one figure as text: "net 30% free". */
  const netText = (free: number): string => t('subscriptions.net', { p: percent(free) });
  /** How long something has lasted: "for 13 h". */
  const since = (at: number, now: number): string => {
    const parts = ageParts(at, now);
    return t(`subscriptions.since.${parts.unit}`, { n: parts.value });
  };
  return {
    t,
    locale,
    percent,
    clock,
    until,
    release,
    age,
    windowName,
    title,
    titleById,
    recordTitle,
    missingText,
    detail,
    fullName,
    statusText,
    failureText,
    failureLine,
    freeText,
    netText,
    since,
  };
}

/** "usable" or "not usable" and when: the text of the one figure of a subscription (the hub's). One only to look at
 *  (`only`, category `view`) is never "usable": its time is when its quota resets. */
export function useWhen() {
  const { t, release } = useTexts();
  return (figure: Figure, now: number, only = false): string =>
    figure.at === null
      ? figure.usable || only
        ? ''
        : t('subscriptions.again.open')
      : release(figure.usable || only ? 'subscriptions.resets' : 'subscriptions.again', figure.at, now);
}
