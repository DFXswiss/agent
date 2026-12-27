// The list of a run of file changes in the chat, for both of its looks (`file-group.tsx` here and in `claude-items/`):
// the newest ten files, the newest first, and the address of the list page of the whole run
// (`screens/task/FilesScreen.tsx`).
import { useParams } from 'react-router-dom';
import { filesPath } from '../../core/chat/session-files';
import type { TimelineItem } from '../../core/chat/timeline';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { useTaskOrg } from '../task-org';

export const newestFiles = (files: readonly TimelineItem[]): readonly TimelineItem[] =>
  files.slice(-OVERVIEW_LIMIT).reverse();

export const fileKey = (file: TimelineItem): string => file.key;

/** The list page of the run `files`; null where all of them are shown, and in the support's view of a task, whose
 *  person has no pages of the organization (`/support/…` names no session the store knows). */
export function useFilesPage(files: readonly TimelineItem[]): string | null {
  const { app } = useAppEnv();
  const { org: fromAddress } = useParams();
  const org = useTaskOrg(fromAddress);
  const session = files[0]!.sessionId;
  const task = useStore(
    (state) => (session === null ? undefined : state.tasks.sessions[session]?.row.task_id),
    app.store,
  );
  if (files.length <= OVERVIEW_LIMIT || session === null || org === undefined || task === undefined) return null;
  return filesPath(org, task, session, files[0]!.seq, files.at(-1)!.seq);
}
