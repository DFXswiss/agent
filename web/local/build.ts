// The build of `npm run local` (docs/platform/runbooks/local-development-and-tests.md section 4): the production
// build configuration (vite.config.ts, the same plugins, CSP/SRI output and minification) in watch mode, written to
// the local state directory instead of the hub's static directory, with the production platform root key compiled
// in. `scripts/build.mjs` builds once and returns the build hash for a release; this keeps building on every change.
import { join } from 'node:path';
import { build as viteBuild, type InlineConfig } from 'vite';
import { rootKeyFingerprint } from '../build/manifest.ts';
import { WEB } from '../scripts/build.mjs';
import { HUB_HOST } from './cert.ts';

export const HUB_ORIGIN = `https://${HUB_HOST}`;

/** The part of `GET /v1/config` the local build needs (contracts/api/config.response.json). */
export interface HubConfig {
  readonly origin: string;
  readonly platform_root_key: string;
}

/**
 * The platform root key to compile in: `VITE_PLATFORM_ROOT_KEY` when set, else the hub's own (a public key), so the
 * start-up check of the client cannot end in `platform_root_mismatch`. Refuses a configuration of another origin.
 */
export function rootKeyFor(config: unknown, env: Readonly<Record<string, string | undefined>>): string {
  const hub = config as Partial<HubConfig> | null;
  if (typeof hub !== 'object' || hub === null || hub.origin !== HUB_ORIGIN) {
    throw new Error(`GET /v1/config of ${HUB_ORIGIN} did not describe ${HUB_ORIGIN}`);
  }
  const key = env.VITE_PLATFORM_ROOT_KEY || String(hub.platform_root_key);
  rootKeyFingerprint(key);
  return key;
}

/** What a watch build reports: `END` after each complete build, `ERROR` for a failed one. */
export interface BuildEvent {
  readonly code: string;
  readonly error?: unknown;
  readonly result?: { close(): Promise<void> | void } | null;
}

export interface Watcher {
  on(event: 'event', listener: (event: BuildEvent) => void): unknown;
  close(): Promise<void> | void;
}

export type Build = (config: InlineConfig) => Promise<unknown>;

export interface WatchOptions {
  readonly outDir: string;
  readonly rootKey: string;
  readonly onBuilt: () => void;
  readonly onError: (error: unknown) => void;
  readonly env?: Record<string, string | undefined>;
  readonly build?: Build;
}

export async function watchBuild({
  outDir,
  rootKey,
  onBuilt,
  onError,
  env = process.env,
  build = viteBuild,
}: WatchOptions): Promise<Watcher> {
  // vite.config.ts compiles the key of the environment in; a NODE_ENV of the shell (development, test) would bundle
  // the development builds of the libraries, which the production build never contains
  env.VITE_PLATFORM_ROOT_KEY = rootKey;
  env.NODE_ENV = 'production';
  const watcher = (await build({
    configFile: join(WEB, 'vite.config.ts'),
    logLevel: 'warn',
    build: { outDir, watch: {} },
  })) as Watcher;
  watcher.on('event', (event) => {
    if (event.code === 'END') onBuilt();
    if (event.code === 'ERROR') onError(event.error);
    // a finished bundle of the watcher is closed by its listener (Vite/Rolldown watch API)
    if (event.code === 'BUNDLE_END' || event.code === 'ERROR') void event.result?.close();
  });
  return watcher;
}
