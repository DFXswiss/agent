// The SSH client of the browser terminal against the real server: OpenSSH's `sshd -i` with the settings of
// `agent_guest.attach` that matter to a client (public key only, a forced command, a pty). Runs where `sshd` and
// `ssh-keygen` are installed and the tests run as root on Linux (as the guest's sshd does), and is skipped elsewhere;
// the double of `server.ts` covers every line, this test keeps the double honest.
import { execFileSync, spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { fromUtf8, utf8 } from '../../../src/core/encoding/bytes';
import { SshClient, type SshEnd } from '../../../src/core/ssh/client';
import { type ConnectionKey, connectionKey, publicBlob } from '../../../src/core/ssh/key';

const SSHD = '/usr/sbin/sshd';
const REAL = process.platform === 'linux' && process.getuid?.() === 0 && existsSync(SSHD);
const PROGRAM = "/bin/sh -c 'stty size; echo ready; read line; echo got $line; stty size; read rest'";

interface Run {
  readonly client: SshClient;
  readonly sshd: ChildProcessWithoutNullStreams;
  readonly ended: Promise<SshEnd>;
  readonly ready: Promise<void>;
  screen: string;
}

const directories: string[] = [];
const servers: ChildProcessWithoutNullStreams[] = [];

afterEach(() => {
  for (const server of servers.splice(0)) server.kill('SIGKILL');
  for (const directory of directories.splice(0)) rmSync(directory, { recursive: true, force: true });
});

function serve(allowed: ConnectionKey): { sshd: ChildProcessWithoutNullStreams; hostLine: string } {
  // sshd trusts an authorized-keys file only on a path no other account may write: not below /tmp
  const directory = mkdtempSync('/run/agent-web-ssh-');
  directories.push(directory);
  execFileSync('ssh-keygen', ['-q', '-t', 'ed25519', '-N', '', '-f', join(directory, 'host')]);
  const hostLine = readFileSync(join(directory, 'host.pub'), 'utf8').split(' ').slice(0, 2).join(' ');
  // as `agent_guest.attach` writes it: root is let in only with the forced command of its key
  const options = `restrict,pty,command="${PROGRAM}"`;
  writeFileSync(join(directory, 'authorized_keys'), `${options} ${allowed.line}\n`, { mode: 0o600 });
  const config = [
    `HostKey ${join(directory, 'host')}`,
    `AuthorizedKeysFile ${join(directory, 'authorized_keys')}`,
    'AuthenticationMethods publickey',
    'PubkeyAuthentication yes',
    'PasswordAuthentication no',
    'KbdInteractiveAuthentication no',
    'PermitRootLogin forced-commands-only',
    'AllowUsers root',
    'UsePAM no',
    'DisableForwarding yes',
    'PermitTTY yes',
    'PrintMotd no',
    'PrintLastLog no',
    'MaxAuthTries 2',
    'ClientAliveInterval 1',
    'LogLevel QUIET',
    `ForceCommand ${PROGRAM}`,
  ];
  writeFileSync(join(directory, 'sshd_config'), `${config.join('\n')}\n`);
  mkdirSync('/run/sshd', { recursive: true });
  const sshd = spawn(SSHD, ['-i', '-f', join(directory, 'sshd_config')]);
  servers.push(sshd);
  return { sshd, hostLine };
}

function connect(sshd: ChildProcessWithoutNullStreams, hostLine: string, key: ConnectionKey): Run {
  let ended: (end: SshEnd) => void = () => undefined;
  let ready: () => void = () => undefined;
  const run: Run = {
    sshd,
    screen: '',
    ended: new Promise((resolve) => (ended = resolve)),
    ready: new Promise((resolve) => (ready = resolve)),
    client: new SshClient(
      { hostKey: publicBlob(hostLine), key, user: 'root', term: 'xterm-256color', cols: 100, rows: 30 },
      {
        send: (bytes) => sshd.stdin.write(bytes),
        onData: (bytes) => (run.screen += fromUtf8(bytes)),
        onReady: () => ready(),
        onEnd: (end) => ended(end),
      },
    ),
  };
  sshd.stdout.on('data', (chunk: Buffer) => void run.client.receive(new Uint8Array(chunk)));
  sshd.on('close', () => run.client.close()); // a server that went without a word: the transport ended
  run.client.start();
  return run;
}

describe.skipIf(!REAL)('the SSH client against OpenSSH sshd', () => {
  it('logs in with its own key, gets a pty of its size, types, resizes and sees the program end', async () => {
    const key = await connectionKey();
    const { sshd, hostLine } = serve(key);
    const run = connect(sshd, hostLine, key);
    expect(await Promise.race([run.ready, run.ended])).toBeUndefined();
    await expect.poll(() => run.screen).toContain('30 100\r\nready');
    run.client.resize(120, 40);
    expect(run.client.write(utf8('typed\r'))).toBe(true);
    await expect.poll(() => run.screen).toContain('got typed\r\n40 120');
    // the server's keep-alive requests are answered: it does not drop the connection while nothing is typed
    await new Promise((resolve) => setTimeout(resolve, 4500));
    run.client.write(utf8('\r'));
    expect(await run.ended).toBe('closed');
  }, 20_000);

  it('refuses a server that presents another host key', async () => {
    const key = await connectionKey();
    const { sshd } = serve(key);
    const other = serve(key);
    const run = connect(sshd, other.hostLine, key);
    expect(await run.ended).toBe('host_key');
    expect(run.screen).toBe('');
  });

  it('is refused with a key the server does not know', async () => {
    const { sshd, hostLine } = serve(await connectionKey());
    const run = connect(sshd, hostLine, await connectionKey());
    expect(await run.ended).toBe('auth');
  });
});
