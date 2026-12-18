// The tab "Details" in two columns (ADR-906 section 10, "The task page keeps its tabs; its tab Details gets two columns
// on a wide screen"; work package WM-08), shown only while the hub has work management on - off, the tab is exactly
// what it was (invariant 11). From 1100 px of content (the page's size container, the DFX Work design) the content
// stands on the left - the card "About this task" with the task's description, its children and their progress
// (`TaskChildren`), its custom fields and links and the ticket form ("Edit"), then its activity (the summary, without
// what the column says already) - and the detail column on the right: the card "Details" with the status button as its
// first item and the fields (`DetailColumn`; the agent's state is the card "Agent"), then the cards "Agent" and
// "Labels" and the milestones. On a phone one column: the content, then the details, as the DFX Work design stacks
// them. No part is shown twice, and no part of the base is left out.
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
  fields,
  summary,
  rest,
}: {
  readonly row: TaskRow;
  readonly writer: boolean;
  readonly directory: Directory;
  /** The fields panel in its content form, with the children after the description (`after`). */
  readonly fields: (after: ReactNode) => ReactNode;
  /** The activity of the task (the summary), below the content. */
  readonly summary: ReactNode;
  /** The rest of the detail column: the cards "Agent" and "Labels", the milestones. */
  readonly rest: ReactNode;
}) {
  const { t } = useI18n();
  const work = row as WorkRow;
  return (
    <div className={COLUMNS} data-testid="task.details" data-writer={writer} data-layout="columns">
      <div
        className="flex min-w-0 flex-col gap-6"
        aria-label={t('work.page.content')}
        role="group"
        data-testid="task.details.content"
      >
        {fields(<TaskChildren row={work} writer={writer} directory={directory} />)}
        {summary}
      </div>
      <div className="flex min-w-0 flex-col gap-6" data-testid="task.details.side">
        {/* the status button is the first item of the detail column: no card of its own */}
        <DetailColumn
          row={row}
          writer={writer}
          directory={directory}
          status={<StatusButton row={work} writer={writer} />}
        />
        {rest}
      </div>
    </div>
  );
}
