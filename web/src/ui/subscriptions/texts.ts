// The texts of "My subscriptions" (rule E-30, KOR-68, ADR-642) shared by the page, its (i) and the
// usage overview: the time to a reset, the age of a read, the name of a window and of a subscription, a share left, and
// "usable" or "not usable" and when.
import {
  ageParts,
  FULLEST,
  type SubscriptionRow,
  unverifiable,
  untilParts,
} from '../../core/subscriptions/subscriptions';
import type { Figure } from '../../core/subscriptions/summary';
import { useI18n } from '../i18n';
import { useClock } from '../settings/sections/model-quotas/summary';
import '../../core/i18n/lazy/subscriptions';
import '../../core/i18n/lazy/names';

/** Older than this, a measurement is marked old. */
export const OLD_MS = 60 * 60 * 1000;
/** How often the shown ages and times to a reset move on. */
export const TICK_MS = 30_000;

export const percent = (share: number): string => `${Math.round(share * 10) / 10}%`;

/** Texts of the area with the time to a reset, the age of a read and the name of a window. */
export function useTexts() {
  const { t, locale } = useI18n();
  // the release time as the section "Model access and quotas" writes it (ADR-081 section 6)
  const clock = useClock();
  const until = (at: number, now: number): string => {
    const parts = untilParts(at, now);
    return t(`subscriptions.until.${parts.kind}`, { a: parts.a, b: parts.b });
  };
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
  // one that does not verify is never named by what it claims (ADR-082 section 9.14); another owner's subscription is
  // never named by its owner (ADR-703): a sentence with its whole ID (`names.id.value`, ADR-073), so the (i) of a total
  // and the labels of its bars tell several of them apart; its line shows the sentence with the ID as a second line
  // (`NoName`); `sharedName` names every further subscription of another owner so, also one the list does not hold
  const sharedName = (id: string): string => `${t('subscriptions.shared.name')} (${t('names.id.value', { id })})`;
  const rowName = (row: SubscriptionRow): string =>
    unverifiable(row)
      ? t('subscriptions.unverifiable.name')
      : row.source === 'shared'
        ? sharedName(row.key)
        : (row.name ?? (row.primary ? t('subscriptions.own') : (row.email ?? t('subscriptions.unnamed'))));
  /** A share left as text: "82% free". */
  const freeText = (free: number): string => t('subscriptions.free', { p: percent(free) });
  /** The one figure as text: "net 30% free". */
  const netText = (free: number): string => t('subscriptions.net', { p: percent(free) });
  /** How long something has lasted: "for 13 h". */
  const since = (at: number, now: number): string => {
    const parts = ageParts(at, now);
    return t(`subscriptions.since.${parts.unit}`, { n: parts.value });
  };
  return { t, locale, clock, until, release, age, windowName, rowName, sharedName, freeText, netText, since };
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
