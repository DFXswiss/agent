// The memory and CPU timeline of an ended test run or work VM job (JOB-TIMELINE, 08-monitoring.md section 4.1) on a
// card: its button, panel, charts and the timeline's core module are a lazy chunk (`JobMemoryPanel.tsx`), so the chat
// cards that offer it add next to nothing to the first load of the app (06-web.md section 12.2); a chunk that cannot be
// loaded reads the app's "not available" text. A table opens the panel in a row of its own below the row of the button
// (`JobMemoryButton` and `JobMemoryPanel`, ADR-3757: a chart never stands in a cell beside other cells).
import { lazy, type ReactNode, Suspense } from 'react';
import { useI18n } from '../../i18n';
import { ChunkBoundary } from '../../lazy/ChunkBoundary';

const Open = lazy(() => import('./JobMemoryPanel'));
const Button = lazy(() => import('./JobMemoryPanel').then((chunk) => ({ default: chunk.TimelineToggle })));
const Panel = lazy(() => import('./JobMemoryPanel').then((chunk) => ({ default: chunk.MemoryPanel })));

/** A part of the lazy chunk, with the app's "not available" text when the chunk cannot be loaded. */
function Chunk({ children }: { readonly children: ReactNode }) {
  const { t } = useI18n();
  return (
    <ChunkBoundary
      fallback={
        <p className="text-sm text-red-800" role="alert" data-testid="job.memory.chunk-unavailable">
          {t('app.screen-unavailable.title')}
        </p>
      }
    >
      <Suspense fallback={null}>{children}</Suspense>
    </ChunkBoundary>
  );
}

/** The button that opens the memory timeline of the ended job `id` (`tr-…` or `j-…`) below it, loaded on demand. */
export function OpenJobMemory({ id }: { readonly id: string }) {
  return (
    <Chunk>
      <Open id={id} />
    </Chunk>
  );
}

/** The button of the timeline alone, for a table whose row below opens the panel (`JobMemoryPanel`). */
export function JobMemoryButton(props: { readonly id: string; readonly open: boolean; readonly onToggle: () => void }) {
  return (
    <Chunk>
      <Button {...props} />
    </Chunk>
  );
}

/** The open timeline alone, in the full width of the row it stands in (`JobMemoryButton`). */
export function JobMemoryPanel({ id }: { readonly id: string }) {
  return (
    <Chunk>
      <Panel id={id} />
    </Chunk>
  );
}
