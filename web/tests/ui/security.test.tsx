// U-WEB-ui-security: the build helpers of the security page (hash of the manifest bytes, grouped hex, root key
// fingerprint, manifest shape) and the page itself (06-web.md section 10.5) against a manifest that matches the
// compiled root key, one that names another key, and a missing one.
import { act, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { setPlatform } from '../../src/core/store/slices/orgs';
import {
  groupHex,
  loadBuild,
  MANIFEST_PATH,
  readManifest,
  rootKeyFingerprint,
  sha256Hex,
} from '../../src/ui/screens/security/build';
import { SecurityScreen } from '../../src/ui/screens/security/SecurityScreen';
import { CONFIG, SimHub } from '../core/account/hub';
import { taskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { renderApp } from './harness';

const encode = (value: unknown) => new TextEncoder().encode(typeof value === 'string' ? value : JSON.stringify(value));
const COMMIT = '0123456789abcdef0123456789abcdef01234567';

async function manifest(fingerprint?: string) {
  return {
    version: '0.1.0',
    commit: COMMIT,
    files: [],
    root_key_fingerprint: fingerprint ?? (await rootKeyFingerprint(CONFIG.platform_root_key)),
  };
}

/** A hub that also delivers `bytes` (or `status`) as the build manifest. */
function hubWithManifest(answer: { bytes?: Uint8Array<ArrayBuffer>; status?: number }): SimHub {
  const hub = new SimHub();
  const base = hub.fetch;
  Object.defineProperty(hub, 'fetch', {
    value: async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input) === MANIFEST_PATH
        ? new Response(answer.bytes ?? null, { status: answer.status ?? 200 })
        : base(input, init),
  });
  return hub;
}

describe('build helpers', () => {
  it('hashes bytes and groups hex for reading', async () => {
    expect(await sha256Hex(encode('abc'))).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
    expect(groupHex('0123456789')).toBe('0123 4567 89');
    expect(groupHex('abcdef', 2)).toBe('ab cd ef');
    expect(groupHex('')).toBe('');
  });

  it('fingerprints the 32-byte root key like the build manifest', async () => {
    const digest = await sha256Hex(b64uDecode(CONFIG.platform_root_key, 32));
    expect(await rootKeyFingerprint(CONFIG.platform_root_key)).toBe(digest);
  });

  it('reads a manifest and refuses anything else', async () => {
    const good = await manifest();
    const bytes = encode(good);
    expect(await readManifest(bytes)).toEqual({
      hash: await sha256Hex(bytes),
      version: '0.1.0',
      commit: COMMIT,
      rootKeyFingerprint: good.root_key_fingerprint,
    });
    expect(await readManifest(encode('not json'))).toBeNull();
    expect(await readManifest(new Uint8Array([0x7b, 0xff, 0x7d]))).toBeNull();
    expect(await readManifest(encode('null'))).toBeNull();
    expect(await readManifest(encode('"text"'))).toBeNull();
    expect(await readManifest(encode({ ...good, version: '' }))).toBeNull();
    expect(await readManifest(encode({ ...good, commit: 7 }))).toBeNull();
    expect(await readManifest(encode({ ...good, root_key_fingerprint: 'ABC' }))).toBeNull();
  });

  it('loads the delivered manifest without a cache; failures are null', async () => {
    const bytes = encode(await manifest());
    const fetch = vi.fn(async () => new Response(bytes));
    expect((await loadBuild(fetch))?.hash).toBe(await sha256Hex(bytes));
    expect(fetch).toHaveBeenCalledWith(MANIFEST_PATH, { cache: 'no-store', credentials: 'omit' });
    expect(await loadBuild(async () => new Response('', { status: 404 }))).toBeNull();
    expect(
      await loadBuild(async () => {
        throw new TypeError('offline');
      }),
    ).toBeNull();
  });
});

describe('security page', () => {
  it('shows the build hash, commit, root key fingerprint and hub key ID', async () => {
    const bytes = encode(await manifest());
    await renderApp('/security', { hub: hubWithManifest({ bytes }) });
    const hash = await sha256Hex(bytes);
    await waitFor(() =>
      expect(screen.getByTestId('security.build-hash').getAttribute('data-value')).toBe(groupHex(hash)),
    );
    expect(screen.getByTestId('security.version').textContent).toBe('0.1.0');
    expect(screen.getByTestId('security.commit').getAttribute('data-value')).toBe(COMMIT);
    expect(screen.getByTestId('security.root-key').getAttribute('data-value')).toBe(
      groupHex(await rootKeyFingerprint(CONFIG.platform_root_key)),
    );
    expect(screen.getByTestId('security.hub-key').textContent).toBe(CONFIG.hub_key.id);
    expect(screen.queryByTestId('security.root-key.mismatch')).toBeNull();
    for (const part of ['sees', 'hidden', 'javascript', 'devices', 'community']) {
      expect(screen.getByTestId(`security.${part}`)).toBeTruthy();
    }
    // community messages are named as not confidential (14-community.md section 6)
    expect(screen.getByTestId('security.community')).toHaveTextContent('Do not share anything confidential');
    // the page's texts are added lazily with it (area `security`)
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Security');
    // the page is reached by its address; the frame around it has no footer and so no footer link to it
    expect(screen.getByTestId('shell.layout')).toBeInTheDocument();
    expect(screen.queryByTestId('shell.footer')).toBeNull();
    expect(document.querySelector('footer')).toBeNull();
  });

  it('leads a platform admin to the devices of the platform, and nobody else', async () => {
    const t = await taskWorld();
    const { fetch } = hubWithManifest({ bytes: encode(await manifest()) });
    const routes = [{ path: '/security', element: <SecurityScreen /> }];
    mount(t, routes, '/security', 'en', undefined, undefined, { config: CONFIG, fetch });
    await waitFor(() => expect(screen.getByTestId('security.version')).toHaveTextContent('0.1.0'));
    expect(screen.queryByTestId('security.devices.fleet')).toBeNull();
    // the verified platform log makes the reader an operator
    const current = t.store.getState().orgs.platform!;
    const state = current.state.with({ roles: new Map([[pairKey(t.me.id, 'operator'), 1]]) });
    act(() => setPlatform(t.store, new VerifiedPlatformLog(current.entries, [...current.states, state])));
    const link = within(screen.getByTestId('security.devices')).getByTestId('security.devices.fleet');
    expect(link).toHaveTextContent('Devices and VMs of the platform');
    expect(link).toHaveAttribute('href', '/platform/fleet');
  });

  it('flags a manifest that names another root key', async () => {
    const bytes = encode(await manifest('f'.repeat(64)));
    await renderApp('/security', { hub: hubWithManifest({ bytes }) });
    expect((await screen.findByTestId('security.root-key.mismatch')).getAttribute('role')).toBe('alert');
  });

  it('says so when the manifest is missing', async () => {
    const view = await renderApp('/security', { hub: hubWithManifest({ status: 404 }), languages: ['de'] });
    await waitFor(() =>
      expect(screen.getByTestId('security.build-hash').getAttribute('data-value')).toMatch(/^Nicht verfügbar/),
    );
    expect(screen.getByTestId('security.commit').getAttribute('data-value')).toMatch(/^Nicht verfügbar/);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Sicherheit');
    view.view.unmount();
  });

  it('ignores answers that arrive after the page was left', async () => {
    const bytes = encode(await manifest());
    const view = await renderApp('/security', { hub: hubWithManifest({ bytes }) });
    view.view.unmount();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByTestId('security.screen')).toBeNull();
  });
});
