// What the screens of the direct messages read (ADR-1050): the conversations of an organization and the pages of one
// conversation, read from the hub when the screen opens, when the live frame `direct_message` names the organization or
// the conversation (`core/store/slices/direct.ts`) and after every reconnect (`useLiveReload`). The answers live in the
// screen's state only, so a screen shows what the hub holds now (CONTRIBUTING.md "The frontend shows what the database
// holds").
import { useCallback, useEffect, useState } from 'react';
import { type Conversations, type DirectMessage, loadConversations, loadThread } from '../../../core/direct/messages';
import { conversationKey } from '../../../core/store/slices/direct';
import { sendErrorCode } from '../../../core/tasks/send';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** The conversations of a page: the hub's list is read at most this long (the full list's sub-page shows them all). */
export const CONVERSATIONS = 100;

export type Load<T> =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly code: string }
  | { readonly status: 'ready'; readonly data: T };

/**
 * Reads with `read` (a new function reads again; null: not yet), again whenever `signal` moves, on `again` and after
 * every reconnect of the live channel; a newer read replaces an older one that has not answered yet.
 */
function useRead<T>(read: (() => Promise<T>) | null, signal: number): [Load<T>, () => void] {
  const { app } = useAppEnv();
  const [load, setLoad] = useState<Load<T>>({ status: 'loading' });
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  useEffect(() => {
    if (read === null) return;
    let current = true;
    read().then(
      (data) => {
        if (current) setLoad({ status: 'ready', data });
      },
      (error: unknown) => {
        if (current) setLoad({ status: 'error', code: sendErrorCode(error) });
      },
    );
    return () => {
      current = false;
    };
  }, [read, signal, round]);
  useLiveReload(app.store, again);
  return [load, again];
}

/** The conversations of the signed-in person in `org` (newest first, the hub's unread counts). */
export function useConversations(org: string): [Load<Conversations>, () => void] {
  const { app } = useAppEnv();
  const signal = useStore((state) => state.direct.orgs[org] ?? 0, app.store);
  const read = useCallback(() => loadConversations(app.tasks, org, CONVERSATIONS), [app, org]);
  return useRead(read, signal);
}

/** Loaded messages of one conversation, newest first, and whether the hub has older ones. */
export interface ThreadView {
  readonly unread: number;
  readonly messages: readonly DirectMessage[];
  readonly nextBefore: string | null;
}

/**
 * The newest page of the conversation with `other` (once the verified log is there: `ready`), and `more` to read the
 * next older page into the view; a new frame or a reconnect reads the newest page again and drops older pages.
 */
export function useThread(
  org: string,
  other: string,
  ready: boolean,
): { readonly load: Load<ThreadView>; readonly reload: () => void; readonly more: () => void; readonly busy: boolean } {
  const { app } = useAppEnv();
  const signal = useStore((state) => state.direct.pulses[conversationKey(org, other)] ?? 0, app.store);
  const read = useCallback(() => loadThread(app.tasks, org, other), [app, org, other]);
  const [load, reload] = useRead(ready ? read : null, signal);
  const [older, setOlder] = useState<{ readonly base: ThreadView; readonly view: ThreadView } | null>(null);
  const [busy, setBusy] = useState(false);
  const base = load.status === 'ready' ? load.data : null;
  // older pages belong to the newest page they were read after; a new read of it starts again from there
  const view = older !== null && older.base === base ? older.view : base;
  const more = () => {
    if (base === null || view === null || view.nextBefore === null || busy) return;
    setBusy(true);
    loadThread(app.tasks, org, other, view.nextBefore)
      .then((page) => {
        const known = new Set(view.messages.map((message) => message.id));
        const messages = [...view.messages, ...page.messages.filter((message) => !known.has(message.id))];
        setOlder({ base, view: { unread: view.unread, messages, nextBefore: page.nextBefore } });
      })
      .catch(() => undefined)
      .finally(() => setBusy(false));
  };
  const shown: Load<ThreadView> = view === null ? load : { status: 'ready', data: view };
  return { load: shown, reload, more, busy };
}
