// The tab "Details" in two columns (ADR-906 section 10, "The task page keeps its tabs; its tab Details gets two columns
// on a wide screen"; work package WM-08), shown only while the hub has work management on - off, the tab is exactly
// what it was (invariant 11). From 1100 px of content (the page's size container, the DFX Work design) the content
// stands on the left - the card "About this task" with the task's description, its children and their progress
// (`TaskChildren`), its custom fields and links and the ticket form ("Edit"), then its activity (the summary, without
// what the column says already) - and the detail column on the right: the status button with the agent's state beside
// it, the fields (`DetailColumn`), then the cards "Agent" and "Labels" and the ways to the task's other places. On a
// phone one column, in the order a person reads it: the status first, then the content, then the details. No part is
// shown twice, and no part of the base is left out.
import type { ReactNode } from 'react';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import type { Directory } from '../../../../core/tasks/directory';
import type { WorkRow } from '../../../../core/work/naming';
import { useI18n } from '../../../i18n';
import { DetailColumn } from './DetailColumn';
import { StatusButton } from './StatusButton';
import { TaskChildren } from './TaskChildren';
import { COLUMNS } from '../look';
import '../../../../core/i18n/lazy/work';

export function WorkDetails({
  row,
  writer,
  directory,
  agent,
  fields,
  summary,
  rest,
}: {
  readonly row: TaskRow;
  readonly writer: boolean;
  readonly directory: Directory;
  /** The agent's state, beside the status. */
  readonly agent: ReactNode;
  /** The fields panel in its content form, with the children after the description (`after`). */
  readonly fields: (after: ReactNode) => ReactNode;
  /** The activity of the task (the summary), below the content. */
  readonly summary: ReactNode;
  /** The rest of the detail column: the cards "Agent" and "Labels", the way to the pull requests, the milestones. */
  readonly rest: ReactNode;
}) {
  const { t } = useI18n();
  const work = row as WorkRow;
  return (
    <div
      // the second row takes what the content is higher than the status: the details stand right below the status
      className={`${COLUMNS} [@container_(min-width:1100px)]:grid-rows-[auto_1fr]`}
      data-testid="task.details"
      data-writer={writer}
      data-layout="columns"
    >
      <section
        className="flex min-w-0 flex-col gap-2 rounded-xl border border-gray-200 bg-white p-4 [@container_(min-width:1100px)]:col-start-2 [@container_(min-width:1100px)]:row-start-1"
        aria-label={t('work.page.status.label')}
        data-testid="task.details.status"
      >
        <StatusButton
          row={work}
          writer={writer}
          beside={
            <span className="flex min-w-0 items-center gap-1 text-sm text-theme-text-muted">
              <span className="sr-only">{`${t('work.page.status.agent')}:`}</span>
              {agent}
            </span>
          }
        />
      </section>
      <div
        className="flex min-w-0 flex-col gap-6 [@container_(min-width:1100px)]:col-start-1 [@container_(min-width:1100px)]:row-span-2 [@container_(min-width:1100px)]:row-start-1"
        aria-label={t('work.page.content')}
        role="group"
        data-testid="task.details.content"
      >
        {fields(<TaskChildren row={work} writer={writer} directory={directory} />)}
        {summary}
      </div>
      <div
        className="flex min-w-0 flex-col gap-6 [@container_(min-width:1100px)]:col-start-2 [@container_(min-width:1100px)]:row-start-2"
        data-testid="task.details.side"
      >
        <DetailColumn row={row} writer={writer} directory={directory} />
        {rest}
      </div>
    </div>
  );
}
