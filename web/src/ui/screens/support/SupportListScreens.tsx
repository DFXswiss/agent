// The list pages of a released task (ADR-096 section 4; calm pages C3), behind "Show all" of a row of its conversation
// (`SupportScreen.tsx`), which shows the first ten entries:
// - `/support/:org/:wg/:task/sessions/:session/files?from=…&to=…`: the file changes of one run of a session;
// - `/support/:org/:wg/:task/operations/:operation/result`: what an operation answered with.
// They are the lists of the task page (`FilesPage`, `ResultPage`) at an address of their own: a support person has no
// page of the organization and no key of it, so the events are read as in the conversation, with the person's own keys
// (`supportReader`, `pullSupport`) and only while the workgroup is released to them.
import type { ReactNode } from 'react';
import { Link, useParams } from 'react-router-dom';
import type { AppSession } from '../../../core/account/session';
import { OPERATION_KINDS } from '../../../core/operations/load';
import { refuse } from '../../../core/org/batch';
import type { OperationRow } from '../../../core/store/slices/operations';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { accessOf, openOrg, pullSupport, supportReader } from '../../../core/support/area';
import { isSupportPerson } from '../../../core/support/names';
import { TITLE_KIND } from '../../../core/tasks/directory';
import type { TasksContext } from '../../../core/tasks/pull';
import { loadTask } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { supportPages } from '../../task-pages';
import { FilesPage } from '../task/FilesScreen';
import { ResultPage } from '../task/ResultScreen';
import { Frame, LINK, NotReady, usePolled } from './SupportScreen';
import '../../../core/i18n/lazy/watching';

/** The task of the address once the release is checked, and again with every poll; `children` get its address. */
function ReleasedTask({ children }: { readonly children: (row: TaskRow, pages: string) => ReactNode }) {
  const { org, wg, task } = useParams() as { readonly org: string; readonly wg: string; readonly task: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const person = useStore(isSupportPerson, app.store);
  const row = useStore((state) => state.tasks.tasks[task] ?? null, app.store);
  const pages = supportPages(org, wg, task);
  const view = usePolled(async () => {
    if (!person) return;
    await openOrg(app.tasks, org);
    if (accessOf(app.store.getState(), org, wg) === null) refuse('not_found');
    const found = await loadTask(app.tasks, task);
    // the address names the workgroup the release was checked for: a task of another one is not shown below it
    if (found.org_id !== org || found.wg_id !== wg) refuse('not_found');
    await pullSupport(app.tasks, org, wg, { kinds: [TITLE_KIND], task });
  }, [app, org, wg, task, person]);
  if (person && view === 'ready' && row !== null) return <>{children(row, pages)}</>;
  return (
    <Frame>
      <Link className={LINK} to={pages} data-testid="support.list.back">
        {t('watching.page.back')}
      </Link>
      {view !== 'ready' && <NotReady view={view} />}
    </Frame>
  );
}

const reader = (app: AppSession) => supportReader(app.tasks);

const pull = (context: TasksContext, { org_id: org, wg_id: wg, operation_id: ref }: OperationRow) =>
  pullSupport(context, org, wg, { kinds: OPERATION_KINDS, ref });

export function SupportFilesScreen() {
  const { session = '' } = useParams();
  return (
    <ReleasedTask>
      {(row, pages) => (
        <FilesPage key={`${row.task_id} ${session}`} row={row} session={session} back={pages} reader={reader} />
      )}
    </ReleasedTask>
  );
}

export function SupportResultScreen() {
  const { operation = '' } = useParams();
  return (
    <ReleasedTask>
      {(row, pages) => (
        <ResultPage
          key={`${row.task_id} ${operation}`}
          row={row}
          operation={operation}
          pages={pages}
          back={pages}
          pull={pull}
        />
      )}
    </ReleasedTask>
  );
}
