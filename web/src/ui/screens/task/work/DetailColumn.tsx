// The fields of a task while work management is on (ADR-906 section 10; work package WM-08), as the facts grid of the
// card "About this task" in the DFX Work design (the prototype's `pages/task.js`: Number, Workgroup, Person,
// Repository, Topic, Urgency, Ticket status, with no card "Details" of their own): one item per field - the key, the
// person, the GitHub organization and repository, the topic, the urgency, the ticket status (the status button), the
// type, the parent, the epic (an epic's colour) and who created the task. The fields stand in `DETAIL_SECTIONS`, one
// entry each, in their order: a later package adds its section there - watchers and time (WM-17), sprint and points (WM-21), the dates (WM-22), the offer of a rule (WM-15) -
// without changing this column. Every value is the hub's or the sealed field the store holds; the column computes no
// figure (invariant 7). Changes of the person, the urgency and the topic stay in the one ticket form ("Edit").
import type { ComponentType, ReactNode } from 'react';
import { Fragment, useMemo } from 'react';
import { selectMeta, EMPTY_META, taskAssignee, taskTopic, taskUrgency } from '../../../../core/tasks/tickets';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import type { Directory } from '../../../../core/tasks/directory';
import type { WorkRow } from '../../../../core/work/naming';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { knownPersonName, personName } from '../../../names/names';
import { useAppEnv } from '../../../shell/context';
import { Avatar } from '../../../work/Avatar';
import { PriorityIcon } from '../../../work/TypeIcon';
import { useOwner } from '../../tasks/hooks';
import { topicLabel, useTopics } from '../../tasks/tickets';
import { AutomationSection } from './AutomationField';
import { DatesSection } from './DatesField';
import { EpicField, KeyField, TypeField } from './fields';
import { ParentField } from './ParentField';
import { DetailItem } from './parts';
import { SprintSection } from './SprintField';
import { TimeSection } from './TimeField';
import { WatchersSection } from './WatchersField';
import '../../../../core/i18n/lazy/tickets';
import '../../../../core/i18n/lazy/work';

/** What every section of the column gets. */
export interface DetailSectionProps {
  readonly row: WorkRow;
  /** Whether the signed-in person may write the task. */
  readonly writer: boolean;
  readonly directory: Directory;
}

/** One section of the detail column (module comment). */
export interface DetailSection {
  readonly id: string;
  readonly Component: ComponentType<DetailSectionProps>;
}

function PersonSection({ row, directory }: DetailSectionProps) {
  const { t } = useI18n();
  const person = taskAssignee(row);
  return (
    <DetailItem label={t('tickets.field.person')} testId="task.detail.person">
      {person === null ? (
        <span className="text-theme-text-muted">{t('tickets.person.none')}</span>
      ) : (
        <>
          <Avatar userId={person} name={personName(t, directory, person)} testId="task.detail.person.avatar" />
          <span className="min-w-0 [overflow-wrap:anywhere]">{personName(t, directory, person)}</span>
        </>
      )}
    </DetailItem>
  );
}

function CreatorSection({ row, directory }: DetailSectionProps) {
  const { t } = useI18n();
  const owner = useOwner(row);
  return (
    <DetailItem label={t('task.details.created-by')} testId="task.detail.created-by">
      <span className="min-w-0 [overflow-wrap:anywhere]">
        {knownPersonName(t, directory, owner) ?? t('tasks.owner.unknown')}
      </span>
    </DetailItem>
  );
}

function UrgencySection({ row }: DetailSectionProps) {
  const { t } = useI18n();
  const urgency = taskUrgency(row);
  return (
    <DetailItem label={t('tickets.field.urgency')} testId="task.detail.urgency">
      <PriorityIcon urgency={urgency} testId="task.detail.urgency.icon" />
      <span>{t(`tickets.urgency.${urgency}`)}</span>
    </DetailItem>
  );
}

function TopicSection({ row }: DetailSectionProps) {
  const { t } = useI18n();
  const topics = useTopics(row.org_id);
  const topic = taskTopic(row);
  return (
    <DetailItem label={t('tickets.field.topic')} testId="task.detail.topic">
      <span className="min-w-0 [overflow-wrap:anywhere]">
        {topic === null ? t('tickets.topic.none') : topicLabel(t, topics, topic)}
      </span>
    </DetailItem>
  );
}

function GithubSection({ row }: DetailSectionProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const select = useMemo(() => selectMeta(row.wg_id, row.task_id), [row.wg_id, row.task_id]);
  const meta = useStore(select, app.store) ?? EMPTY_META;
  const none = t('tickets.panel.none');
  return (
    <>
      <DetailItem label={t('tickets.field.github-org')} testId="task.detail.github-org">
        <span className="min-w-0 [overflow-wrap:anywhere]">{meta.github_org || none}</span>
      </DetailItem>
      <DetailItem label={t('tickets.field.github-repo')} testId="task.detail.github-repo">
        <span className="min-w-0 [overflow-wrap:anywhere]">{meta.github_repo || none}</span>
      </DetailItem>
    </>
  );
}

const TypeSection = ({ row, writer }: DetailSectionProps) => <TypeField row={row} writer={writer} />;
const ParentSection = ({ row, writer }: DetailSectionProps) => <ParentField row={row} writer={writer} />;
const EpicSection = ({ row, writer }: DetailSectionProps) => <EpicField row={row} writer={writer} />;
const KeySection = ({ row }: DetailSectionProps) => <KeyField row={row} />;

/** The sections of the detail column in their order (module comment): a later package appends its own entry. The
 *  order is the prototype's facts of "About this task" - Number (the key), Person, Repository, Topic, Urgency - and
 *  then the fields of work management. */
export const DETAIL_SECTIONS: readonly DetailSection[] = [
  { id: 'key', Component: KeySection },
  { id: 'person', Component: PersonSection },
  { id: 'github', Component: GithubSection },
  { id: 'topic', Component: TopicSection },
  { id: 'urgency', Component: UrgencySection },
  { id: 'type', Component: TypeSection },
  { id: 'parent', Component: ParentSection },
  { id: 'epic', Component: EpicSection },
  { id: 'created-by', Component: CreatorSection },
  // WM-17 (ADR-906 section 9): who watches the task, and its estimates, logged time and work logs
  { id: 'watchers', Component: WatchersSection },
  { id: 'time', Component: TimeSection },
  // WM-22 (ADR-906 section 5): the start and the due date with the hub's overdue state
  { id: 'dates', Component: DatesSection },
  // WM-21 (ADR-906 section 4): the sprint and the story points
  { id: 'sprint', Component: SprintSection },
  // WM-15b (ADR-906 section 8): the offer of a rule to start an agent and the runs of the rules on the task
  { id: 'automation', Component: AutomationSection },
];

/** The facts grid of "About this task" (the prototype's `task-facts`): one fact below the other on a phone, two from
 *  `sm`, four in the wide left column. */
export const FACT_GRID =
  'grid min-w-0 grid-cols-1 gap-x-6 gap-y-4 sm:grid-cols-2 [@container_(min-width:1100px)]:grid-cols-4';

/** The fields of `row` as the facts of the card "About this task" (module comment): every section of
 *  `DETAIL_SECTIONS`, `lead` (the workgroup) after the first and the ticket status (`status`, the status button) after
 *  the urgency, as the prototype orders them. */
export function DetailColumn({
  row,
  writer,
  directory,
  status,
  lead,
}: DetailSectionProps & { readonly row: TaskRow; readonly status?: ReactNode; readonly lead?: ReactNode }) {
  const { t } = useI18n();
  return (
    <dl className={FACT_GRID} data-testid="task.detail">
      {DETAIL_SECTIONS.map(({ id, Component }) => (
        <Fragment key={id}>
          <Component row={row as WorkRow} writer={writer} directory={directory} />
          {id === 'key' && lead}
          {id === 'urgency' && status !== undefined && (
            <DetailItem label={t('work.page.status.label')} testId="task.details.status">
              {status}
            </DetailItem>
          )}
        </Fragment>
      ))}
    </dl>
  );
}
