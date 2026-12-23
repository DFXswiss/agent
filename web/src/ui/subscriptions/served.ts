// Which Claude subscriptions served a session (ADR-103 section 5), as text: shared by every session row of the tab
// "Consumption" and the session detail. Each subscription is named as the reader may read it - an own record as "My
// subscriptions" names it (the records are opened once, only when an own record served a session), a further one of
// another owner - which the reader's sessions may only use as a shared one - "Shared subscription" with its ID, never
// by its owner (ADR-703 §6, ADR-754 §9), another person's own one as "Subscription of
// <person>" - with its tokens (and the four counts), requests, its share of the session's tokens and its first and
// last use (any other record is named, never shown by its ID: E-19, ADR-073; the agent tool names the ID); the one in
// use now is marked; a session on no subscription says so with its access (the names the notifications use); the
// tokens no subscription holds; an older hub's answer "not reported".
import '../../core/i18n/lazy/notifications';
import { useCallback, useEffect, useState } from 'react';
import type { ServedBy, SessionSubscriptions } from '../../core/consumption/consumption';
import { relativeTime } from '../../core/calm/time';
import { formatNumber, localTimeZone } from '../../core/i18n';
import '../../core/i18n/lazy/consumption';
import '../../core/i18n/lazy/subusage';
import { loadSubscriptions, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { selectDirectory } from '../../core/tasks/directory';
import { useStore } from '../hooks/useStore';
import type { useI18n } from '../i18n';
import { personName } from '../names/names';
import { useAppEnv } from '../shell/context';
import { useTexts } from './texts';

type Translate = ReturnType<typeof useI18n>['t'];
type Locale = ReturnType<typeof useI18n>['locale'];

/** The name of a subscription that served a session as the reader may read it (`useServedName`). */
export type ServedName = (served: ServedBy) => string;

/** The access kinds the notifications name (`notifications.access.*`). */
const ACCESS_KINDS: readonly string[] = ['subscription', 'api_key', 'platform'];

/** The subscriptions of one session as text (module comment). */
export function servedText(
  t: Translate,
  locale: Locale,
  found: SessionSubscriptions | null,
  name: ServedName,
  now: number,
): string {
  if (found === null) return t('consumption.subscriptions.unknown');
  // the relative words of `TimeLabel` ("5 min. ago"), never milliseconds: the line is text, where the label cannot stand
  const when = (at: number) => relativeTime(at, { locale, timeZone: localTimeZone(), now });
  const number = (value: number) => formatNumber(value, locale);
  const parts = found.served.map((served) =>
    t('consumption.subscriptions.entry', {
      name: name(served),
      now: served.subscriptionId === found.current ? t('consumption.subscriptions.now') : '',
      tokens: number(served.tokens),
      input: number(served.inputTokens),
      output: number(served.outputTokens),
      read: number(served.cacheReadTokens),
      write: number(served.cacheWriteTokens),
      requests: number(served.requests),
      share: new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 1 }).format(served.tokenShare),
      first: when(served.firstAt),
      last: when(served.lastAt),
    }),
  );
  // the names of the access kinds the notifications use; an access no catalog names yet shows as the hub sends it
  const access =
    found.access === null
      ? t('consumption.access.none')
      : ACCESS_KINDS.includes(found.access)
        ? t(`notifications.access.${found.access}`)
        : found.access;
  const lines = [
    parts.length > 0
      ? t('consumption.subscriptions', { list: parts.join('; ') })
      : t('consumption.subscriptions.empty'),
  ];
  if (found.access !== 'subscription') lines.push(t('consumption.subscriptions.none', { access }));
  if (found.unattributedTokens > 0)
    lines.push(t('consumption.subscriptions.unattributed', { tokens: number(found.unattributedTokens) }));
  return lines.join(' · ');
}

/** The rows of "My subscriptions" by record ID, read once and only when `wanted` (a record of the reader is to be
 *  named); null until they are read, empty when the read failed. */
export function useSubscriptionRows(wanted: boolean): ReadonlyMap<string, SubscriptionRow> | null {
  const { app } = useAppEnv();
  const [rows, setRows] = useState<ReadonlyMap<string, SubscriptionRow> | null>(null);
  useEffect(() => {
    if (!wanted || rows !== null) return undefined;
    let live = true;
    loadSubscriptions(app.tasks).then(
      (found) => live && setRows(new Map(found.map((row) => [row.key, row]))),
      () => live && setRows(new Map()),
    );
    return () => {
      live = false;
    };
  }, [app, wanted, rows]);
  return rows;
}

/** The names of the subscriptions that served the given sessions as the reader may read them (module comment). */
export function useServedName(orgId: string, blocks: readonly (SessionSubscriptions | null)[]): ServedName {
  const { app } = useAppEnv();
  const { t, fullName, sharedName, locale } = useTexts();
  const me = useStore((state) => state.me.userId, app.store);
  const directory = useStore(selectDirectory(orgId), app.store);
  const own = blocks.some((block) => block?.served.some((served) => served.ownerId === me) === true);
  const rows = useSubscriptionRows(own);
  // one namer while what it names by stays the same, so a list is not rebuilt on every render
  return useCallback<ServedName>(
    (served) => {
      if (served.ownerId !== me) {
        // a further subscription of another owner is never named by its owner here (ADR-703 §6, ADR-754 §9): the
        // sentence "Shared subscription" with its ID; another person's own one by its owner (ADR-103 section 3)
        return served.primary
          ? t('subusage.foreign', { name: personName(t, directory, served.ownerId) })
          : sharedName(served.subscriptionId);
      }
      const row = rows?.get(served.subscriptionId);
      // an own record with the address of its account (`fullName`)
      return row === undefined ? t('subscriptions.unnamed') : fullName(row);
    },
    // `t`, `fullName` and `sharedName` are new functions on every render and change only with the locale
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [me, directory, rows, locale],
  );
}
