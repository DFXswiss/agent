// The build of `npm run local` (local/build.ts): the root key taken from the hub's configuration, the watch events,
// and one real watch build of the working copy, which must not contain the LOCAL BUILD marker (only the local server
// adds it to the page).
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { InlineConfig } from 'vite';
import { describe, expect, it } from 'vitest';
import { rootKeyFingerprint, TEST_ROOT_KEY } from '../../build/manifest.ts';
import { HUB_ORIGIN, rootKeyFor, watchBuild, type BuildEvent, type Watcher } from '../../local/build.ts';
import { WEB_DIR } from '../helpers';
import { scratch } from './local-helpers';

const KEY = 'A'.repeat(43);

describe('root key of the local build', () => {
  it("takes the hub's platform root key, or VITE_PLATFORM_ROOT_KEY when set", () => {
    const config = { origin: HUB_ORIGIN, platform_root_key: KEY };
    expect(rootKeyFor(config, {})).toBe(KEY);
    expect(rootKeyFor(config, { VITE_PLATFORM_ROOT_KEY: TEST_ROOT_KEY })).toBe(TEST_ROOT_KEY);
    expect(rootKeyFor(config, { VITE_PLATFORM_ROOT_KEY: '' })).toBe(KEY);
  });

  it('refuses a configuration of another origin, none at all and a key that is no Ed25519 key', () => {
    const refused = `GET /v1/config of ${HUB_ORIGIN} did not describe ${HUB_ORIGIN}`;
    expect(() => rootKeyFor({ origin: 'https://example.org', platform_root_key: KEY }, {})).toThrow(refused);
    expect(() => rootKeyFor(null, {})).toThrow(refused);
    expect(() => rootKeyFor('text', {})).toThrow(refused);
    expect(() => rootKeyFor({ origin: HUB_ORIGIN }, {})).toThrow('VITE_PLATFORM_ROOT_KEY must be a b64u Ed25519');
  });
});

describe('watch build', () => {
  it('builds with the production configuration into the given directory and reports each build', async () => {
    let listener: (event: BuildEvent) => void = () => {};
    const watcher: Watcher = { on: (_event, fn) => (listener = fn), close: () => {} };
    const configs: InlineConfig[] = [];
    const env: Record<string, string | undefined> = {};
    const log: string[] = [];
    const closed: string[] = [];
    const result = (name: string) => ({ close: () => void closed.push(name) });
    const returned = await watchBuild({
      outDir: '/tmp/out',
      rootKey: KEY,
      env,
      onBuilt: () => log.push('built'),
      onError: (error) => log.push(`error ${String(error)}`),
      build: async (config) => (configs.push(config), watcher),
    });
    expect(returned).toBe(watcher);
    expect(env).toEqual({ VITE_PLATFORM_ROOT_KEY: KEY, NODE_ENV: 'production' });
    expect(configs).toEqual([
      { configFile: join(WEB_DIR, 'vite.config.ts'), logLevel: 'warn', build: { outDir: '/tmp/out', watch: {} } },
    ]);
    listener({ code: 'START' });
    listener({ code: 'BUNDLE_START' });
    listener({ code: 'BUNDLE_END', result: result('bundle') });
    listener({ code: 'END' });
    listener({ code: 'ERROR', error: 'broken', result: result('failed') });
    listener({ code: 'ERROR', error: 'no result', result: null });
    listener({ code: 'BUNDLE_END' });
    expect(log).toEqual(['built', 'error broken', 'error no result']);
    expect(closed).toEqual(['bundle', 'failed']);
  });

  it('builds the working copy with Vite until closed, with the given root key and without the LOCAL BUILD marker', async () => {
    const outDir = scratch('local-watch');
    const before = { key: process.env.VITE_PLATFORM_ROOT_KEY, mode: process.env.NODE_ENV };
    const errors: unknown[] = [];
    let built: () => void = () => {};
    const first = new Promise<void>((resolve) => (built = resolve));
    try {
      // the default environment: vite.config.ts reads the key from process.env
      const watcher = await watchBuild({
        outDir,
        rootKey: KEY,
        onBuilt: () => built(),
        onError: (e) => errors.push(e),
      });
      await first;
      await watcher.close();
    } finally {
      if (before.key === undefined) delete process.env.VITE_PLATFORM_ROOT_KEY;
      else process.env.VITE_PLATFORM_ROOT_KEY = before.key;
      process.env.NODE_ENV = before.mode;
    }
    expect(errors).toEqual([]);
    const manifest = JSON.parse(readFileSync(join(outDir, 'build-manifest.json'), 'utf8'));
    expect(manifest.root_key_fingerprint).toBe(rootKeyFingerprint(KEY));
    const files = ['index.html', ...readdirSync(join(outDir, 'assets')).map((name) => join('assets', name))];
    for (const name of files) {
      const text = readFileSync(join(outDir, name), 'utf8');
      expect(text, name).not.toContain('__local');
      expect(text, name).not.toContain('LOCAL BUILD');
      expect(text, name).not.toContain('agent-local-build');
    }
  }, 180_000);
});
