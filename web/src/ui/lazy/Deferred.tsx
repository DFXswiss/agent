// A part of the shell shown only while signed in, loaded lazily with the first signed-in screen (06-web.md section
// 12.2): nothing while its chunk loads, and a chunk that cannot be loaded leaves its place empty.
import { type ReactNode, Suspense } from 'react';
import { ChunkBoundary } from './ChunkBoundary';

export function Deferred({ children }: { readonly children: ReactNode }) {
  return (
    <ChunkBoundary fallback={null}>
      <Suspense fallback={null}>{children}</Suspense>
    </ChunkBoundary>
  );
}
