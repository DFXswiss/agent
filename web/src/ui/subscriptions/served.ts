// Which Claude subscriptions served a session (ADR-103 section 5), as text: shared by every session row of the tab
// "Consumption" and the session detail. Each subscription is named as the reader may read it - an own record as "My
// subscriptions" names it (the records are opened once, only when an own record served a session), one of `shared` of
// "My subscriptions" - a subscription of another owner the reader's sessions may use (ADR-703) - as there, "Shared
// subscription" with its ID (only the list is read for it, no record opened), another person's as "Subscription of
// <person>" - with its tokens (and the four counts), requests, its share of the session's tokens and
// its first and last use (a record is named, never shown by its ID: E-19, ADR-073; the agent tool names the ID); the one in use now is marked; a session on no subscription says so with its
// access (the names the notifications use); the tokens no subscription holds; an older hub's answer "not reported".
import { useCallback, useEffect, useState } from 'react';
import type { ServedBy, SessionSubscriptions } from '../../core/consumption/consumption';
import { formatEventTime, formatNumber, localTimeZone } from '../../core/i18n';
import '../../core/i18n/lazy/consumption';
import '../../core/i18n/lazy/subusage';
import { loadSubscriptions, sharedRows, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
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
  const when = (at: number) => formatEventTime(at, { locale, timeZone: localTimeZone(), now });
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

/** The names of the subscriptions that served the given sessions as the reader may read them (module comment). */
export function useServedName(orgId: string, blocks: readonly (SessionSubscriptions | null)[]): ServedName {
  const { app } = useAppEnv();
  const { t, rowName, locale } = useTexts();
  const me = useStore((state) => state.me.userId, app.store);
  const directory = useStore(selectDirectory(orgId), app.store);
  const items = blocks.flatMap((block) => block?.served ?? []);
  const own = items.some((item) => item.ownerId === me);
  // a further record of another person may be one of `shared` (ADR-703); another person's primary record never is
  const others = items.some((item) => item.ownerId !== me && !item.primary);
  const [rows, setRows] = useState<ReadonlyMap<string, SubscriptionRow> | null>(null);
  useEffect(() => {
    if ((!own && !others) || rows !== null) return undefined;
    let live = true;
    // with an own record the whole list (its records opened); else only `shared` of the list, no record opened
    const load = own
      ? loadSubscriptions(app.tasks)
      : app.tasks.client.request('GET', '/v1/me/subscriptions').then(sharedRows);
    load.then(
      (found) => live && setRows(new Map(found.map((row) => [row.key, row]))),
      () => live && setRows(new Map()),
    );
    return () => {
      live = false;
    };
  }, [app, own, others, rows]);
  // one namer while what it names by stays the same, so a list is not rebuilt on every render
  return useCallback<ServedName>(
    (served) => {
      const row = rows?.get(served.subscriptionId);
      // a subscription of `shared` is never named by its owner (ADR-703): the sentence with its ID, as on the page
      if (served.ownerId !== me && row?.source === 'shared') return rowName(row);
      if (served.ownerId !== me) return t('subusage.foreign', { name: personName(t, directory, served.ownerId) });
      return row === undefined ? t('subscriptions.unnamed') : rowName(row);
    },
    // `t` and `rowName` are new functions on every render and change only with the locale
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [me, directory, rows, locale],
  );
}
