// The SSH client of the browser terminal (`core/ssh/client.ts`) against the double of its server (`server.ts`): the
// whole connection, and every deviation of a server ends it with its reason.
import { describe, expect, it, vi } from 'vitest';
import { concat, copy, fromUtf8, utf8 } from '../../../src/core/encoding/bytes';
import {
  KEX,
  LOCAL_CHANNEL,
  MSG,
  PENDING_MAX,
  SshClient,
  type SshConfig,
  type SshEnd,
  STRICT_SERVER,
  WINDOW,
} from '../../../src/core/ssh/client';
import { connectionKey } from '../../../src/core/ssh/key';
import { byte, nameList, Reader, string, uint32 } from '../../../src/core/ssh/wire';
import { hostKey, SERVER_CHANNEL, type ServerOptions, SshServer } from './server';

interface Scene {
  readonly server: SshServer;
  readonly client: SshClient;
  readonly sent: Uint8Array[];
  readonly ends: SshEnd[];
  readonly ready: { count: number };
  screen: string;
  /** Throws when the client sends (set by a test). */
  broken: boolean;
  start(): Promise<void>;
  ended(): Promise<SshEnd>;
  attached(): Promise<void>;
}

const until = (check: () => boolean): Promise<void> =>
  vi.waitFor(
    () => {
      if (!check()) throw new Error('not yet');
    },
    { timeout: 5000, interval: 2 },
  );

/** A client and the double of its server; the server's bytes reach the client in pieces of `pieces` bytes. */
async function scene(
  options: Partial<ServerOptions> = {},
  config: Partial<SshConfig> = {},
  pieces = Infinity,
): Promise<Scene> {
  const host = options.host ?? (await hostKey());
  const key = await connectionKey();
  const deliver = (bytes: Uint8Array): void => {
    for (let at = 0; at < bytes.length; at += pieces) void made.client.receive(bytes.subarray(at, at + pieces));
  };
  const made: Scene = {
    sent: [],
    ends: [],
    ready: { count: 0 },
    screen: '',
    broken: false,
    server: new SshServer({ host, authorized: key.blob, ...options }, deliver),
    client: new SshClient(
      { hostKey: host.blob, key, user: 'root', term: 'xterm-256color', cols: 100, rows: 30, ...config },
      {
        send: (bytes) => {
          if (made.broken) throw new Error('the transport is gone');
          made.sent.push(bytes);
          void made.server.receive(bytes);
        },
        onData: (bytes) => (made.screen += fromUtf8(bytes)),
        onReady: () => (made.ready.count += 1),
        onEnd: (end) => made.ends.push(end),
      },
    ),
    start: async () => {
      made.client.start();
      await made.server.start();
    },
    ended: async () => {
      await until(() => made.ends.length > 0);
      return made.ends[0]!;
    },
    attached: async () => {
      await made.start();
      await until(() => made.ready.count > 0 || made.ends.length > 0);
      expect(made.ends).toEqual([]);
    },
  };
  return made;
}

/** A scene whose server answers the client's message `type` with `answer` instead of its own answer. */
function answering(type: number, answer: (server: SshServer) => Promise<unknown>, more: Partial<ServerOptions> = {}) {
  return scene({
    ...more,
    intercept: async (received, _message, server) => {
      if (received !== type) return false;
      await answer(server);
      return true;
    },
  });
}

const typed = (server: SshServer): string => fromUtf8(concat(...server.data));

describe('a connection', () => {
  it('logs in, opens the pty with the size of the terminal and carries keys, output and sizes', async () => {
    const made = await scene();
    expect(made.client.write(utf8('early'))).toBe(false); // nothing is taken before the pty is there
    await made.attached();
    expect(made.ready.count).toBe(1);
    expect(fromUtf8(made.sent[0]!)).toBe('SSH-2.0-agent_web_1\r\n');
    expect([made.server.user, made.server.term, made.server.sizes]).toEqual(['root', 'xterm-256color', [[100, 30]]]);
    await made.server.output('screen ');
    await made.server.channel(MSG.CHANNEL_EXTENDED_DATA, uint32(1), string('and errors'));
    await until(() => made.screen === 'screen and errors');
    expect(made.client.write(utf8('keys'))).toBe(true);
    expect(made.client.write(new Uint8Array(0))).toBe(false);
    made.client.resize(120.7, 40);
    made.client.resize(0, 5000);
    await until(() => made.server.sizes.length === 3);
    expect(typed(made.server)).toBe('keys');
    expect(made.server.sizes.slice(1)).toEqual([
      [120, 40],
      [1, 1000],
    ]);
    // the server ends the channel: closed, once; nothing is taken or handed on afterwards
    await made.server.channel(MSG.CHANNEL_EOF);
    await made.server.channel(MSG.CHANNEL_CLOSE);
    expect(await made.ended()).toBe('closed');
    const sent = made.sent.length;
    expect(made.client.write(utf8('late'))).toBe(false);
    made.client.resize(80, 24);
    made.client.close();
    await made.server.output('late');
    await made.client.receive(new Uint8Array(0));
    expect([made.ends, made.screen, made.sent.length]).toEqual([['closed'], 'screen and errors', sent]);
  });

  it('starts the pty with the size set before it existed', async () => {
    const made = await scene();
    made.client.resize(80, 24);
    await made.attached();
    expect(made.server.sizes).toEqual([[80, 24]]);
    // the size the pty has already is not sent again
    made.client.resize(80, 24);
    made.client.resize(81, 24);
    await until(() => made.server.sizes.length === 2);
    expect(made.server.sizes[1]).toEqual([81, 24]);
  });

  it('sends a size that changed while the pty and the program were started once the program runs', async () => {
    const made = await scene({
      intercept: (type, message) => {
        if (type !== MSG.CHANNEL_REQUEST) return false;
        message.uint32();
        if (message.text() === 'pty-req') made.client.resize(90, 20);
        return false;
      },
    });
    await made.attached();
    await until(() => made.server.sizes.length === 2);
    expect(made.server.sizes).toEqual([
      [100, 30],
      [90, 20],
    ]);
  });

  it('sends typed bytes only as far as the window of the server and its packet size allow', async () => {
    const made = await scene({ window: 5, maxPacket: 4 });
    await made.attached();
    expect(made.client.write(utf8('0123456789'))).toBe(true);
    expect(made.client.write(utf8('ab'))).toBe(true);
    await until(() => typed(made.server) === '01234');
    expect(made.server.data.map((part) => part.length)).toEqual([4, 1]);
    await made.server.channel(MSG.CHANNEL_WINDOW_ADJUST, uint32(100));
    await until(() => typed(made.server) === '0123456789ab');
    // more than the client keeps while the window is closed is not taken
    const closed = await scene({ window: 0 });
    await closed.attached();
    expect(closed.client.write(new Uint8Array(PENDING_MAX))).toBe(true);
    expect(closed.client.write(utf8('x'))).toBe(false);
    closed.client.close();
    expect(closed.ends).toEqual(['closed']);
  });

  it('opens its own window again after half of it was used', async () => {
    const made = await scene();
    await made.attached();
    const block = string(new Uint8Array(32 * 1024).fill(0x61));
    for (let sent = 0; sent < WINDOW / 2; sent += 32 * 1024) await made.server.channel(MSG.CHANNEL_DATA, block);
    await until(() => made.server.adjusted === WINDOW / 2);
    expect(made.screen).toHaveLength(WINDOW / 2);
  });

  it('answers what the server asks and ignores what needs no answer', async () => {
    const made = await scene();
    await made.attached();
    const before = made.server.received.length;
    await made.server.packet(concat(byte(MSG.IGNORE), string('')));
    await made.server.packet(concat(byte(MSG.DEBUG), byte(0), string('note'), string('')));
    await made.server.packet(concat(byte(MSG.GLOBAL_REQUEST), string('hostkeys-00@openssh.com'), byte(0)));
    await made.server.channel(MSG.CHANNEL_REQUEST, string('exit-status'), byte(0), uint32(0));
    await made.server.packet(concat(byte(MSG.GLOBAL_REQUEST), string('keepalive@openssh.com'), byte(1)));
    await made.server.channel(MSG.CHANNEL_REQUEST, string('keepalive@openssh.com'), byte(1));
    await until(() => made.server.received.length === before + 2);
    const [refusal, failure] = made.server.received.slice(before);
    expect([...refusal!.payload]).toEqual([MSG.REQUEST_FAILURE]);
    expect([...failure!.payload]).toEqual([MSG.CHANNEL_FAILURE, 0, 0, 0, SERVER_CHANNEL]);
    expect(made.ends).toEqual([]);
  });

  it('takes the version line and the packets from any split of the bytes', async () => {
    const made = await scene({}, {}, 7);
    await made.attached();
    await made.server.output('in pieces');
    await until(() => made.screen === 'in pieces');
  });
});

describe('a server that is not the expected one', () => {
  it("is refused with another host key, and with a signature that is not the host key's", async () => {
    const other = await hostKey();
    const presented = await scene({ presented: other.blob });
    await presented.start();
    expect(await presented.ended()).toBe('host_key');
    const flipped = (blob: Uint8Array): Uint8Array => {
      const changed = copy(blob);
      changed[changed.length - 1] = changed[changed.length - 1]! ^ 1;
      return changed;
    };
    const renamed = (blob: Uint8Array): Uint8Array => concat(string('ssh-ed25518'), blob.subarray(15));
    for (const signature of [flipped, renamed, (blob: Uint8Array) => blob.subarray(0, 40)]) {
      const made = await scene({ signature });
      await made.start();
      expect(await made.ended()).toBe('host_key');
      expect(made.ready.count).toBe(0);
    }
  });

  it("is refused when it does not take exactly this client's algorithms", async () => {
    const offers: Partial<ServerOptions>[] = [
      { kex: ['ecdh-sha2-nistp256', STRICT_SERVER] },
      { kex: [KEX] }, // without the strict key exchange
      { hostKeys: ['rsa-sha2-512'] },
      { ciphers: ['chacha20-poly1305@openssh.com'] },
      { ciphersBack: ['aes128-ctr'] },
      { compression: ['zlib'] },
      { compressionBack: ['zlib'] },
      { guessed: true },
    ];
    for (const offer of offers) {
      const made = await scene(offer);
      await made.start();
      expect(await made.ended(), JSON.stringify(offer)).toBe('protocol');
    }
  });

  it('is refused with a version line of another protocol, of no text or without an end', async () => {
    for (const line of [utf8('SSH-1.99-old\r\n'), Uint8Array.of(0xff, 0xfe, 0x0a), new Uint8Array(300).fill(0x41)]) {
      const made = await scene();
      await made.client.receive(line);
      expect(made.ends).toEqual(['protocol']);
    }
  });

  it('is refused with a public key of the exchange that gives no secret', async () => {
    for (const ephemeral of [new Uint8Array(32), new Uint8Array(31).fill(9)]) {
      const made = await scene({ ephemeral });
      await made.start();
      expect(await made.ended()).toBe('protocol');
    }
  });

  it('is refused when it sends anything but the key exchange before the keys are in use', async () => {
    const ignored = await answering(MSG.ECDH_INIT, (server) => server.packet(concat(byte(MSG.IGNORE), string(''))));
    await ignored.start();
    expect(await ignored.ended()).toBe('protocol');
    const twice = await answering(MSG.ECDH_INIT, (server) =>
      server.packet(concat(byte(MSG.KEXINIT), new Uint8Array(16))),
    );
    await twice.start();
    expect(await twice.ended()).toBe('protocol');
    const trailing = await scene();
    await trailing.client.receive(utf8('SSH-2.0-x\r\n'));
    await trailing.server.start();
    expect(await trailing.ended()).toBe('protocol'); // a second version line where the offer must come
  });

  it('is refused when it does not let the key in, and when it answers the login with something else', async () => {
    const stranger = await scene({ authorized: (await connectionKey()).blob });
    await stranger.start();
    expect(await stranger.ended()).toBe('auth');
    const early = await answering(MSG.SERVICE_REQUEST, (server) => server.packet(byte(MSG.USERAUTH_SUCCESS)));
    await early.start();
    expect(await early.ended()).toBe('protocol');
    const odd = await answering(MSG.USERAUTH_REQUEST, (server) =>
      server.packet(concat(byte(MSG.SERVICE_ACCEPT), string('ssh-userauth'))),
    );
    await odd.start();
    expect(await odd.ended()).toBe('protocol');
  });

  it('may show a banner before it lets the key in', async () => {
    const made = await scene({
      intercept: async (type, _message, server) => {
        if (type === MSG.USERAUTH_REQUEST)
          await server.packet(concat(byte(MSG.USERAUTH_BANNER), string('hi'), string('')));
        return false;
      },
    });
    await made.attached();
  });

  it('ends the connection when it disconnects or asks for new keys', async () => {
    const gone = await scene();
    await gone.attached();
    await gone.server.packet(concat(byte(MSG.DISCONNECT), uint32(11), string('bye'), string('')));
    expect(await gone.ended()).toBe('closed');
    const rekey = await scene();
    await rekey.attached();
    await rekey.server.packet(concat(byte(MSG.KEXINIT), new Uint8Array(16)));
    expect(await rekey.ended()).toBe('rekey');
  });

  it('is refused when its channel messages are not those of this one channel', async () => {
    const confirmation = (maxPacket: number) => (server: SshServer) =>
      server.packet(
        concat(
          byte(MSG.CHANNEL_OPEN_CONFIRMATION),
          uint32(LOCAL_CHANNEL),
          uint32(SERVER_CHANNEL),
          uint32(0),
          uint32(maxPacket),
        ),
      );
    const cases: [number, (server: SshServer) => Promise<unknown>][] = [
      [
        MSG.CHANNEL_OPEN,
        (server) => server.packet(concat(byte(92), uint32(LOCAL_CHANNEL), uint32(1), string('no'), string(''))),
      ],
      [MSG.CHANNEL_OPEN, confirmation(0)],
      [
        MSG.CHANNEL_OPEN,
        (server) => server.packet(concat(byte(MSG.CHANNEL_DATA), uint32(LOCAL_CHANNEL), string('early'))),
      ],
      [
        MSG.CHANNEL_OPEN,
        (server) => server.packet(concat(byte(MSG.CHANNEL_OPEN_CONFIRMATION), uint32(5), new Uint8Array(12))),
      ],
    ];
    for (const [type, answer] of cases) {
      const made = await answering(type, answer);
      await made.start();
      expect(await made.ended()).toBe('protocol');
    }
    // a refused pty, and after the shell runs: a second confirmation, an answer nobody asked for, an unknown message
    const refused = await scene({
      intercept: async (type, message, server) => {
        if (type !== MSG.CHANNEL_REQUEST) return false;
        message.uint32();
        if (message.text() !== 'pty-req') return false;
        await server.channel(MSG.CHANNEL_FAILURE);
        return true;
      },
    });
    await refused.start();
    expect(await refused.ended()).toBe('protocol');
    const later: ((server: SshServer) => Promise<unknown>)[] = [
      (server) => (server.client === LOCAL_CHANNEL ? confirmation(100)(server) : Promise.resolve()),
      (server) => server.channel(MSG.CHANNEL_SUCCESS),
      (server) => server.channel(101),
      (server) => server.packet(Uint8Array.of(MSG.CHANNEL_DATA, 0, 0)),
    ];
    for (const send of later) {
      const made = await scene();
      await made.attached();
      await send(made.server);
      expect(await made.ended()).toBe('protocol');
    }
  });
});

describe('the transport', () => {
  it('ends the connection when it cannot send, during the login and afterwards', async () => {
    const first = await scene();
    first.broken = true;
    first.client.start();
    expect(await first.ended()).toBe('protocol');
    const login = await answering(MSG.SERVICE_REQUEST, async (server) => {
      login.broken = true;
      await server.packet(concat(byte(MSG.SERVICE_ACCEPT), string('ssh-userauth')));
    });
    await login.start();
    expect(await login.ended()).toBe('protocol');
    const typing = await scene();
    await typing.attached();
    typing.broken = true;
    expect(typing.client.write(utf8('x'))).toBe(true);
    expect(await typing.ended()).toBe('protocol');
    const resizing = await scene();
    await resizing.attached();
    resizing.broken = true;
    resizing.client.resize(10, 10);
    expect(await resizing.ended()).toBe('protocol');
  });

  it('sends nothing more once the connection was closed, also what was typed just before', async () => {
    const made = await scene();
    await made.attached();
    const sent = made.sent.length;
    expect(made.client.write(utf8('never sent'))).toBe(true);
    made.client.close();
    await made.server.settled();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect([made.sent.length, made.ends, typed(made.server)]).toEqual([sent, ['closed'], '']);
  });

  it('stops in the middle of what it received when the connection ends there', async () => {
    const made = await scene();
    await made.attached();
    const close = await made.server.sealed(concat(byte(MSG.CHANNEL_CLOSE), uint32(LOCAL_CHANNEL)));
    const after = await made.server.sealed(concat(byte(MSG.CHANNEL_DATA), uint32(LOCAL_CHANNEL), string('after')));
    made.server.raw(concat(close, after));
    expect(await made.ended()).toBe('closed');
    expect(made.screen).toBe('');
  });

  it('closes during the login without a word more', async () => {
    const made = await answering(MSG.SERVICE_REQUEST, async (server) => {
      made.client.close();
      await server.packet(concat(byte(MSG.SERVICE_ACCEPT), string('ssh-userauth')));
    });
    await made.start();
    expect(await made.ended()).toBe('closed');
    await made.server.settled();
    expect(made.server.received.map((item) => item.type)).not.toContain(MSG.USERAUTH_REQUEST);
    expect(nameList([])).toHaveLength(4);
    expect(new Reader(new Uint8Array(0))).toBeInstanceOf(Reader);
  });
});
