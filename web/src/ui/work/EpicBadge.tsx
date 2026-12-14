// The epic badge of a task (ADR-906 section 2, "An epic has a colour from the label colours of ADR-455, shown on its
// children's cards"; section 10; work package WM-06): the epic's title - with its key before it - on the epic's
// colour. The epic is `epic_id` of the row, which the hub derives when it reads the row; its row and title are read
// like any task's (`GET /v1/tasks/{task}` once per epic and sign-in when the store does not hold it - a tree lives in one
// workgroup, so a reader of the task reads its epic). An epic without a colour stands on the neutral colour.
import { useEffect } from 'react';
import type { TaskRow } from '../../core/store/slices/tasks';
import type { StoreState } from '../../core/store/store';
import { selectTitle } from '../../core/tasks/directory';
import { loadTask } from '../../core/tasks/send';
import { type ColorName, isColorName } from '../../core/work/codes';
import { taskLabel, type WorkRow } from '../../core/work/naming';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { useWorkNames } from './hooks';
import { COLOR_SURFACE, COLOR_TEXT } from './TypeIcon';
import '../../core/i18n/lazy/work';

const asked = new WeakMap<object, Set<string>>();

const none = (): null => null;

export function EpicBadge({ row, testId = 'work.epic' }: { readonly row: WorkRow; readonly testId?: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const epicId = row.epic_id ?? null;
  const epic = useStore(
    epicId === null ? none : (state: StoreState): TaskRow | null => state.tasks.tasks[epicId] ?? null,
    app.store,
  );
  const title = useStore(
    epic === null ? none : selectTitle(epic.wg_id, epic.task_id, epic.title_event_id),
    app.store,
  );
  const names = useWorkNames(row.org_id);
  useEffect(() => {
    if (epicId === null || epic !== null) return;
    const seen = asked.get(app.store) ?? new Set<string>();
    asked.set(app.store, seen);
    const key = `${app.store.generation} ${epicId}`;
    if (seen.has(key)) return;
    seen.add(key);
    void loadTask(app.tasks, epicId).catch(() => undefined);
  }, [app, epicId, epic]);
  if (epicId === null || epic === null) return null;
  const label = taskLabel(epic, names);
  const color: ColorName = isColorName((epic as WorkRow).color) ? ((epic as WorkRow).color as ColorName) : 'gray';
  const name =
    title !== null && title.status === 'verified'
      ? title.text
      : t('work.epic.unnamed', { key: label.kind === 'none' ? '' : label.text });
  return (
    <span
      className={`inline-flex max-w-[14rem] items-center rounded px-1.5 text-xs font-medium leading-5 ${COLOR_SURFACE[color]} ${COLOR_TEXT[color]}`}
      data-testid={testId}
      data-color={color}
      data-epic={epicId}
    >
      <span className="sr-only">{`${t('work.type.epic')}: `}</span>
      <span className="truncate">{name}</span>
    </span>
  );
}
