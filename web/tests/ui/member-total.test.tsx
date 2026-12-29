// U-WEB-ui-member-total: the hub's number of the members of an organization for the link below its first ten - asked
// for only while there are more than ten, again when the verified log names another number, none after a failed read.
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { loadMemberTotal } from '../../src/core/org/member-count';
import { useMemberTotal } from '../../src/ui/screens/members/useMemberTotal';
import { type AppEnv, AppEnvProvider } from '../../src/ui/shell/context';

function setup(answer: () => unknown) {
  const request = vi.fn(async (_method: string, _target: string) => answer());
  const env = { app: { tasks: { client: { request } } } } as unknown as AppEnv;
  const wrapper = ({ children }: { readonly children: ReactNode }) => (
    <AppEnvProvider value={env}>{children}</AppEnvProvider>
  );
  const view = renderHook(({ listed }) => useMemberTotal('org-1', listed), { wrapper, initialProps: { listed: 10 } });
  return { request, ...view };
}

describe('the number of the members', () => {
  it('is asked for beyond ten members and again when their number changes', async () => {
    let total = 12;
    const t = setup(() => ({ total, admins: 1, members: total - 1 }));
    expect([t.result.current, t.request.mock.calls.length]).toEqual([null, 0]);
    t.rerender({ listed: 12 });
    await waitFor(() => expect(t.result.current).toBe(12));
    expect(t.request.mock.calls).toEqual([['GET', '/v1/orgs/org-1/members/count']]);
    total = 13;
    t.rerender({ listed: 13 });
    expect(t.result.current).toBeNull();
    await waitFor(() => expect(t.result.current).toBe(13));
  });

  it('keeps the number past the bound of the count, which the link says as "more than"', async () => {
    const t = setup(() => ({ total: 10_001, admins: null, members: null }));
    t.rerender({ listed: 11 });
    await waitFor(() => expect(t.result.current).toBe(10_001));
  });

  it('is null, and no error, when the answer names none', async () => {
    const context = { client: { request: async () => ({ admins: 1, members: 2 }) } };
    await expect(loadMemberTotal(context as never, 'org-1')).resolves.toBeNull();
  });

  it('is unknown for a malformed answer and after a failed read', async () => {
    const failed = () => {
      throw new HubError('forbidden', 403);
    };
    for (const answer of [() => null, failed]) {
      const t = setup(answer);
      t.rerender({ listed: 11 });
      await waitFor(() => expect(t.request).toHaveBeenCalledTimes(1));
      expect(t.result.current).toBeNull();
      t.unmount();
    }
  });
});
