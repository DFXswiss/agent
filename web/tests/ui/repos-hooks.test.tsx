// U-WEB-ui-repos-hooks (ADR-1035): the read of the repository overview drops the answer of a read that a newer one
// replaced - a success as well as a failure - without depending on the timing of the opening of the rows: the reads
// are controlled promises here, and each is settled explicitly before the page state is looked at.
import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { RepoOverview } from '../../src/core/repos/overview';
import { frames } from '../../src/core/store/slices/repos';
import { useOverview } from '../../src/ui/screens/repos/hooks';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskWorld } from '../core/tasks/world';

const reads: { resolve: (value: RepoOverview) => void; reject: (failure: unknown) => void }[] = [];

vi.mock('../../src/core/repos/overview', () => ({
  loadOverview: () =>
    new Promise<RepoOverview>((resolve, reject) => {
      reads.push({ resolve, reject });
    }),
}));

const EMPTY: RepoOverview = { repos: [], totals: {} as RepoOverview['totals'], blocked: 0 };
const OLDER: RepoOverview = { ...EMPTY, blocked: 7 };

describe('the read of the repository overview', () => {
  it.each([
    ['a success', (read: (typeof reads)[number]) => read.resolve(OLDER)],
    ['a failure', (read: (typeof reads)[number]) => read.reject(new Error('unavailable'))],
  ])('drops %s of a read that a newer one replaced', async (_name, settle) => {
    reads.length = 0;
    const t = await taskWorld();
    const app = { store: t.store, tasks: t.context } as never;
    const wrapper = ({ children }: { children: ReactNode }) => (
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        {children}
      </AppEnvProvider>
    );
    const { result } = renderHook(() => useOverview(t.org), { wrapper });
    expect(reads).toHaveLength(1);
    act(() => frames.repo_overview(t.store, { org_id: t.org, wg_id: t.wg }));
    expect(reads).toHaveLength(2);
    await act(async () => {
      reads[1]!.resolve(EMPTY);
      await Promise.resolve();
    });
    expect(result.current).toEqual({ kind: 'ready', overview: EMPTY });
    await act(async () => {
      settle(reads[0]!);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current).toEqual({ kind: 'ready', overview: EMPTY });
  });
});
