// The texts of "My subscriptions" (rule E-30, KOR-68, ADR-642) shared by the page, its (i) and the
// usage overview: the time to a reset, the age of a read, the name of a window and of a subscription, a share left
// (every percentage in the format of the locale), and "usable" or "not usable" and when.
import { untilLabel } from '../../core/calm/time';
import {
  ageParts,
  emailUnknown,
  FULLEST,
  providerName,
  type SubscriptionRow,
  unverifiable,
} from '../../core/subscriptions/subscriptions';
import { formatPercent } from '../../core/monitoring/units';
import type { Figure } from '../../core/subscriptions/summary';
import { createContext, useContext } from 'react';
import { useI18n } from '../i18n';
import { useClock } from '../settings/sections/model-quotas/summary';
import '../../core/i18n/lazy/calm';
import '../../core/i18n/lazy/subscriptions';
import '../../core/i18n/lazy/names';
import '../../core/i18n/lazy/subusage';

/** Older than this, a measurement is marked old. */
export const OLD_MS = 60 * 60 * 1000;
/** How often the shown ages and times to a reset move on. */
export const TICK_MS = 30_000;

/** The owners of the shared subscriptions of the page by record ID, as their organization's member list names them
 *  (ADR-754; `useOwnerNames` of `ProviderList.tsx` provides them); empty outside the list. */
export const OwnerNames = createContext<ReadonlyMap<string, string>>(new Map());

/** Texts of the area with the time to a reset, the age of a read and the name of a window. */
export function useTexts() {
  const { t, locale } = useI18n();
  const owners = useContext(OwnerNames);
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
  // one that does not verify is never named by what it claims (ADR-082 section 9.14); a row of another owner's
  // subscription is a sentence with its whole ID (`names.id.value`, ADR-073), so the (i) of a total and the labels of
  // its bars tell several of them apart: "Subscription of <owner>" for one shared with an organization whose owner the
  // page names (`OwnerNames`, ADR-754), else "Shared subscription"; its line and the (i) texts show the sentence alone, the ID
  // behind the copy control (`rowTitle`, `NameWithId`: ADR-796 C9); `sharedName` names every further subscription of another owner outside this list so (the usage
  // overview, the served subscriptions: by its `primary` flag alone, ADR-703 section 6)
  const sharedName = (id: string): string => `${t('subscriptions.shared.name')} (${t('names.id.value', { id })})`;
  /** The sentence of a row of another owner's subscription, without its ID (module comment above). */
  const sharedText = (row: SubscriptionRow): string => {
    const owner = owners.get(row.key);
    return owner === undefined ? t('subscriptions.shared.name') : t('subusage.foreign', { name: owner });
  };
  // the second agent program's own login is sealed under the owner's `CK` like the first program's and managed on
  // "Model access": this page opens nothing of it and names it by its provider ("Your ChatGPT subscription"); one the
  // hub does not verify is "not verifiable" like every such record
  const rowName = (row: SubscriptionRow): string =>
    unverifiable(row)
      ? t('subscriptions.unverifiable.name')
      : row.source === 'shared'
        ? `${sharedText(row)} (${t('names.id.value', { id: row.key })})`
        : row.source === 'program'
          ? t('subscriptions.program.name', { program: providerName(row.provider) })
          : (row.name ?? (row.primary ? t('subscriptions.own') : (row.email ?? t('subscriptions.unnamed'))));
  /** The name of a row as a page shows it (ADR-796, C9: no ID in the visible text): `rowName`, a row of another
   *  owner's subscription by its sentence alone – its ID is handed out by the copy control beside it (`NameWithId`).
   *  `rowName` stays the accessible name of its bars, which tells several shared ones apart for a screen reader. */
  const rowTitle = (row: SubscriptionRow): string =>
    row.source === 'shared' && !unverifiable(row) ? sharedText(row) : rowName(row);
  /** The address of the account a row belongs to as the pages show it: the record's, "e-mail unknown" for an own
   *  record that opened without one (`emailUnknown`), else null (nothing to say). */
  const emailText = (row: SubscriptionRow): string | null =>
    row.email ?? (emailUnknown(row) ? t('subscriptions.email.unknown') : null);
  /** `rowName` with the address of its account in brackets (`emailText`), as running text names a subscription (the
   *  access of a session, the limits of a subscription, what a subscription needs); the name alone when there is no
   *  address to show or the name is the address. */
  const fullName = (row: SubscriptionRow): string => {
    const name = rowName(row);
    const email = emailText(row);
    return email === null || email === name ? name : t('subscriptions.name.email', { name, email });
  };
  /** The status of a row in a word, with the code of a record that does not verify here ("not verifiable
   *  (header_invalid)"); one without a code - the hub's verdict alone, the second agent program's own login - without
   *  the bracket ("not verifiable"). */
  const statusText = (row: SubscriptionRow): string =>
    row.status === 'unverifiable' && row.code === null
      ? t('subscriptions.status.unverifiable_hub')
      : t(`subscriptions.status.${row.status}`, { code: row.code ?? '' });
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
    rowName,
    rowTitle,
    emailText,
    fullName,
    sharedName,
    sharedText,
    statusText,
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
