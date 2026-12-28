// The memory and CPU timeline of an ended test run or work VM job (JOB-TIMELINE, 08-monitoring.md section 4.1) on a
// card: its button, panel, charts and the timeline's core module are a lazy chunk (`JobMemoryPanel.tsx`), so the chat
// cards that offer it add next to nothing to the first load of the app (06-web.md section 12.2); a chunk that cannot be
// loaded reads the app's "not available" text.
import { lazy, Suspense } from 'react';
import { useI18n } from '../../i18n';
import { ChunkBoundary } from '../../lazy/ChunkBoundary';

const Open = lazy(() => import('./JobMemoryPanel'));

/** The button that opens the memory timeline of the ended job `id` (`tr-…` or `j-…`) below it, loaded on demand;
 *  `inCell`: it opens in a cell of a table, which gives the open panel a readable least width from `md` (ADR-3670). */
export function OpenJobMemory({ id, inCell = false }: { readonly id: string; readonly inCell?: boolean }) {
  const { t } = useI18n();
  return (
    <ChunkBoundary
      fallback={
        <p className="text-sm text-red-800" role="alert" data-testid="job.memory.chunk-unavailable">
          {t('app.screen-unavailable.title')}
        </p>
      }
    >
      <Suspense fallback={null}>
        <Open id={id} inCell={inCell} />
      </Suspense>
    </ChunkBoundary>
  );
}
