// U-WEB-ui-shell-naming: the shell loads the code of the naming job of an org when it starts it (06-web.md section
// 12.2). A chunk that cannot be loaded ends the attempt: nothing is thrown or left unhandled, and the next open of the
// org loads the code again and starts the job. The job that labels devices is not the shell's: it reads the org's whole
// device list, so only the pages that show devices start it (section 7.3, ADR-796).
import { act, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import { ORIGIN } from '../core/account/hub';
import { renderApp } from './harness';

const chunks = vi.hoisted(() => ({
  fail: true,
  requested: 0,
  started: { devices: [] as string[], names: [] as string[] },
}));

vi.mock('../../src/core/org/device-names', async (original) => ({
  ...(await original<typeof import('../../src/core/org/device-names')>()),
  labelUnnamedDevicesOnce: async (_context: unknown, org: string) => {
    chunks.started.devices.push(org);
    return null;
  },
}));

vi.mock('../../src/core/org/orgname', async (original) => {
  chunks.requested += 1;
  if (chunks.fail) throw new Error('chunk load failed');
  return {
    ...(await original<typeof import('../../src/core/org/orgname')>()),
    ensureNamesOnce: async (_context: unknown, org: string) => {
      chunks.started.names.push(org);
      return null;
    },
  };
});

describe('naming job of the shell', () => {
  it('leaves nothing unhandled when its chunk cannot be loaded and starts it at the next open', async () => {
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
    await waitFor(() => expect(chunks.requested).toBeGreaterThan(0));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(chunks.started.names).toEqual([]);
    expect(unhandled).not.toHaveBeenCalled();

    chunks.fail = false;
    await act(async () => harness.router.navigate('/settings'));
    await act(async () => harness.router.navigate(`/o/${org}/x`));
    await waitFor(() => expect(chunks.started.names).toEqual([org]));
    // an org page that shows no devices starts no labelling of devices
    expect(chunks.started.devices).toEqual([]);
    process.off('unhandledRejection', unhandled);
    expect(unhandled).not.toHaveBeenCalled();
  });
});
