// The two actions of work management in the header (ADR-906 section 10, "Top bar"; work package WM-18): the search,
// which takes a key, a number or a title and jumps to a task from anywhere, and the prominent "Create", which opens the
// one capture form preset from where the person is. The header still holds no navigation (ADR-765): both are actions.
// Shown only while the hub has work management on and an organization is active; their code is loaded on first use
// (`ui/work/HeaderWork.tsx`), so the first load of the app carries none of it, and a chunk that cannot be loaded leaves
// the place empty. Off, nothing renders and nothing is read.
import { lazy, Suspense } from 'react';
import { workManagementOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { ChunkBoundary } from '../../lazy/ChunkBoundary';
import { useAppEnv } from '../context';

const HeaderWork = lazy(() => import('../../work/HeaderWork'));

export function WorkActions() {
  const { app } = useAppEnv();
  const on = useStore(workManagementOn, app.store);
  const org = useStore((state) => state.session.activeOrg, app.store);
  if (!on || org === null) return null;
  return (
    <ChunkBoundary fallback={null}>
      <Suspense fallback={null}>
        <HeaderWork org={org} />
      </Suspense>
    </ChunkBoundary>
  );
}

export const headerItem = { id: 'work', order: 12, Component: WorkActions };
