// What the lists of "Manage subscriptions" share - the user's own subscriptions (`SubscriptionManager.tsx`) and those of
// an organization (`OrgManager.tsx`): the list read when shown and again after every change (the rows stay while it is
// read, so an open dialog and its outcome stay visible; a list read in parts shows each part at once), one row
// (`SubscriptionCard`), what was just logged in and is not listed yet (`useAdded`, `AddedNote`), and "Loading" or the
// failure with "Try again".
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Subscription } from '../../core/credentials/subscriptions';
import { requestErrorCode } from '../../core/requests/client';
import { attention, shortList } from '../../core/subscriptions/manage-view';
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

export type Loaded<T> =
  | { readonly kind: 'loading'; readonly found: T | null }
  | { readonly kind: 'ready'; readonly found: T }
  | { readonly kind: 'error'; readonly code: string };

/** What `load` (a stable function) reads, when shown, again on `reload` and every `REFRESH_MS` like "My subscriptions";
 *  the found one stays while it is read again, and a part `load` hands on (`Reading`) is shown at once. `ended`: a read
 *  has ended before, so what is shown is not the first one's part. */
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
      shown.current = foundOf(next);
      setState(next);
      if (next.kind !== 'loading') setEnded(true);
    };
    load({
      shown: shown.current,
      onPart: (found) => show({ kind: 'loading', found }),
      live: () => current,
    }).then(
      (found) => show({ kind: 'ready', found }),
      (error: unknown) => show({ kind: 'error', code: requestErrorCode(error) }),
    );
    return () => {
      current = false;
    };
  }, [load, round]);
  useFreshReload(app.store, reload, REFRESH_MS);
  return { state, reload, ended };
}

export const foundOf = <T,>(state: Loaded<T>): T | null => (state.kind === 'error' ? null : state.found);

/** How long a list is read every `RELOAD_MS`: the hub names a record without any outcome after two minutes at the
 * latest (ADR-1892 section 6d). Afterwards the refresh of the page (`useLoaded`) goes on alone. */
const ADDED_MS = 180_000;
/** Stands for the ID of an organization's login of the second provider without an ID, which its device chooses. */
export const UNNAMED_LOGIN = 'unnamed';

/** Whether `item` is the login `id` names; one without an ID is an organization's first of the second provider
 *  (`programTarget`), so the first one listed is it. */
const isAdded = (item: Subscription, id: string): boolean =>
  item.id === id || (id === UNNAMED_LOGIN && item.owned !== undefined && item.provider === 'openai');

/** The subscriptions just logged in (`expect` with their IDs) that the list does not name yet: a record is listed once
 *  its first measurement ended, seconds after its login, so the list is read again until it is there. */
export function useAdded(
  state: Loaded<unknown>,
  items: readonly Subscription[] | null,
  reload: () => void,
): { readonly waiting: readonly string[]; readonly expect: (ids: readonly string[]) => void } {
  const [added, setAdded] = useState<{ readonly ids: readonly string[]; readonly since: number }>({
    ids: [],
    since: 0,
  });
  // one that was listed is not waited for again, also when it is removed later (state derived during render)
  const waiting = added.ids.filter((id) => !(items ?? []).some((item) => isAdded(item, id)));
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
  /** In a short list, which keeps a card with an open form (`useShortList`); a full list has every row. */
  readonly onOpen?: OnOpen;
}

export const managedKey = (entry: Managed): string => entry.item.id;
/** Whether two entries of a full list are the same row (`onOpen` is a short list's alone). */
export const sameManaged = (a: Managed, b: Managed): boolean =>
  a.item === b.item && a.onChanged === b.onChanged && a.onMoved === b.onMoved;

export function ManagedRow({ item: { item, ...told } }: RowProps<Managed>) {
  return <SubscriptionCard item={item} {...told} />;
}

/** The short list of `items` on the landing page: the ones that need attention first, as many as there is `room` for.
 *  A card with an open form stays in it until the form is closed (`shortList`), so a row that arrives late or changes
 *  its state never takes an edit or a login in progress away. `count` is the number of all rows. */
export function useShortList(
  items: readonly Subscription[] | undefined,
  room: number,
  onChanged: () => void,
  onMoved: () => void,
): { readonly count: number; readonly shown: readonly Managed[]; readonly limit: number } {
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  const onOpen = useCallback<OnOpen>((id, opened) => {
    setOpen((before) => new Set(opened ? [...before, id] : [...before].filter((other) => other !== id)));
  }, []);
  const rows = useMemo(
    () => [...(items ?? [])].sort(attention).map((item): Managed => ({ item, onChanged, onMoved, onOpen })),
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

/** While the list is not there: "Loading", or the failure with "Try again". The own list, which is read in parts
 *  (`part`), says the same beside the rows it has: that some could not be read, or that more are to come. */
export function LoadState<T>({
  state,
  reload,
  testId = 'submanage',
  part = null,
}: {
  readonly state: Loaded<T>;
  readonly reload: () => void;
  readonly testId?: string;
  readonly part?: OwnManaged | null;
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
          {t(
            part !== null && part.items.length > 0
              ? 'subscription-login.load-failed.some'
              : 'subscription-login.load-failed',
            { reason: refusal(code) },
          )}
        </p>
        <button type="button" className={`${BUTTON} self-start`} onClick={reload} data-testid={`${testId}.retry`}>
          {t('subscription-login.retry')}
        </button>
      </>
    );
  if (state.kind === 'loading' && (state.found === null || part?.whole === false))
    return (
      <p aria-live="polite" data-testid={`${testId}.loading`}>
        {t('subscription-login.loading')}
      </p>
    );
  return null;
}
