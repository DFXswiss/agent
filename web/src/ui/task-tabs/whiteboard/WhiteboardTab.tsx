// The whiteboard of a task (06-web.md section 6.1): the board of the task's workgroup scope with the task set; read
// with `task:read`, written with `task:write` (= `wg:write` of the task's workgroup). The task page renders tabs only
// once the task row is in the store; without it (e.g. right after a sign-out) the tab shows nothing. As the design's
// card "Whiteboard" (the prototype's `pages/task.js`): the board inside it with its ten newest entries, "Show all {n}" to
// the page of the board (`screens/task/BoardScreen.tsx`), its form at most 560 px wide.
import { useMemo } from 'react';
import { taskBoard } from '../../../core/whiteboards/location';
import { Card } from '../../calm/Card';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useAppEnv } from '../../shell/context';
import { Board } from '../../whiteboard/Board';

export function WhiteboardTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const wg = useStore((state) => state.tasks.tasks[taskId]?.wg_id ?? null, app.store);
  const location = useMemo(() => (wg === null ? null : taskBoard(orgId, wg, taskId)), [orgId, wg, taskId]);
  if (location === null) return null;
  return (
    <Card title={t('whiteboard.tab')} titleId={`${taskId}-whiteboard`} headBelow={8} testId="task.whiteboard">
      {/* the form of the design: at most 560 px wide, as every form of the design */}
      <div className="min-w-0 px-4 pb-4 [&_textarea]:max-w-[560px]" data-testid="task.whiteboard.body">
        <Board location={location} preview />
      </div>
    </Card>
  );
}
