// U-WEB-ui-boot-error-texts (06-web.md sections 2.5 and 12.2): the error texts are a lazily loaded chunk per locale, and
// the start requests them itself. The blocking error page waits for them and shows the catalog's words, not the generic
// message; the app's first page never waits for them (the configuration is preloaded with the page, so a wait would add
// the chunk's round trip to every first load), and the app renders again once they are there, also for the person's own
// locale when it differs from the browser's. Every test starts without loaded texts (tests/ui/setup.ts preloads them for
// the other tests).
import { waitFor } from '@testing-library/react';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as i18n from '../../src/core/i18n';
import { errorCatalogs, errorTextsLoaded, type ErrorCatalog, type Locale } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { setLocale } from '../../src/core/store/slices/session';
import { boot } from '../../src/ui/app/boot';
import config from '../../../contracts/fixtures/api/config.response/valid/basic.json';

vi.mock('../../src/core/i18n', async (original) => {
  const actual = await original<typeof import('../../src/core/i18n')>();
  return { ...actual, loadErrorTexts: vi.fn(actual.loadErrorTexts) };
});

const actual = await vi.importActual<typeof import('../../src/core/i18n')>('../../src/core/i18n');
const load = vi.mocked(i18n.loadErrorTexts);

const platform = {
  credentials: { create: async () => null, get: async () => null },
  storage: null,
  missing: async () => [],
  longTasks: () => undefined,
};

let loaded: Record<Locale, ErrorCatalog> = { de: {}, en: {} };
beforeEach(() => {
  load.mockImplementation(actual.loadErrorTexts);
  loaded = { ...errorCatalogs };
  errorCatalogs.de = {};
  errorCatalogs.en = {};
});
afterEach(() => {
  errorCatalogs.de = loaded.de;
  errorCatalogs.en = loaded.en;
});

const started = (languages: string[], extra: Partial<Parameters<typeof boot>[0]> = {}) => {
  const container = document.createElement('div');
  const running = boot({
    container,
    fetch: vi.fn<typeof globalThis.fetch>(async () => Response.json(config)),
    rootKey: config.platform_root_key,
    origin: config.origin,
    languages,
    ...platform,
    indexedDB: new IDBFactory(),
    ...extra,
  });
  return { container, running };
};

describe('the start and the error texts', () => {
  it("waits for the browser's locale before the blocking error page", async () => {
    const { container, running } = started(['de-CH'], { rootKey: 'A'.repeat(43) });
    expect(await running).toEqual({ ok: false, code: 'platform_root_mismatch' });
    expect(errorTextsLoaded('de')).toBe(true);
    // the catalog's title, not "Unerwarteter Fehler" of an unknown code
    await waitFor(() => expect(container.textContent).toContain('Nicht vertrauenswürdiger Server'));
    expect(container.textContent).not.toContain('Unerwarteter Fehler');
  });

  it('renders the app without waiting for them', async () => {
    window.history.replaceState(null, '', '/nowhere');
    // a chunk that never arrives: the start must still render the app's first page
    load.mockImplementation(() => new Promise<boolean>(() => undefined));
    const { container, running } = started(['en']);
    expect((await running).ok).toBe(true);
    await waitFor(() => expect(container.textContent).toContain('Page not found'));
    expect(load).toHaveBeenCalledWith('en');
    expect(errorTextsLoaded('en')).toBe(false);
  });

  it("brings the person's locale to the app after its first page, when it differs from the browser's", async () => {
    window.history.replaceState(null, '', '/nowhere');
    const store = createStore();
    setLocale(store, 'de');
    const { container, running } = started(['en'], { store });
    expect((await running).ok).toBe(true);
    await waitFor(() => expect(container.textContent).toContain('Seite nicht gefunden'));
    await waitFor(() => expect(errorTextsLoaded('de')).toBe(true));
    expect(load).toHaveBeenCalledWith('de');
  });
});
