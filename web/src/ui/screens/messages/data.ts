// What the screens of the direct messages read (ADR-1050): the conversations of an organization and the pages of one
// conversation, read from the hub when the screen opens, when the live frame `direct_message` names the organization or
// the conversation (`core/store/slices/direct.ts`) and after every reconnect (`useLiveReload`). The answers live in the
// screen's state only, so a screen shows what the hub holds now (CONTRIBUTING.md "The frontend shows what the database
// holds"): the number of conversations is the hub's `total`, never the length of a loaded list.
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  type Conversations,
  CONVERSATIONS_MAX,
  loadConversations,
  loadThread,
  PAGE,
  type Thread,
} from '../../../core/direct/messages';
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

/**
 * Reads with `read` (a new function reads again; null: not yet), again whenever `signal` moves, on `again` and after
 * every reconnect of the live channel; a newer read replaces an older one that has not answered yet. An answer is
 * bound to the read it answers, as `usePagedList` (`../members/usePagedList.ts`) binds its rows: a new `read` (another
 * organization or conversation) shows `loading` and nothing of the previous answer until its own answer is there; a
 * new answer of the same read (a frame, a reconnect) replaces the shown one without a loading state in between.
 */
function useRead<T>(read: (() => Promise<T>) | null, signal: number): [Load<T>, () => void] {
  const { app } = useAppEnv();
  const [answered, setAnswered] = useState<{ readonly read: () => Promise<T>; readonly load: Load<T> } | null>(null);
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  useEffect(() => {
    if (read === null) return;
    let current = true;
    read().then(
      (data) => {
        if (current) setAnswered({ read, load: { status: 'ready', data } });
      },
      (error: unknown) => {
        if (current) setAnswered({ read, load: { status: 'error', code: sendErrorCode(error) } });
      },
    );
    return () => {
      current = false;
    };
  }, [read, signal, round]);
  useLiveReload(app.store, again);
  return [answered !== null && answered.read === read ? answered.load : LOADING, again];
}

/** How `usePaged` reads the items of a page the hub pages and puts the loaded items back into it. */
interface Pages<P, T> {
  /** The next older page after `before`. */
  readonly page: (before: string) => Promise<P>;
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
  /** The error code of the last "Load more" that failed (the error catalog's key), null otherwise. */
  readonly moreError: string | null;
}

/**
 * The newest page (`load`) and `more` to read the next older page into the view, one at a time; older pages belong to
 * the newest page they were read after, so a new read of it starts again from there. A failed older page keeps the
 * view and says so (`moreError`, as the paged lists of `usePagedList` keep their `code`) until the next "Load more"
 * or a new read of the newest page.
 */
function usePaged<P extends { readonly nextBefore: string | null }, T>(
  load: Load<P>,
  reload: () => void,
  pages: Pages<P, T>,
): PagedLoad<P> {
  const [older, setOlder] = useState<{ readonly base: P; readonly view: P } | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<{ readonly base: P; readonly code: string } | null>(null);
  const base = load.status === 'ready' ? load.data : null;
  const view = older !== null && older.base === base ? older.view : base;
  const more = () => {
    if (base === null || view === null || view.nextBefore === null || busy) return;
    setBusy(true);
    setFailed(null);
    pages
      .page(view.nextBefore)
      .then((next) => {
        const loaded = pages.items(view);
        const known = new Set(loaded.map(pages.id));
        const items = [...loaded, ...pages.items(next).filter((item) => !known.has(pages.id(item)))];
        setOlder({ base, view: pages.withItems(view, items, next.nextBefore) });
      })
      .catch((error: unknown) => setFailed({ base, code: sendErrorCode(error) }))
      .finally(() => setBusy(false));
  };
  const shown = useMemo((): Load<P> => (view === null ? load : { status: 'ready', data: view }), [load, view]);
  const moreError = failed !== null && failed.base === base ? failed.code : null;
  return { load: shown, reload, more, busy, moreError };
}

/**
 * The signed-in person's conversations in `org` (newest first, the hub's counts): the landing page reads the newest
 * `OVERVIEW_LIMIT`; the full list (`all`) reads pages of `CONVERSATIONS_MAX`, and `more` reads the next one ("Load
 * more"). `conversations` are the loaded ones; `total` is the hub's count of all of them.
 */
export function useConversations(org: string, all = false): PagedLoad<Conversations> {
  const { app } = useAppEnv();
  const signal = useStore((state) => state.direct.orgs[org] ?? 0, app.store);
  const limit = all ? CONVERSATIONS_MAX : OVERVIEW_LIMIT;
  const read = useCallback(() => loadConversations(app.tasks, org, limit), [app, org, limit]);
  const [load, reload] = useRead(read, signal);
  return usePaged(load, reload, {
    page: (before) => loadConversations(app.tasks, org, limit, before),
    items: (page) => page.conversations,
    // the hub's figures (`unread`, `total`) are those of the newest page
    withItems: (page, conversations, nextBefore) => ({
      ...page,
      conversations,
      nextBefore,
      complete: nextBefore === null,
    }),
    id: (conversation) => conversation.with,
  });
}

/** Loaded messages of one conversation, newest first, whether the hub has older ones, and the hub's counts of the
 *  newest page (`total`, `unread`). */
export type ThreadView = Thread;

/**
 * The newest page of the conversation with `other` (once the verified log is there: `ready`), and `more` to read the
 * next older page into the view; a new frame or a reconnect reads the newest page again and drops older pages. A page
 * holds `limit` messages: the landing page reads no more than it shows.
 */
export function useThread(org: string, other: string, ready: boolean, limit = PAGE): PagedLoad<ThreadView> {
  const { app } = useAppEnv();
  const signal = useStore((state) => state.direct.pulses[conversationKey(org, other)] ?? 0, app.store);
  const read = useCallback(() => loadThread(app.tasks, org, other, null, limit), [app, org, other, limit]);
  const [load, reload] = useRead(ready ? read : null, signal);
  return usePaged(load, reload, {
    page: (before) => loadThread(app.tasks, org, other, before, limit),
    items: (page) => page.messages,
    withItems: (page, messages, nextBefore) => ({ ...page, messages, nextBefore }),
    id: (message) => message.id,
  });
}
