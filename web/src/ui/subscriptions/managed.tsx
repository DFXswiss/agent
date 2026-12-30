// What the lists of "Manage subscriptions" share - the user's own subscriptions (`SubscriptionManager.tsx`) and those of
// an organization (`OrgManager.tsx`): the list read when shown and again after every change (the rows stay while it is
// read and when that fails, so an open dialog and its outcome stay visible; a list read in parts shows each part at
// once), a card with an open form that stays in the short list and in the full one, one row (`SubscriptionCard`), what
// was just logged in and is not listed yet (`useAdded`, `AddedNote`), and "Loading" or the failure with "Try again".
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { OpenForms, Subscription } from '../../core/credentials/subscriptions';
import { formatNumber } from '../../core/i18n';
import { requestErrorCode } from '../../core/requests/client';
import { shortList } from '../../core/subscriptions/manage-view';
import { type OwnManaged, type Reading, unreadCode } from '../../core/subscriptions/ownmanage';
import { useFreshReload } from '../hooks/useFreshReload';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { useAppEnv } from '../shell/context';
import { RELOAD_MS } from './addedPace';
import { useRefusal } from './refusal';
import { type OnOpen, SubscriptionCard } from './SubscriptionCard';
import { REFRESH_MS } from './useSubscriptions';
import '../../core/i18n/lazy/subscription-login';

/** `found` is what was read last, also while it is read again and after that failed: only `ready` says that it is what
 *  the last read found. */
export type Loaded<T> =
  | { readonly kind: 'loading'; readonly found: T | null }
  | { readonly kind: 'ready'; readonly found: T }
  | { readonly kind: 'error'; readonly found: T | null; readonly code: string };

/** What `load` (a stable function) reads, when shown, again on `reload` and every `REFRESH_MS` like "My subscriptions";
 *  the found one stays while it is read again and beside a failure, and a part `load` hands on (`Reading`) is shown at
 *  once, a whole one as `ready`. `ended`: a whole list or a failure was shown before, so what is shown is not the first
 *  read's part. */
export function useLoaded<T>(load: (reading: Reading<T>) => Promise<T>): {
  readonly state: Loaded<T>;
  readonly reload: () => void;
  readonly ended: boolean;
} {
  const { app } = useAppEnv();
  const [state, setState] = useState<Loaded<T>>({ kind: 'loading', found: null });
  const [ended, setEnded] = useState(false);
  const [round, setRound] = useState(0);
  // what is shown, for the next read
  const shown = useRef<T | null>(null);
  const reload = useCallback(() => {
    setState({ kind: 'loading', found: shown.current });
    setRound((value) => value + 1);
  }, []);
  useEffect(() => {
    // a list that arrives after the manager is gone (or after a newer reload) sets nothing
    let current = true;
    const show = (next: Loaded<T>) => {
      if (!current) return;
      shown.current = next.found;
      setState(next);
      if (next.kind !== 'loading') setEnded(true);
    };
    load({
      shown: shown.current,
      onPart: (found, whole = false) => show({ kind: whole ? 'ready' : 'loading', found }),
      live: () => current,
    }).then(
      (found) => show({ kind: 'ready', found }),
      (error: unknown) => show({ kind: 'error', found: shown.current, code: requestErrorCode(error) }),
    );
    return () => {
      current = false;
    };
  }, [load, round]);
  useFreshReload(app.store, reload, REFRESH_MS);
  return { state, reload, ended };
}

/** How long a list is read every `RELOAD_MS`: the hub names a record without any outcome after two minutes at the
 * latest (ADR-1892 section 6d). Afterwards the refresh of the page (`useLoaded`) goes on alone. */
const ADDED_MS = 180_000;

/** The subscriptions just logged in (`expect` with their IDs) that the list does not name yet: a record is listed once
 *  its first measurement ended, seconds after its login, so the list is read again until it is there. `items` may be
 *  the first rows alone, which never name one behind them: it is listed as well once the hub's `unlisted` of a read that
 *  began after `expect` (then `state` is `ready` again) does not name it; null from a hub that sends none. */
export function useAdded(
  state: Loaded<unknown>,
  items: readonly Subscription[] | null,
  unlisted: readonly string[] | null,
  reload: () => void,
): { readonly waiting: readonly string[]; readonly expect: (ids: readonly string[]) => void } {
  const [added, setAdded] = useState<{ readonly ids: readonly string[]; readonly since: number }>({
    ids: [],
    since: 0,
  });
  // one that was listed is not waited for again, also when it is removed later (state derived during render)
  const behind = (id: string): boolean => state.kind === 'ready' && unlisted !== null && !unlisted.includes(id);
  const waiting = added.ids.filter((id) => !(items ?? []).some((item) => item.id === id) && !behind(id));
  if (waiting.length < added.ids.length) setAdded({ ...added, ids: waiting });
  const expect = useCallback(
    (ids: readonly string[]) => {
      setAdded((current) => ({ ids: [...current.ids, ...ids], since: Date.now() }));
      reload();
    },
    [reload],
  );
  const due = waiting.length > 0 && state.kind === 'ready';
  useEffect(() => {
    if (!due || Date.now() - added.since > ADDED_MS) return;
    const timer = setTimeout(reload, RELOAD_MS);
    return () => clearTimeout(timer);
  }, [due, state, added.since, reload]);
  return { waiting, expect };
}

/** Says that the platform reads what was just logged in and that it appears in the list by itself. */
export function AddedNote({ waiting, testId }: { readonly waiting: readonly string[]; readonly testId: string }) {
  const { t } = useI18n();
  if (waiting.length === 0) return null;
  return (
    <p role="status" data-testid={`${testId}.reading`}>
      {t('subscription-login.added.reading')}
    </p>
  );
}

/** One subscription of a list with what its row needs to read the lists again. */
export interface Managed {
  readonly item: Subscription;
  readonly onChanged: () => void;
  /** After a move, which changes the own list and an organization's. */
  readonly onMoved: () => void;
  /** Both lists keep a card with an open form (`useShortList`, `useFullList`). */
  readonly onOpen: OnOpen;
}

export const managedKey = (entry: Managed): string => entry.item.id;
/** Whether two entries of a full list are the same row (its `onOpen` never changes). */
export const sameManaged = (a: Managed, b: Managed): boolean =>
  a.item === b.item && a.onChanged === b.onChanged && a.onMoved === b.onMoved;

export function ManagedRow({ item: { item, ...told } }: RowProps<Managed>) {
  return <SubscriptionCard item={item} {...told} />;
}

/** The cards with an open form as they tell it: their IDs alone, never what they show. */
export interface Forms {
  readonly open: ReadonlySet<string>;
  readonly onOpen: OnOpen;
  /** The IDs at the time it is called, for a read that runs while forms open and close; it never changes. */
  readonly now: OpenForms;
}

export function useOpenForms(): Forms {
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  const latest = useRef(open);
  const now = useCallback(() => latest.current, []);
  const onOpen = useCallback<OnOpen>((id, opened) => {
    const next = new Set(latest.current);
    if (opened) next.add(id);
    else next.delete(id);
    latest.current = next;
    setOpen(next);
  }, []);
  return { open, onOpen, now };
}

/** What a full list does for a card with an open form: neither a read that changes the name, the state or the use of
 *  the subscription or its place in the order, nor the search, a filter or the scrolling of the person takes the card
 *  and what was typed there away (`held`, for `FullListPage`). Only such cards are rendered beyond the window. */
export function useFullList(): { readonly onOpen: OnOpen; readonly held: (entry: Managed) => boolean } {
  const { open, onOpen } = useOpenForms();
  const held = useCallback((entry: Managed) => open.has(entry.item.id), [open]);
  return { onOpen, held };
}

/** The short list of `items` on the landing page, the first ones in the hub's order: as many as there is `room` for.
 *  A card with an open form stays in it until the form is closed (`shortList`), so a row that arrives late or changes
 *  its state never takes an edit or a login in progress away, also when the hub's first ones no longer name it: then
 *  the read of `items` asks for it by its ID and it stands last (`forms`, which that read was given). `count` is the
 *  number of the rows that were read. */
export function useShortList(
  items: readonly Subscription[] | undefined,
  { open, onOpen }: Forms,
  room: number,
  onChanged: () => void,
  onMoved: () => void,
): { readonly count: number; readonly shown: readonly Managed[]; readonly limit: number } {
  const rows = useMemo(
    () => (items ?? []).map((item): Managed => ({ item, onChanged, onMoved, onOpen })),
    [items, onChanged, onMoved, onOpen],
  );
  return { count: rows.length, ...shortList(rows, open, room) };
}

/** The text a search of a full list matches. */
export const managedText = (entry: Managed): string =>
  [entry.item.name, entry.item.email, entry.item.note, entry.item.mailbox].filter((part) => part !== null).join(' ');

/** A row of the landing page: from `md` its controls (full touch targets) give it its height, so it needs little
 *  space of its own above and below them and ten rows fit the height of a calm page. */
const COMPACT = { className: 'md:py-1' } as const;
export const compactRow = () => COMPACT;

/** Below the first ones of a list that has more: in which order the whole one stands, since only the list page reads
 *  the status of every subscription, and, where no figure names it (`waiting`), how many wait for a login. */
export function MoreLine({ waiting = null, testId }: { readonly waiting?: number | null; readonly testId: string }) {
  const { t, locale } = useI18n();
  return (
    <p className="flex flex-wrap gap-x-2 text-sm text-gray-600" data-testid={testId}>
      {waiting !== null && <span>{t('subscription-login.first.waiting', { n: formatNumber(waiting, locale) })}</span>}
      <span>{t('subscription-login.first.order')}</span>
    </p>
  );
}

/** While the list is read: "Loading", or the failure with "Try again", also beside the rows shown before (`rows`, their
 *  number). `part`: what was read, which says it of a record that could not be read as well, and for the own list, read
 *  in parts, why it is not whole. */
export function LoadState<T>({
  state,
  reload,
  testId = 'submanage',
  part = null,
  rows = 0,
}: {
  readonly state: Loaded<T>;
  readonly reload: () => void;
  readonly testId?: string;
  readonly part?: (Pick<OwnManaged, 'items'> & Partial<Pick<OwnManaged, 'failed'>>) | null;
  readonly rows?: number;
}) {
  const { t } = useI18n();
  const refusal = useRefusal();
  // a row that could not be read is said at once, also while the read of another one hangs: a row kept from the read
  // before carries no failure any more (`loadOwnManaged`)
  const unread = part === null ? null : unreadCode(part);
  const code = state.kind === 'error' ? state.code : (part?.failed ?? unread);
  if (code !== null)
    return (
      <>
        <p role="alert" data-testid={`${testId}.failed`} data-code={code}>
          {t(rows > 0 ? 'subscription-login.load-failed.some' : 'subscription-login.load-failed', {
            reason: refusal(code),
          })}
        </p>
        <button type="button" className={`${BUTTON} self-start`} onClick={reload} data-testid={`${testId}.retry`}>
          {t('subscription-login.retry')}
        </button>
      </>
    );
  if (state.kind === 'loading')
    return (
      <p aria-live="polite" data-testid={`${testId}.loading`}>
        {t('subscription-login.loading')}
      </p>
    );
  return null;
}
