// The full list of the labels of a task (06-web.md section 5.2b; calm pages C4): route `/o/:org/t/:task/labels`, behind
// "Show all" of the ten of the card "Labels" (`TaskLabels.tsx`), whose dialog changes them. They are part of one sealed
// set of the task (at most 20), read whole from the hub, which cannot count them: until it is read the page says so, a
// failed read says why with "Read again", never as an empty list.
import { useMemo, useState } from 'react';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { labelText, useLabels, useTaskFieldSet } from '../tasks/fieldkit';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/watching';

interface LabelLine {
  readonly id: string;
  readonly name: string;
}

const lineKey = (line: LabelLine): string => line.id;
const sameLine = (a: LabelLine, b: LabelLine): boolean => a.id === b.id && a.name === b.name;

function LabelRow({ item }: RowProps<LabelLine>) {
  return (
    <p className="py-2 text-sm text-gray-900 [overflow-wrap:anywhere]" data-testid="task.label" data-label={item.id}>
      {item.name}
    </p>
  );
}

function LabelsPage({ row, again }: { readonly row: TaskRow; readonly again: () => void }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const labels = useLabels(row.org_id);
  const { set, code } = useTaskFieldSet(row);
  const lines = useMemo(
    () =>
      (set?.labels ?? []).map((id): LabelLine => ({
        id,
        name: labelText(
          t,
          labels.find((label) => label.id === id),
        ),
      })),
    [set, labels, t],
  );
  const sorts = useListSorts(lines, lineKey, {
    given: { label: t('watching.page.sort.task') },
    name: (line) => line.name,
  });
  const failed = code !== null && code !== 'fields_locked' ? code : null;
  return (
    <FullListPage<LabelLine>
      title={t('ticketing.labels.page', { task })}
      back={{
        to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`,
        label: t('watching.page.back'),
      }}
      searchLabel={t('ticketing.labels.search')}
      searchPlaceholder={t('ticketing.labels.search')}
      sorts={sorts}
      listId="task.labels"
      items={lines}
      getKey={lineKey}
      Row={LabelRow}
      same={sameLine}
      text={(line) => line.name}
      ready={set !== null}
      testId="task.labels.page"
      empty={
        failed !== null ? (
          <FailedRead textKey="ticketing.custom.failed" code={failed} retry={again} testId="task.labels.page.failed" />
        ) : (
          <p className="text-sm text-gray-700" role="status" data-testid="task.labels.page.empty">
            {code !== null
              ? t('ticketing.custom.locked')
              : t(set === null ? 'ticketing.custom.loading' : 'task.labels.none')}
          </p>
        )
      }
    />
  );
}

export function LabelsScreen() {
  // the page starts again after a failed read
  const [round, setRound] = useState(0);
  return (
    <TaskOfPage testId="task.labels.page">
      {(row) => <LabelsPage key={`${row.task_id} ${round}`} row={row} again={() => setRound(round + 1)} />}
    </TaskOfPage>
  );
}
