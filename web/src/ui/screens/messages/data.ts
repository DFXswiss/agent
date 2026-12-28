// What the screens of the direct messages read (ADR-1050): the conversations of an organization and the pages of one
// conversation, read from the hub when the screen opens, when the live frame `direct_message` names the organization or
// the conversation (`core/store/slices/direct.ts`) and after every reconnect (`useLiveReload`). The answers live in the
// screen's state only, so a screen shows what the hub holds now (CONTRIBUTING.md "The frontend shows what the database
// holds"): the number of conversations is the hub's `total`, never the length of a loaded list.
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  type Conversation,
  type Conversations,
  CONVERSATIONS_MAX,
  type DirectMessage,
  loadConversations,
  loadThread,
  PAGE,
  type Thread,
} from '../../../core/direct/messages';
import { appendRows } from '../../../core/org/pages';
import { conversationKey } from '../../../core/store/slices/direct';
import { sendErrorCode } from '../../../core/tasks/send';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

export type Load<T> =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly code: string }
  | { readonly status: 'ready'; readonly data: T };

const LOADING = { status: 'loading' } as const;

/** How `usePaged` reads the items of a page the hub pages and puts the loaded items back into it. */
interface Pages<P, T> {
  readonly items: (page: P) => readonly T[];
  readonly withItems: (page: P, items: readonly T[], nextBefore: string | null) => P;
  /** The identity of an item: an item an older page repeats is shown once. */
  readonly id: (item: T) => string;
}

/** What a paged read gives a screen: the loaded pages, `more` for the next older page and whether it is read. */
export interface PagedLoad<P> {
  readonly load: Load<P>;
  readonly reload: () => void;
  readonly more: () => void;
  readonly busy: boolean;
  /** The error code of the last further page that failed (the error catalog's key), null otherwise. */
  readonly moreError: string | null;
}

/** The page `before` names, null for the newest one. */
type ReadPage<P> = (before: string | null) => Promise<P>;

/** What a read answered: the loaded pages as one, how many they are, and the failure of a further one. */
interface Answered<P> {
  readonly read: ReadPage<P>;
  readonly load: Load<P>;
  readonly pages: number;
  readonly moreError: string | null;
}

/** `older` below what `view` holds; the hub's figures stay those of `view`, whose first page is the newest. */
function withOlder<P extends { readonly nextBefore: string | null }, T>(pages: Pages<P, T>, view: P, older: P): P {
  return pages.withItems(view, appendRows(pages.items(view), pages.items(older), pages.id), older.nextBefore);
}

/**
 * Reads the newest page with `read` (a new function reads afresh; null: not yet) and with `more` the next older one
 * into the view, one at a time. Whenever `signal` moves, on `reload` and after every reconnect of the live channel it
 * reads as many pages again as are loaded, one after the other, and shows them at once: what the reader scrolled to
 * stays, as the hub holds it now. A newer read replaces an older one that has not answered yet, and an older page that
 * answers after a new read of the list is dropped (the new read has its own end).
 *
 * An answer is bound to the read it answers, as `usePagedList` (`../members/usePagedList.ts`) binds its rows: a new
 * `read` (another organization or conversation) shows `loading` and nothing of the previous answer until its own answer
 * is there. A failed newest page is the failure of the list. A failed older page keeps the pages above it, so a new
 * message is never held back, and says so (`moreError`) until the next try or the next read of the list.
 */
function usePaged<P extends { readonly nextBefore: string | null }, T>(
  read: ReadPage<P> | null,
  signal: number,
  pages: Pages<P, T>,
): PagedLoad<P> {
  const { app } = useAppEnv();
  const [answered, setAnswered] = useState<Answered<P> | null>(null);
  // the newest answer, for the reads that end after the render that started them
  const newest = useRef<Answered<P> | null>(null);
  const show = useCallback((next: Answered<P>) => {
    newest.current = next;
    setAnswered(next);
  }, []);
  const [busy, setBusy] = useState(false);
  const [round, setRound] = useState(0);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useEffect(() => {
    if (read === null) return;
    let current = true;
    // asked before every page: one that `more` read meanwhile counts too
    const loaded = () => (newest.current?.read === read ? newest.current.pages : 1);
    const readLoaded = async (): Promise<Answered<P>> => {
      let view = await read(null);
      let count = 1;
      let moreError: string | null = null;
      while (current && moreError === null && view.nextBefore !== null && count < loaded()) {
        try {
          view = withOlder(pages, view, await read(view.nextBefore));
          count += 1;
        } catch (error) {
          moreError = sendErrorCode(error);
        }
      }
      return { read, load: { status: 'ready', data: view }, pages: count, moreError };
    };
    readLoaded().then(
      (next) => {
        if (current) show(next);
      },
      (error: unknown) => {
        // the number of pages stays, so "Try again" reads all of them
        if (current)
          show({ read, load: { status: 'error', code: sendErrorCode(error) }, pages: loaded(), moreError: null });
      },
    );
    return () => {
      current = false;
    };
  }, [read, signal, round, pages, show]);
  useLiveReload(app.store, reload);
  const more = () => {
    const held = newest.current;
    if (busy || held === null || held.read !== read || held.load.status !== 'ready') return;
    const view = held.load.data;
    if (view.nextBefore === null) return;
    const asked = { ...held, moreError: null };
    const settle = (change: Partial<Answered<P>>) => {
      if (newest.current === asked) show({ ...asked, ...change });
    };
    setBusy(true);
    show(asked);
    held
      .read(view.nextBefore)
      .then((older) =>
        settle({ load: { status: 'ready', data: withOlder(pages, view, older) }, pages: held.pages + 1 }),
      )
      .catch((error: unknown) => settle({ moreError: sendErrorCode(error) }))
      .finally(() => setBusy(false));
  };
  const mine = answered !== null && answered.read === read ? answered : null;
  return { load: mine?.load ?? LOADING, reload, more, busy, moreError: mine?.moreError ?? null };
}

const CONVERSATION_PAGES: Pages<Conversations, Conversation> = {
  items: (page) => page.conversations,
  // the hub's figures (`unread`, `total`) are those of the newest page
  withItems: (page, conversations, nextBefore) => ({
    ...page,
    conversations,
    nextBefore,
    complete: nextBefore === null,
  }),
  id: (conversation) => conversation.with,
};

const THREAD_PAGES: Pages<Thread, DirectMessage> = {
  items: (page) => page.messages,
  withItems: (page, messages, nextBefore) => ({ ...page, messages, nextBefore }),
  id: (message) => message.id,
};

/**
 * The signed-in person's conversations in `org` (newest first, the hub's counts): the landing page reads the newest
 * `OVERVIEW_LIMIT`; the full list (`all`) reads pages of `CONVERSATIONS_MAX`, and `more` reads the next
 * one. `conversations` are the loaded ones; `total` is the hub's count of all of them.
 */
export function useConversations(org: string, all = false): PagedLoad<Conversations> {
  const { app } = useAppEnv();
  const signal = useStore((state) => state.direct.orgs[org] ?? 0, app.store);
  const limit = all ? CONVERSATIONS_MAX : OVERVIEW_LIMIT;
  const read = useCallback(
    (before: string | null) => loadConversations(app.tasks, org, limit, before),
    [app, org, limit],
  );
  return usePaged(read, signal, CONVERSATION_PAGES);
}

/** Loaded messages of one conversation, newest first, whether the hub has older ones, and the hub's counts of the
 *  newest page (`total`, `unread`). */
export type ThreadView = Thread;

/**
 * The newest page of the conversation with `other` (once the verified log is there: `ready`), and `more` to read the
 * next older page into the view; a new frame or a reconnect reads every loaded page again. A page holds `limit`
 * messages: the landing page reads no more than it shows.
 */
export function useThread(org: string, other: string, ready: boolean, limit = PAGE): PagedLoad<ThreadView> {
  const { app } = useAppEnv();
  const signal = useStore((state) => state.direct.pulses[conversationKey(org, other)] ?? 0, app.store);
  const read = useCallback(
    (before: string | null) => loadThread(app.tasks, org, other, before, limit),
    [app, org, other, limit],
  );
  return usePaged(ready ? read : null, signal, THREAD_PAGES);
}
