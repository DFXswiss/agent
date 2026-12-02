// The separate Chrome instance of `npm run local` (docs/platform/runbooks/local-development-and-tests.md section 4):
// its own profile directory (never the user's normal profile), the hub's host name mapped to the local server inside
// this instance only, and exactly the local certificate accepted through its SPKI hash. The certificate is then valid
// for the page (no certificate error), which WebAuthn requires; no trust store and no hosts file change.
import { spawn, type ChildProcess, type SpawnOptions } from 'node:child_process';
import { existsSync } from 'node:fs';
import { HUB_HOST } from './cert.ts';

/** Where Chrome (or Chromium) usually is, per `process.platform`; `CHROME_PATH` overrides them. */
export const CHROME_CANDIDATES: Readonly<Record<string, readonly string[]>> = {
  darwin: [
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
  ],
  linux: ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium', '/usr/bin/chromium-browser'],
};

export function findChrome(
  env: Readonly<Record<string, string | undefined>>,
  platform: string,
  exists: (path: string) => boolean = existsSync,
): string | null {
  if (env.CHROME_PATH) return env.CHROME_PATH;
  return (CHROME_CANDIDATES[platform] ?? []).find((path) => exists(path)) ?? null;
}

export interface ChromeOptions {
  readonly profileDir: string;
  /** Port of the local server on 127.0.0.1. */
  readonly port: number;
  /** SPKI hash of the local certificate (local/cert.ts). */
  readonly spki: string;
  readonly url: string;
}

export function chromeArgs({ profileDir, port, spki, url }: ChromeOptions): string[] {
  return [
    `--user-data-dir=${profileDir}`,
    `--host-resolver-rules=MAP ${HUB_HOST} 127.0.0.1:${port}`,
    `--ignore-certificate-errors-spki-list=${spki}`,
    // HTTP/3 (an `Alt-Svc` of the hub) would bypass the local TCP server, and a system proxy would resolve the name
    // itself and reach the real hub
    '--disable-quic',
    '--no-proxy-server',
    '--no-first-run',
    '--no-default-browser-check',
    '--new-window',
    url,
  ];
}

export type Spawn = (file: string, args: readonly string[], options: SpawnOptions) => ChildProcess;

export function launchChrome(binary: string, args: readonly string[], spawnProcess: Spawn = spawn): ChildProcess {
  return spawnProcess(binary, args, { stdio: 'ignore' });
}
