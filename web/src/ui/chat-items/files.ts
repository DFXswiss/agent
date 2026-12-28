// The list of a run of file changes in the chat, for both of its looks (`file-group.tsx` here and in `claude-items/`):
// the newest ten files, the newest first, and the address of the list page of the whole run
// (`screens/task/FilesScreen.tsx`, for support `screens/support/SupportListScreens.tsx`).
import { useContext } from 'react';
import { filesPath } from '../../core/chat/session-files';
import type { TimelineItem } from '../../core/chat/timeline';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { TaskPages } from '../task-pages';

export const newestFiles = (files: readonly TimelineItem[]): readonly TimelineItem[] =>
  files.slice(-OVERVIEW_LIMIT).reverse();

export const fileKey = (file: TimelineItem): string => file.key;

/** The list page of the run `files`; null where all of them are shown. A row of the chat only: the conversation names
 *  the pages of its reader, the files name their session (a `session.file` event without one is refused). The run is in
 *  the order of time, which need not be the order of the events: its bounds are the lowest and the highest `scope_seq`. */
export function useFilesPage(files: readonly TimelineItem[]): string | null {
  const pages = useContext(TaskPages);
  if (files.length <= OVERVIEW_LIMIT) return null;
  // no spread into `Math.min`: a run may hold more files than a call takes arguments
  const from = files.reduce((lowest, { seq }) => Math.min(lowest, seq), files[0]!.seq);
  const to = files.reduce((highest, { seq }) => Math.max(highest, seq), files[0]!.seq);
  return filesPath(pages!, files[0]!.sessionId!, from, to);
}
