// Which subscriptions served a session (ADR-103 section 5), as text: shared by every session row of the tab
// "Consumption" and the session detail. Each subscription is named by its e-mail address (owner order of 2026-12-23,
// `titleById` and `fullName` of `texts.ts`) - an own record as "My subscriptions" names it (the records are opened once,
// only when an own record served a session), one of another owner by the address the hub returned with the entry,
// sealed for the session's organization and opened here (another person's own one too: its owner seals it for the
// organizations it is a member of), never by its owner's name (ADR-703 §6, ADR-754 §9); one that has no address is left
// out, with no text in its place (ADR-1892 §6e) - with its tokens (and the four counts), requests, provider, its
// share of the session's tokens and its first and last use; the one in use now is marked; a session on no subscription
// says so with its access (the names the notifications use); the tokens no subscription holds; an older hub's answer "not
// reported".
import '../../core/i18n/lazy/notifications';
import { useCallback, useEffect, useState } from 'react';
import type { ServedBy, SessionSubscriptions } from '../../core/consumption/consumption';
import { relativeTime } from '../../core/calm/time';
import { formatNumber, localTimeZone } from '../../core/i18n';
import '../../core/i18n/lazy/consumption';
import { openAddressOf, ownProgramAddress, type ProgramAddress } from '../../core/subscriptions/addresses';
import { loadSubscriptions, providerName, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { useStore } from '../hooks/useStore';
import type { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { useTexts } from './texts';

type Translate = ReturnType<typeof useI18n>['t'];
type Locale = ReturnType<typeof useI18n>['locale'];

/** The name of a subscription that served a session as the reader reads it (`useServedName`); null for one without an
 *  address, which is not shown. */
export type ServedName = (served: ServedBy) => string | null;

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
  const shown = found.served.flatMap((served) => {
    const named = name(served);
    return named === null ? [] : [{ served, named }];
  });
  const parts = shown.map(({ served, named }) =>
    t('consumption.subscriptions.entry', {
      name: named,
      now: served.subscriptionId === found.current ? t('consumption.subscriptions.now') : '',
      tokens: number(served.tokens),
      input: number(served.inputTokens),
      output: number(served.outputTokens),
      read: number(served.cacheReadTokens),
      write: number(served.cacheWriteTokens),
      requests: number(served.requests),
      provider:
        served.provider === null ? t('consumption.subscriptions.provider.unknown') : providerName(served.provider),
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
  const lines: string[] = [];
  if (parts.length > 0) lines.push(t('consumption.subscriptions', { list: parts.join('; ') }));
  else if (found.served.length === 0) lines.push(t('consumption.subscriptions.empty'));
  if (found.access !== 'subscription') lines.push(t('consumption.subscriptions.none', { access }));
  if (found.unattributedTokens > 0)
    lines.push(t('consumption.subscriptions.unattributed', { tokens: number(found.unattributedTokens) }));
  return lines.join(' · ');
}

/** The rows of "My subscriptions" by record ID, read once and only when `wanted` (a record of the reader is to be
 *  named); null until they are read and when the read failed: then nobody knows what the list holds. */
export function useSubscriptionRows(wanted: boolean): ReadonlyMap<string, SubscriptionRow> | null {
  const { app } = useAppEnv();
  const [rows, setRows] = useState<ReadonlyMap<string, SubscriptionRow> | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!wanted || rows !== null || failed) return undefined;
    let live = true;
    loadSubscriptions(app.tasks).then(
      (found) => live && setRows(new Map(found.map((row) => [row.key, row]))),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [app, wanted, rows, failed]);
  return rows;
}

/** The name of an own subscription the list of the first program's records does not hold (`useOwnProgram`). */
export type UnlistedName = (id: string) => string | null;

/** Names an own subscription that is not in the user's list: the own login of the second program by its address, which
 *  is read once and only when `wanted`; until then and while it could not be read by the record ID. Any other one is
 *  gone or has no address: null, it is not shown. */
export function useOwnProgram(wanted: boolean): UnlistedName {
  const { app } = useAppEnv();
  // undefined until it is read
  const [program, setProgram] = useState<ProgramAddress | null | undefined>(undefined);
  useEffect(() => {
    if (!wanted || program !== undefined) return undefined;
    let live = true;
    void ownProgramAddress(app.tasks).then((found) => live && setProgram(found));
    return () => {
      live = false;
    };
  }, [app, wanted, program]);
  return useCallback<UnlistedName>(
    (id) => {
      if (program === undefined) return id;
      if (program === null) return null;
      if (program.id === null) return id;
      return program.id === id && !program.missing ? (program.email ?? id) : null;
    },
    [program],
  );
}

/** A row of the hub that names a subscription and carries its address (a served subscription, a counted one of the AI
 *  value overview, an entry of "Who used how much"). */
export type AddressedRow = Pick<ServedBy, 'subscriptionId' | 'address'>;

/** What a row carried: its subscription and its address as the hub returned it. */
const carried = (row: AddressedRow): string => JSON.stringify([row.subscriptionId, row.address]);

/** The address of a row as the reader may read it, null until it is opened and when it does not open here. */
export type AddressOf = (row: AddressedRow) => string | null;

/** The addresses of `rows`, opened from the address each row carried (`openAddressOf`) with the member keys the
 *  browser holds now (opened again when they or the answers change); nothing is kept beyond the page. Keyed by what the
 *  row carried (`carried`), so an address belongs to the answer it came with. The same function while nothing new is
 *  opened. */
export function useRowAddresses(rows: readonly AddressedRow[]): AddressOf {
  const { app } = useAppEnv();
  const orgs = useStore((state) => state.orgs, app.store);
  const wanted = [...new Set(rows.map(carried))].sort().join('\n');
  const [opened, setOpened] = useState<ReadonlyMap<string, string | null>>(new Map());
  useEffect(() => {
    let live = true;
    const state = app.store.getState();
    const entries = wanted === '' ? [] : wanted.split('\n');
    void Promise.all(
      entries.map(async (key) => {
        const [id, address] = JSON.parse(key) as [string, ServedBy['address']];
        return [key, await openAddressOf(state, id, address)] as const;
      }),
    ).then((found) => live && setOpened(new Map(found)));
    return () => {
      live = false;
    };
  }, [app, wanted, orgs]);
  return useCallback((row) => opened.get(carried(row)) ?? null, [opened]);
}

/** The names of the subscriptions that served the given sessions as the reader may read them (module comment). */
export function useServedName(blocks: readonly (SessionSubscriptions | null)[]): ServedName {
  const { app } = useAppEnv();
  const { fullName, titleById } = useTexts();
  const me = useStore((state) => state.me.userId, app.store);
  const own = blocks.some((block) => block?.served.some((served) => served.ownerId === me) === true);
  const rows = useSubscriptionRows(own);
  const unlisted = useOwnProgram(
    rows !== null &&
      blocks.some((block) => block?.served.some((item) => item.ownerId === me && !rows.has(item.subscriptionId))),
  );
  const others = blocks.flatMap((block) => block?.served.filter((served) => served.ownerId !== me) ?? []);
  const addressOf = useRowAddresses(others);
  // one namer while what it names by stays the same, so a list is not rebuilt on every render
  return useCallback<ServedName>(
    (served) => {
      // every subscription by its e-mail address (owner order of 2026-12-23): of another owner the address its entry
      // carried, opened for the reader (also of another person's own one), never its owner's name; without one not at
      // all
      if (served.ownerId !== me)
        return served.address === null ? null : titleById(served.subscriptionId, addressOf(served));
      // an own record with its second line (`fullName`); while the list is not known by its ID
      if (rows === null) return titleById(served.subscriptionId, null);
      const row = rows.get(served.subscriptionId);
      return row === undefined ? unlisted(served.subscriptionId) : fullName(row);
    },
    [me, rows, unlisted, addressOf, fullName, titleById],
  );
}
