// The notification bell in the header (06-web.md section 6.2), shown only while signed in: its code – the bell, its
// toasts and the texts of every notification kind (`ui/shell/bell/Bell.tsx`) – loads with the first signed-in screen,
// not with the first load of the app (06-web.md section 12.2), so the sign-in screen carries none of it. A chunk that
// cannot be loaded leaves the place empty.
import { lazy, Suspense } from 'react';
import { ChunkBoundary } from '../../lazy/ChunkBoundary';

const Bell = lazy(() => import('../bell/Bell'));

export function BellItem() {
  return (
    <ChunkBoundary fallback={null}>
      <Suspense fallback={null}>
        <Bell />
      </Suspense>
    </ChunkBoundary>
  );
}

export const headerItem = { id: 'bell', order: 20, Component: BellItem };
