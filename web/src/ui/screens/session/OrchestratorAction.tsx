// "Make this session an orchestrator" on the session page, the entry of the row menu of its head (the DFX Work design) (11-agent-access.md section 11, ADR-082 sections 6 and 9.6,
// ADR-432: next to the owner's other orchestrators): offered only to the task owner, only for a running main session
// (the hub's `running` of the session row, an older hub's row without it counts as not running;
// contracts/changes/TASK-SESSION-FACTS.md), and only when the hub says the session may become one
// (`GET /v1/sessions/{id}/orchestrator`: a session of the owner's private organization on a platform device; any other
// session is refused there too). A session that is one of the owner's orchestrators already says
// so instead; a session of an analysis task says why it cannot become it (ADR-097 section 2). The dialog
// (`OrchestratorDialog`) asks the session's runner for keys, checks them and runs the confirmation. It is imported
// statically: it lies in the lazy chunk of the session screen anyway, and an import inside one chunk has no chunk of
// its own whose integrity the import could check (`src/core/assets/integrity.ts`).
import { useEffect, useState } from 'react';
import { loadOrchestrator, type OrchestratorView } from '../../../core/agents/orchestrator';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import OrchestratorDialog from './OrchestratorDialog';
import { RowMenu } from '../../calm/RowMenu';
import '../../../core/i18n/lazy/analysis';

/** Why a session of an analysis task cannot become an orchestrator (ADR-097 section 2). */
function AnalysisReason() {
  const { t } = useI18n();
  return (
    <p className="text-xs text-gray-500" data-testid="orchestrator.analysis">
      {t('analysis.orchestrator')}
    </p>
  );
}

export function OrchestratorAction({ entry, depth }: { readonly entry: SessionEntry; readonly depth: number }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { session_id: session, task_id: task, running, state } = entry.row;
  const owner = useStore((current) => current.tasks.tasks[task]?.owner_id ?? null, app.store);
  const offered = owner !== null && owner === app.userId && depth === 0 && running === true;
  const [view, setView] = useState<OrchestratorView | null>(null);
  const [open, setOpen] = useState(false);
  // the hub's view is read again whenever the session's state changes: `running` is true for every state that is not
  // final, so only the hub's `available` and `reason` decide (it refuses a starting or suspended session: not_running)
  useEffect(() => {
    if (!offered) return;
    let live = true;
    loadOrchestrator(app.client, session).then(
      (found) => live && setView(found),
      () => live && setView(null),
    );
    return () => {
      live = false;
    };
  }, [app, session, offered, open, state]);
  if (!offered || view === null) return null;
  // only Vitest reaches this return; the branches of src/ui count from Vitest alone (decision WEB-03 18 d)
  if (view.reason === 'analysis') return <AnalysisReason />;
  if (!view.available) return null;
  if (view.pairing?.state === 'active') {
    return (
      <p className="text-xs text-gray-500" data-testid="orchestrator.current">
        {t('session.orchestrator.current')}
      </p>
    );
  }
  return (
    <>
      {/* the design's row menu of the head (the prototype's session menu) */}
      <RowMenu
        name={t('session.menu')}
        items={[
          {
            id: 'orchestrator',
            label: t('session.orchestrator.make'),
            onSelect: () => setOpen(true),
            testId: 'orchestrator.make',
          },
        ]}
        testId="session.menu"
      />
      {open && <OrchestratorDialog entry={entry} onClose={() => setOpen(false)} />}
    </>
  );
}
