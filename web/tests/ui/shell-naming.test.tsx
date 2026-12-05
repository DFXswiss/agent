// U-WEB-ui-shell-naming: the shell loads the code of the naming jobs of an org when it starts them (06-web.md section
// 12.2). A chunk that cannot be loaded ends the attempt: nothing is thrown or left unhandled, and the next open of the
// org loads the code again and starts the job.
import { act, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import { ORIGIN } from '../core/account/hub';
import { renderApp } from './harness';

const chunks = vi.hoisted(() => ({
  fail: true,
  requested: { devices: 0, names: 0 },
  started: { devices: [] as string[], names: [] as string[] },
}));

vi.mock('../../src/core/org/device-names', async (original) => {
  chunks.requested.devices += 1;
  if (chunks.fail) throw new Error('chunk load failed');
  return {
    ...(await original<typeof import('../../src/core/org/device-names')>()),
    labelUnnamedDevicesOnce: async (_context: unknown, org: string) => {
      chunks.started.devices.push(org);
      return null;
    },
  };
});

vi.mock('../../src/core/org/orgname', async (original) => {
  chunks.requested.names += 1;
  if (chunks.fail) throw new Error('chunk load failed');
  return {
    ...(await original<typeof import('../../src/core/org/orgname')>()),
    ensureNamesOnce: async (_context: unknown, org: string) => {
      chunks.started.names.push(org);
      return null;
    },
  };
});

describe('naming jobs of the shell', () => {
  it('leaves nothing unhandled when their chunk cannot be loaded and starts them at the next open', async () => {
    const unhandled = vi.fn();
    process.on('unhandledRejection', unhandled);
    let org = '';
    const harness = await renderApp('/settings', {}, async (made) => {
      const invite = made.hub.addInvite();
      const registration = await register(made.app.anon, made.auth, invite);
      await made.app.begin(await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN }));
      await made.app.unlock(registration.identity);
      const prepared = await preparePrivateOrg({
        userId: registration.userId,
        identity: registration.identity,
        displayName: 'Ada',
        locale: 'en',
        platformInviteId: await made.hub.idOf(invite),
      });
      await made.app.client.request('POST', '/v1/orgs', { body: prepared.body });
      await made.app.installOrg(prepared);
      org = prepared.org;
    });
    await screen.findByTestId('settings.page');

    await act(async () => harness.router.navigate(`/o/${org}/x`));
    // `orgname` has a further, static importer (the workgroups screen), so only "at least once" is the shell's
    await waitFor(() => {
      expect(chunks.requested.devices).toBeGreaterThan(0);
      expect(chunks.requested.names).toBeGreaterThan(0);
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(chunks.started).toEqual({ devices: [], names: [] });
    expect(unhandled).not.toHaveBeenCalled();

    chunks.fail = false;
    await act(async () => harness.router.navigate('/settings'));
    await act(async () => harness.router.navigate(`/o/${org}/x`));
    await waitFor(() => expect(chunks.started).toEqual({ devices: [org], names: [org] }));
    process.off('unhandledRejection', unhandled);
    expect(unhandled).not.toHaveBeenCalled();
  });
});
