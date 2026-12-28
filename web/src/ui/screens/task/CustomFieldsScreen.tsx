// The full list of the custom fields of a task (06-web.md section 5.2b; calm pages C4): route `/o/:org/t/:task/fields`,
// behind "Show all" of the ten of the tab "Details" (`TaskCustomFields.tsx`). The fields of the task's topic, then the
// values of fields of another topic, each as the line of the tab, where a writer changes its value. The values are one
// sealed set of the task, read whole from the hub, which cannot count them: until it is read the page says so, a failed
// read says why with "Read again", never as an empty list.
import { createContext, useContext, useMemo, useState } from 'react';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useOrgView } from '../tasks/hooks';
import { valueText } from '../tasks/fieldkit';
import { type CustomLine, CustomFieldLine, useCustomLines } from './TaskCustomFields';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/watching';

const LineContext = createContext<{ readonly row: TaskRow; readonly writer: boolean } | null>(null);
const lineKey = (line: CustomLine): string => line.field;

/** One line; a value of another topic's field says so. */
function LineRow({ item }: RowProps<CustomLine>) {
  const { row, writer } = useContext(LineContext)!;
  const { t } = useI18n();
  return (
    <div className="py-2">
      {!item.own && <p className="text-xs text-gray-600">{t('ticketing.custom.elsewhere')}</p>}
      <dl>
        <CustomFieldLine row={row} line={item} writer={writer} />
      </dl>
    </div>
  );
}

function FieldsPage({ row, again }: { readonly row: TaskRow; readonly again: () => void }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const { state, userId } = useOrgView(row.org_id);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const { topic, lines, known, locked, code } = useCustomLines(row);
  const sorts = useListSorts(lines, lineKey, {
    given: { label: t('watching.page.sort.task') },
    name: (line) => line.def?.name ?? '',
  });
  const context = useMemo(() => ({ row, writer }), [row, writer]);
  return (
    <LineContext.Provider value={context}>
      <FullListPage<CustomLine>
        title={t('ticketing.custom.page', { task })}
        back={{
          to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`,
          label: t('watching.page.back'),
        }}
        searchLabel={t('ticketing.custom.search')}
        searchPlaceholder={t('ticketing.custom.search')}
        sorts={sorts}
        listId="task.custom-fields"
        items={lines}
        getKey={lineKey}
        Row={LineRow}
        text={(line) =>
          `${line.def?.name ?? t('ticketing.field.unknown')} ${line.value === undefined ? '' : valueText(t, line.def, line.value)}`
        }
        ready={known || lines.length > 0}
        testId="task.fields.page"
        empty={
          code !== null ? (
            <FailedRead textKey="ticketing.custom.failed" code={code} retry={again} testId="task.fields.page.failed" />
          ) : (
            <p className="text-sm text-gray-700" role="status" data-testid="task.fields.page.empty">
              {locked
                ? t('ticketing.custom.locked')
                : !known
                  ? t('ticketing.custom.loading')
                  : t(topic === null ? 'ticketing.custom.no-topic' : 'ticketing.custom.none')}
            </p>
          )
        }
      />
    </LineContext.Provider>
  );
}

export function CustomFieldsScreen() {
  // the page starts again after a failed read
  const [round, setRound] = useState(0);
  return (
    <TaskOfPage testId="task.fields.page">
      {(row) => <FieldsPage key={`${row.task_id} ${round}`} row={row} again={() => setRound(round + 1)} />}
    </TaskOfPage>
  );
}
