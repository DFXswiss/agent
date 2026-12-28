// The user's mailboxes read page by page, for the settings section "Mailboxes" (its first ten) and its list page: the
// rows with what their cards need, and `reload` after a change, which keeps the cards while the list is read again, so
// an open dialog and its outcome stay visible.
import { useCallback, useMemo, useState } from 'react';
import { loadMailboxPage, type Mailbox } from '../../../../core/credentials/mailboxes';
import { usePagedList } from '../../../screens/members/usePagedList';
import { useAppEnv } from '../../../shell/context';
import type { MailboxRow } from './MailboxCard';
import type { Known } from './MailboxForm';

const keyOf = (mailbox: Mailbox): string => mailbox.id;

export function useMailboxes(limit: number) {
  const { app } = useAppEnv();
  const [turn, setTurn] = useState(0);
  const read = useCallback((before: string | null) => loadMailboxPage(app.tasks, before, limit), [app, limit]);
  const list = usePagedList(read, keyOf, turn);
  const reload = useCallback(() => setTurn((value) => value + 1), []);
  const { rows, more } = list;
  const known = useMemo((): Known => ({ items: rows ?? [], whole: rows !== null && !more }), [rows, more]);
  const items = useMemo(
    () => known.items.map((mailbox): MailboxRow => ({ mailbox, known, onChanged: reload })),
    [known, reload],
  );
  return { list, known, items, reload };
}
