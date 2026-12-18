// The detail column of the task page (ADR-906 section 10, "the detail column on the right"; work package WM-08), below
// the status section that `WorkDetails` renders above it: one item per field - the person, who created the task, the
// type, the urgency, the parent, the epic (an epic's colour), the key, the topic and the GitHub organization and
// repository. The fields stand in `DETAIL_SECTIONS`, one entry each, in their order: a later package adds its
// section there - watchers and time (WM-17), sprint and points (WM-21), the dates (WM-22), the offer of a rule (WM-15) -
// without changing this column. Every value is the hub's or the sealed field the store holds; the column computes no
// figure (invariant 7). Changes of the person, the urgency and the topic stay in the one ticket form ("Edit").
import type { ComponentType, ReactNode } from 'react';
import { useMemo } from 'react';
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
import { EpicField, KeyField, TypeField } from './fields';
import { ParentField } from './ParentField';
import { DetailItem } from './parts';
import { CARD, CARD_HEAD, CARD_TITLE } from '../look';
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

/** The sections of the detail column in their order (module comment): a later package appends its own entry. */
export const DETAIL_SECTIONS: readonly DetailSection[] = [
  { id: 'person', Component: PersonSection },
  { id: 'created-by', Component: CreatorSection },
  { id: 'type', Component: TypeSection },
  { id: 'urgency', Component: UrgencySection },
  { id: 'parent', Component: ParentSection },
  { id: 'epic', Component: EpicSection },
  { id: 'key', Component: KeySection },
  { id: 'topic', Component: TopicSection },
  { id: 'github', Component: GithubSection },
];

/** The detail column of `row` (module comment): the status (`status`, the status button) and every section of
 *  `DETAIL_SECTIONS`. */
export function DetailColumn({
  row,
  writer,
  directory,
  status,
}: DetailSectionProps & { readonly row: TaskRow; readonly status?: ReactNode }) {
  const { t } = useI18n();
  return (
    <section className={CARD} aria-label={t('work.page.details')} data-testid="task.detail">
      <div className={CARD_HEAD}>
        <h2 className={CARD_TITLE}>{t('work.page.details')}</h2>
      </div>
      <dl className="flex min-w-0 flex-col gap-4 px-4 pb-4">
        {status !== undefined && (
          <DetailItem label={t('work.page.status.label')} testId="task.details.status">
            {status}
          </DetailItem>
        )}
        {DETAIL_SECTIONS.map(({ id, Component }) => (
          <Component key={id} row={row as WorkRow} writer={writer} directory={directory} />
        ))}
      </dl>
    </section>
  );
}
