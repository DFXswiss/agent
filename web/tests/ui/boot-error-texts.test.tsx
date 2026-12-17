// U-WEB-ui-boot-error-texts (06-web.md sections 2.5 and 12.2): the error texts are a lazily loaded chunk per locale, and
// the start loads them itself. The blocking error page shows the catalog's words, not the generic message, and the app's
// first page has the texts of the person's own locale when it differs from the browser's. Every test starts without
// loaded texts (tests/ui/setup.ts preloads them for the other tests).
import { waitFor } from '@testing-library/react';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { errorCatalogs, errorTextsLoaded, type ErrorCatalog, type Locale } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { setLocale } from '../../src/core/store/slices/session';
import { boot } from '../../src/ui/app/boot';
import config from '../../../contracts/fixtures/api/config.response/valid/basic.json';

const platform = {
  credentials: { create: async () => null, get: async () => null },
  storage: null,
  missing: async () => [],
  longTasks: () => undefined,
};

let loaded: Record<Locale, ErrorCatalog> = { de: {}, en: {} };
beforeEach(() => {
  loaded = { ...errorCatalogs };
  errorCatalogs.de = {};
  errorCatalogs.en = {};
});
afterEach(() => {
  errorCatalogs.de = loaded.de;
  errorCatalogs.en = loaded.en;
});

describe('the start loads the error texts', () => {
  it("of the browser's locale for the blocking error page", async () => {
    const container = document.createElement('div');
    const result = await boot({
      container,
      fetch: vi.fn<typeof globalThis.fetch>(async () => Response.json(config)),
      rootKey: 'A'.repeat(43),
      origin: config.origin,
      languages: ['de-CH'],
      ...platform,
      indexedDB: new IDBFactory(),
    });
    expect(result).toEqual({ ok: false, code: 'platform_root_mismatch' });
    expect(errorTextsLoaded('de')).toBe(true);
    // the catalog's title, not "Unerwarteter Fehler" of an unknown code
    await waitFor(() => expect(container.textContent).toContain('Nicht vertrauenswürdiger Server'));
    expect(container.textContent).not.toContain('Unerwarteter Fehler');
  });

  it("of the person's locale before the app renders, when it differs from the browser's", async () => {
    window.history.replaceState(null, '', '/nowhere');
    const store = createStore();
    setLocale(store, 'de');
    const result = await boot({
      container: document.createElement('div'),
      fetch: vi.fn<typeof globalThis.fetch>(async () => Response.json(config)),
      rootKey: config.platform_root_key,
      origin: config.origin,
      languages: ['en'],
      ...platform,
      indexedDB: new IDBFactory(),
      store,
    });
    expect(result.ok).toBe(true);
    // both are there when the start has rendered the app: the browser's for the start, the person's for the app
    expect(errorTextsLoaded('en')).toBe(true);
    expect(errorTextsLoaded('de')).toBe(true);
  });
});
