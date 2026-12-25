// What the lists of "Manage subscriptions" share - the user's own subscriptions (`SubscriptionManager.tsx`) and those of
// an organization (`OrgManager.tsx`): the list read when shown and again after every change (the rows stay while it is
// read, so an open dialog and its outcome stay visible), one row (`SubscriptionCard`), and "Loading" or the failure with
// "Try again".
import { useCallback, useEffect, useState } from 'react';
import type { Subscription } from '../../core/credentials/subscriptions';
import { requestErrorCode } from '../../core/requests/client';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { useRefusal } from './refusal';
import { SubscriptionCard } from './SubscriptionCard';
import '../../core/i18n/lazy/subscription-login';

export type Loaded<T> =
  | { readonly kind: 'loading'; readonly found: T | null }
  | { readonly kind: 'ready'; readonly found: T }
  | { readonly kind: 'error'; readonly code: string };

/** What `load` (a stable function) reads, when shown and again on `reload`; the found one stays while it is read
 *  again. */
export function useLoaded<T>(load: () => Promise<T>): { readonly state: Loaded<T>; readonly reload: () => void } {
  const [state, setState] = useState<Loaded<T>>({ kind: 'loading', found: null });
  const reload = useCallback(
    () => setState((current) => ({ kind: 'loading', found: current.kind === 'error' ? null : current.found })),
    [],
  );
  useEffect(() => {
    if (state.kind !== 'loading') return;
    // a list that arrives after the manager is gone (or after a newer reload) sets nothing
    let current = true;
    load().then(
      (found) => current && setState({ kind: 'ready', found }),
      (error: unknown) => current && setState({ kind: 'error', code: requestErrorCode(error) }),
    );
    return () => {
      current = false;
    };
  }, [load, state]);
  return { state, reload };
}

export const foundOf = <T,>(state: Loaded<T>): T | null => (state.kind === 'error' ? null : state.found);

/** One subscription of a list with what its row needs to read the lists again. */
export interface Managed {
  readonly item: Subscription;
  readonly onChanged: () => void;
  /** After a move, which changes the own list and an organization's. */
  readonly onMoved: () => void;
}

export const managedKey = (entry: Managed): string => entry.item.id;
export const sameManaged = (a: Managed, b: Managed): boolean =>
  a.item === b.item && a.onChanged === b.onChanged && a.onMoved === b.onMoved;

export function ManagedRow({ item }: RowProps<Managed>) {
  return <SubscriptionCard item={item.item} onChanged={item.onChanged} onMoved={item.onMoved} />;
}

/** The text a search of a full list matches. */
export const managedText = (entry: Managed): string =>
  [entry.item.name, entry.item.email, entry.item.note, entry.item.mailbox].filter((part) => part !== null).join(' ');

/** A row of the landing page: from `md` its controls (full touch targets) give it its height, so it needs little
 *  space of its own above and below them and ten rows fit the height of a calm page. */
const COMPACT = { className: 'md:py-1' } as const;
export const compactRow = () => COMPACT;

/** While the list is not there: "Loading", or the failure with "Try again". */
export function LoadState<T>({
  state,
  reload,
  testId = 'submanage',
}: {
  readonly state: Loaded<T>;
  readonly reload: () => void;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  const refusal = useRefusal();
  if (state.kind === 'error')
    return (
      <>
        <p role="alert" data-testid={`${testId}.failed`} data-code={state.code}>
          {t('subscription-login.load-failed', { reason: refusal(state.code) })}
        </p>
        <button type="button" className={`${BUTTON} self-start`} onClick={reload} data-testid={`${testId}.retry`}>
          {t('subscription-login.retry')}
        </button>
      </>
    );
  if (state.kind === 'loading' && state.found === null)
    return (
      <p aria-live="polite" data-testid={`${testId}.loading`}>
        {t('subscription-login.loading')}
      </p>
    );
  return null;
}
