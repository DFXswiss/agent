// The ticket parts of the existing row and card of a task (ADR-906 section 10; 06-web.md section 5.1a; work package
// WM-06): there is no row and no card of work management of its own - the row `TaskItem` and the board card
// `TaskBoardCard` show, while the hub has work management on, the parts a ticket shows beside the agent's status mark:
// the type icon, the priority icon, the status lozenge, the person's avatar with the name, the epic badge and the
// progress of the children. The key stands before the title (`TaskKey`). Off - or for a row of a hub that sends no work
// fields - the row shows exactly what it showed before (the status and urgency badges of ADR-107).
import type { ReactNode } from 'react';
import type { TaskRow } from '../../core/store/slices/tasks';
import { isUrgencyCode } from '../../core/work/codes';
import { statusLabel, typeLabel, type WorkRow } from '../../core/work/naming';
import { Avatar } from './Avatar';
import { EpicBadge } from './EpicBadge';
import { useOwnType, useWorkNames } from './hooks';
import { Lozenge } from './Lozenge';
import { Progress } from './Progress';
import { PriorityIcon, TypeIcon } from './TypeIcon';
import { useI18n } from '../i18n';
import '../../core/i18n/lazy/tickets';

/** The type icon of a row, for this reader. */
export function RowTypeIcon({ row, testId }: { readonly row: WorkRow; readonly testId: string }) {
  const names = useWorkNames(row.org_id);
  const own = useOwnType(row.org_id, row.issue_type === 'custom' ? (row.type_id ?? null) : null);
  return <TypeIcon type={typeLabel(row, own, names)} testId={testId} />;
}

/** The status lozenge of a row, for this reader. */
export function RowLozenge({ row, testId }: { readonly row: WorkRow; readonly testId: string }) {
  const names = useWorkNames(row.org_id);
  return <Lozenge status={statusLabel(row, names)} testId={testId} />;
}

/**
 * The ticket parts of a row (module comment), each with its test ID below `testId`. `status`: the lozenge (a card of
 * the start page shows its one state itself and leaves it out); `person`: the shown name of the task's person, null
 * for nobody.
 */
export function TicketParts({
  row,
  person,
  status = true,
  testId,
  children,
}: {
  readonly row: TaskRow;
  readonly person: string | null;
  readonly status?: boolean;
  readonly testId: string;
  /** Further facts of the row that stand in the same line (the topic). */
  readonly children?: ReactNode;
}) {
  const { t } = useI18n();
  const work = row as WorkRow;
  const urgency = isUrgencyCode(row.urgency) ? row.urgency : 'normal';
  return (
    <span className="contents" data-testid={testId}>
      <RowTypeIcon row={work} testId={`${testId}.type`} />
      <PriorityIcon urgency={urgency} testId={`${testId}.priority`} />
      {status && <RowLozenge row={work} testId={`${testId}.status`} />}
      {person !== null && row.assignee_id != null && (
        <span
          className="inline-flex min-w-0 items-center gap-1 text-xs text-theme-text-body"
          data-testid={`${testId}.person`}
          data-person={row.assignee_id}
        >
          <Avatar userId={row.assignee_id} name={person} testId={`${testId}.avatar`} />
          <span className="min-w-0 [overflow-wrap:anywhere]">{t('tickets.row.person', { name: person })}</span>
        </span>
      )}
      {children}
      <EpicBadge row={work} testId={`${testId}.epic`} />
      <Progress task={row.task_id} testId={`${testId}.progress`} />
    </span>
  );
}
