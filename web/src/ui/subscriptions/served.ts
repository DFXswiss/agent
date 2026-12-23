// Which Claude subscriptions served a session (ADR-103 section 5), as text: shared by every session row of the tab
// "Consumption" and the session detail. Each subscription is named by its e-mail address (owner order of 2026-12-23,
// `titleById` and `fullName` of `texts.ts`) - an own record as "My subscriptions" names it (the records are opened once,
// only when an own record served a session), one of another owner by the address sealed for the reader's
// organizations, never by its owner's name (ADR-703 §6, ADR-754 §9), another person's own one - shared with nobody -
// by that fact and its ID - with its tokens (and the four counts), requests, its share of the session's tokens and its first and
// last use (any other record is named, never shown by its ID: E-19, ADR-073; the agent tool names the ID); the one in
// use now is marked; a session on no subscription says so with its access (the names the notifications use); the
// tokens no subscription holds; an older hub's answer "not reported".
import '../../core/i18n/lazy/notifications';
import { useCallback, useEffect, useState } from 'react';
import type { ServedBy, SessionSubscriptions } from '../../core/consumption/consumption';
import { relativeTime } from '../../core/calm/time';
import { formatNumber, localTimeZone } from '../../core/i18n';
import '../../core/i18n/lazy/consumption';
import { loadSubscriptions, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { useStore } from '../hooks/useStore';
import type { useI18n } from '../i18n';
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

/** The rows of "My subscriptions" by record ID (`useSubscriptionRows`): null until they are read, `failed` when the read
 *  failed. */
export type RowsRead = ReadonlyMap<string, SubscriptionRow> | null | 'failed';

/** The title of a subscription of the reader that `rows` do not hold: still read, not loaded, or no longer listed. */
export const absentReason = (rows: RowsRead): 'loading' | 'unloaded' | 'gone' =>
  rows === null ? 'loading' : rows === 'failed' ? 'unloaded' : 'gone';

/** The rows of "My subscriptions" by record ID, read once and only when `wanted` (a record of the reader is to be
 *  named). */
export function useSubscriptionRows(wanted: boolean): RowsRead {
  const { app } = useAppEnv();
  const [rows, setRows] = useState<RowsRead>(null);
  useEffect(() => {
    if (!wanted || rows !== null) return undefined;
    let live = true;
    loadSubscriptions(app.tasks).then(
      (found) => live && setRows(new Map(found.map((row) => [row.key, row]))),
      () => live && setRows('failed'),
    );
    return () => {
      live = false;
    };
  }, [app, wanted, rows]);
  return rows;
}

/** The names of the subscriptions that served the given sessions as the reader may read them (module comment). */
export function useServedName(blocks: readonly (SessionSubscriptions | null)[]): ServedName {
  const { app } = useAppEnv();
  const { fullName, titleById, missingText } = useTexts();
  const me = useStore((state) => state.me.userId, app.store);
  const own = blocks.some((block) => block?.served.some((served) => served.ownerId === me) === true);
  const rows = useSubscriptionRows(own);
  // one namer while what it names by stays the same, so a list is not rebuilt on every render
  return useCallback<ServedName>(
    (served) => {
      // every subscription by its e-mail address (owner order of 2026-12-23): of another owner the address sealed for
      // the reader's organizations (`titleById`; another person's own one is shared with nobody: it says so with its
      // ID), never its owner's name
      if (served.ownerId !== me) return titleById(served.subscriptionId, served.ownerId, served.primary);
      const row = rows === null || rows === 'failed' ? undefined : rows.get(served.subscriptionId);
      // an own record with its second line (`fullName`); one the list does not hold says why with its ID
      if (row !== undefined) return fullName(row);
      return missingText(absentReason(rows), served.subscriptionId);
    },
    [me, rows, fullName, titleById, missingText],
  );
}
