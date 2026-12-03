// The Chrome instance of `npm run local` (local/chrome.ts): which binary, and the arguments that keep it apart from
// the user's browser (own profile, the name mapping only inside it, only the local certificate accepted).
import type { ChildProcess, SpawnOptions } from 'node:child_process';
import { describe, expect, it } from 'vitest';
import { CHROME_CANDIDATES, chromeArgs, findChrome, launchChrome } from '../../local/chrome.ts';

describe('local Chrome', () => {
  it('takes CHROME_PATH, else the first installed candidate of the platform', () => {
    expect(findChrome({ CHROME_PATH: '/opt/chrome' }, 'darwin', () => false)).toBe('/opt/chrome');
    const mac = CHROME_CANDIDATES.darwin!;
    expect(findChrome({}, 'darwin', (path) => path === mac[1])).toBe(mac[1]);
    expect(findChrome({ CHROME_PATH: '' }, 'linux', (path) => path === '/usr/bin/chromium')).toBe('/usr/bin/chromium');
    expect(findChrome({}, 'linux', () => false)).toBeNull();
    expect(findChrome({}, 'win32', () => true)).toBeNull();
    expect(findChrome({}, 'aix')).toBeNull();
  });

  it('builds the arguments of a separate instance', () => {
    expect(
      chromeArgs({ profileDir: '/tmp/profile', port: 8443, spki: 'abc=', url: 'https://agent.dfx.swiss/' }),
    ).toEqual([
      '--user-data-dir=/tmp/profile',
      '--host-resolver-rules=MAP agent.dfx.swiss 127.0.0.1:8443',
      '--ignore-certificate-errors-spki-list=abc=',
      '--disable-quic',
      '--no-proxy-server',
      '--no-first-run',
      '--no-default-browser-check',
      '--new-window',
      'https://agent.dfx.swiss/',
    ]);
  });

  it('starts the binary detached from the terminal output', async () => {
    const calls: [string, readonly string[], SpawnOptions][] = [];
    const fake = {} as ChildProcess;
    expect(
      launchChrome('/opt/chrome', ['--a'], (file, args, options) => (calls.push([file, args, options]), fake)),
    ).toBe(fake);
    expect(calls).toEqual([['/opt/chrome', ['--a'], { stdio: 'ignore' }]]);
    const real = launchChrome(process.execPath, ['-e', '']);
    expect(await new Promise((resolve) => real.once('exit', resolve))).toBe(0);
  });
});
