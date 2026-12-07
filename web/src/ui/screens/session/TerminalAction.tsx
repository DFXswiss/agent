// "Im Browser öffnen" on the session page (KONZEPT E-56 change of 2026-12-04, ADR-647): offered for a session a
// person can attach to - the task's main session (the hub joins no other, ADR-544) that has a device and is not
// ending or ended. Whether the person may write or only read is the hub's decision at the tunnel; a person who may
// not read the task does not see the session at all. The button opens the terminal view over the whole page
// (`terminal/BrowserTerminal.tsx`), loaded lazily like the platform browser's view because it brings xterm.js.
import { lazy, Suspense, useState } from 'react';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { useI18n } from '../../i18n';
import { ChunkBoundary } from '../../lazy/ChunkBoundary';
import '../../../core/i18n/lazy/terminal';

const BrowserTerminal = lazy(() => import('../../terminal/BrowserTerminal'));

/** The states in which a session's pane is going or gone (`agent_hub.sessions.derive.ENDING`). */
export const ENDED: readonly string[] = ['stopping', 'stopped', 'failed'];
const BUTTON = 'min-h-11 self-start rounded border border-gray-900 px-4';

export function TerminalAction({ entry, depth }: { readonly entry: SessionEntry; readonly depth: number }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const { session_id: session, device_id: device, state } = entry.row;
  if (depth !== 0 || device === null || ENDED.includes(state)) return null;
  return (
    <>
      <button type="button" className={BUTTON} onClick={() => setOpen(true)} data-testid="terminal.open">
        {t('terminal.open')}
      </button>
      {open && (
        <ChunkBoundary
          fallback={
            <p className="text-sm text-red-800" role="alert" data-testid="terminal.chunk-unavailable">
              {t('app.screen-unavailable.title')}
            </p>
          }
        >
          <Suspense fallback={<p data-testid="terminal.loading">{t('app.loading')}</p>}>
            <BrowserTerminal session={session} device={device} onClose={() => setOpen(false)} />
          </Suspense>
        </ChunkBoundary>
      )}
    </>
  );
}
