import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IDBFactory } from 'fake-indexeddb';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { Persist } from '../../src/core/persist';
import { DEVICE_DB_NAME } from '../../src/core/persist/device-key';
import { boot } from '../../src/ui/app/boot';
import { ErrorPage } from '../../src/ui/app/ErrorPage';
import { I18nProvider, useI18n } from '../../src/ui/i18n';
import config from '../../../contracts/fixtures/api/config.response/valid/basic.json';

describe('ErrorPage', () => {
  it('shows the catalog texts and the code in the active locale', () => {
    const onReload = vi.fn();
    render(
      <I18nProvider value={createI18n('de')}>
        <ErrorPage code="platform_root_mismatch" onReload={onReload} />
      </I18nProvider>,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Nicht vertrauenswürdiger Server');
    expect(screen.getByTestId('error.code')).toHaveTextContent('Fehlercode: platform_root_mismatch');
    fireEvent.click(screen.getByTestId('error.reload'));
    expect(onReload).toHaveBeenCalledOnce();
  });
});

describe('ErrorPage reload', () => {
  it('reloads the page by default', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    render(<ErrorPage code="unavailable" />);
    // jsdom does not navigate (it reports "not implemented"); the browser behaviour is covered by config.spec.ts.
    expect(() => fireEvent.click(screen.getByTestId('error.reload'))).not.toThrow();
  });
});

describe('useI18n', () => {
  it('defaults to English without a provider', () => {
    function Probe() {
      return <p>{useI18n().locale}</p>;
    }
    render(<Probe />);
    expect(screen.getByText('en')).toBeInTheDocument();
  });
});

describe('boot', () => {
  const origin = config.origin;
  const platform = {
    credentials: { create: async () => null, get: async () => null },
    indexedDB: new IDBFactory(),
    storage: null,
    missing: async () => [],
  };

  it('renders the router after a successful configuration check', async () => {
    window.history.replaceState(null, '', '/nowhere');
    const container = document.createElement('div');
    const fetch = vi.fn<typeof globalThis.fetch>(async () => Response.json(config));
    const longTasks = vi.fn();
    const result = await boot({
      container,
      fetch,
      rootKey: config.platform_root_key,
      origin,
      languages: ['de-CH'],
      ...platform,
      longTasks,
    });
    expect(result.ok).toBe(true);
    expect(longTasks).toHaveBeenCalledExactlyOnceWith({ origin, version: config.version, fetch });
    expect(document.documentElement.lang).toBe('de');
    await waitFor(() => expect(container.textContent).toContain('Seite nicht gefunden'));
  });

  it('shows the boot loader until the first application page renders', async () => {
    window.history.replaceState(null, '', '/nowhere');
    const container = document.createElement('div');
    let respond!: (response: Response) => void;
    const fetch = vi.fn<typeof globalThis.fetch>(() => new Promise<Response>((resolve) => (respond = resolve)));
    const running = boot({
      container,
      fetch,
      rootKey: config.platform_root_key,
      origin,
      languages: ['en'],
      ...platform,
      indexedDB: new IDBFactory(),
      // without the page's own early warning: nothing stops its timers, and a tick after this file reads a window
      // without `location` (tests/ui/shell.test.tsx starts the default, on timers it ends)
      longTasks: () => undefined,
    });
    await waitFor(() => expect(container.querySelector('[data-testid="boot.loader"]')).not.toBeNull());
    respond(Response.json(config));
    await running;
    await waitFor(() => expect(container.textContent).toContain('Page not found'));
    expect(container.querySelector('[data-testid="boot.loader"]')).toBeNull();
  });

  it("opens this browser's device keys for a stored session (stay signed in, rule E-40)", async () => {
    window.history.replaceState(null, '', '/nowhere');
    const indexedDB = new IDBFactory();
    const pair = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, false, ['sign', 'verify']);
    // the stored session as `Persist` reads it (jsdom's typed arrays are of another realm than IndexedDB's clones)
    const load = vi.spyOn(Persist.prototype, 'loadSession').mockResolvedValue({
      keyId: 'key-1',
      privateKey: pair.privateKey,
      publicKey: new Uint8Array(65).fill(4),
      userId: 'user-1',
      credentialId: 'credential-1',
      expiresAt: Date.now() + 3_600_000,
    });
    const result = await boot({
      container: document.createElement('div'),
      fetch: vi.fn<typeof globalThis.fetch>(async () => Response.json(config)),
      rootKey: config.platform_root_key,
      origin,
      languages: ['en'],
      ...platform,
      indexedDB,
      longTasks: () => undefined,
    });
    load.mockRestore();
    expect(result.ok).toBe(true);
    // the device keys of this browser were asked for the stored user (no entry: the browser stays locked)
    const names = (await indexedDB.databases()).map((db) => db.name);
    expect(names).toContain(DEVICE_DB_NAME);
  });

  it('renders the blocking error page on a root key mismatch', async () => {
    const container = document.createElement('div');
    const fetch = vi.fn<typeof globalThis.fetch>(async () => Response.json(config));
    const longTasks = vi.fn();
    const result = await boot({
      container,
      fetch,
      rootKey: 'A'.repeat(43),
      origin,
      languages: [],
      ...platform,
      longTasks,
    });
    expect(result).toEqual({ ok: false, code: 'platform_root_mismatch' });
    expect(longTasks).not.toHaveBeenCalled();
    expect(document.documentElement.lang).toBe('en');
    await waitFor(() => expect(container.textContent).toContain('Untrusted server'));
    expect(container.querySelector('[data-testid="boot.loader"]')).toBeNull();
  });

  it("asks the browser's support and opens its storage while the configuration is verified", async () => {
    window.history.replaceState(null, '', '/nowhere');
    const container = document.createElement('div');
    let respond!: (response: Response) => void;
    const fetch = vi.fn<typeof globalThis.fetch>(() => new Promise<Response>((resolve) => (respond = resolve)));
    const missing = vi.fn(async () => []);
    const open = vi.spyOn(Persist, 'open');
    const running = boot({
      container,
      fetch,
      rootKey: config.platform_root_key,
      origin,
      languages: ['en'],
      ...platform,
      indexedDB: new IDBFactory(),
      missing,
      longTasks: () => undefined,
    });
    // the configuration has not answered yet: the support check and the storage already run (06-web.md 12.2)
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(missing).toHaveBeenCalledOnce();
    expect(open).toHaveBeenCalledOnce();
    respond(Response.json(config));
    expect((await running).ok).toBe(true);
    await waitFor(() => expect(container.textContent).toContain('Page not found'));
    open.mockRestore();
  });

  it('closes the storage again when the configuration check fails', async () => {
    const close = vi.spyOn(Persist.prototype, 'close');
    const result = await boot({
      container: document.createElement('div'),
      fetch: vi.fn<typeof globalThis.fetch>(async () => Response.json(config)),
      rootKey: 'A'.repeat(43),
      origin,
      languages: [],
      ...platform,
      indexedDB: new IDBFactory(),
      longTasks: () => undefined,
    });
    expect(result.ok).toBe(false);
    await waitFor(() => expect(close).toHaveBeenCalledOnce());
    close.mockRestore();
  });

  it('closes the storage again in a browser that lacks a feature', async () => {
    const container = document.createElement('div');
    const close = vi.spyOn(Persist.prototype, 'close');
    const result = await boot({
      container,
      fetch: vi.fn<typeof globalThis.fetch>(async () => Response.json(config)),
      rootKey: config.platform_root_key,
      origin,
      languages: ['en'],
      ...platform,
      indexedDB: new IDBFactory(),
      missing: async () => ['webauthn'],
      longTasks: () => undefined,
    });
    expect(result.ok).toBe(true);
    await waitFor(() => expect(close).toHaveBeenCalledOnce());
    await waitFor(() => expect(container.querySelector('[data-testid="unsupported.browsers"]')).not.toBeNull());
    close.mockRestore();
  });

  it('shows the error page of a refused configuration also when the support check fails meanwhile', async () => {
    const container = document.createElement('div');
    let failed = false;
    const missing = async (): Promise<never> => {
      failed = true;
      throw new Error('no support check');
    };
    const result = await boot({
      container,
      fetch: vi.fn<typeof globalThis.fetch>(async () => Response.json(config)),
      rootKey: 'A'.repeat(43),
      origin,
      languages: [],
      ...platform,
      indexedDB: new IDBFactory(),
      missing,
      longTasks: () => undefined,
    });
    // the failure of the check that ran meanwhile neither replaces the error page nor escapes as an unhandled rejection
    expect(failed).toBe(true);
    expect(result).toEqual({ ok: false, code: 'platform_root_mismatch' });
    await waitFor(() => expect(container.textContent).toContain('Untrusted server'));
  });

  it('shows the unsupported page without waiting for a storage that does not answer', async () => {
    const container = document.createElement('div');
    // an IndexedDB whose open never answers
    const silent = { open: () => ({}) } as unknown as IDBFactory;
    const result = await boot({
      container,
      fetch: vi.fn<typeof globalThis.fetch>(async () => Response.json(config)),
      rootKey: config.platform_root_key,
      origin,
      languages: ['en'],
      ...platform,
      indexedDB: silent,
      missing: async () => ['webauthn'],
      longTasks: () => undefined,
    });
    expect(result.ok).toBe(true);
    await waitFor(() => expect(container.querySelector('[data-testid="unsupported.browsers"]')).not.toBeNull());
  });
});
