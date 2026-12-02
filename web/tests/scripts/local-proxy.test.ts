// The local server of `npm run local` (local/proxy.ts) against a fake hub: local files versus forwarded paths, the
// hub's page with the local body and the hub's headers, unchanged headers and cookies, streams, WebSocket upgrades,
// and the hub's address lookup. No request reaches the real hub.
import type { LookupAddress } from 'node:dns';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { request as httpsRequest } from 'node:https';
import type { IncomingHttpHeaders, IncomingMessage, OutgoingHttpHeaders } from 'node:http';
import { connect as http2Connect, type ClientHttp2Session } from 'node:http2';
import { connect as netConnect, type AddressInfo, type LookupFunction } from 'node:net';
import { join } from 'node:path';
import { connect, type TLSSocket } from 'node:tls';
import { afterEach, describe, expect, it } from 'vitest';
import { CACHE_ASSETS, CACHE_INDEX, SECURITY_HEADERS } from '../../e2e/fixtures/headers.ts';
import { HUB_HOST } from '../../local/cert.ts';
import {
  BADGE_DIR,
  BADGE_TAGS,
  createLocalServer,
  EVENTS_PATH,
  forwardHeaders,
  headerObject,
  isLoopback,
  publicLookup,
  readIn,
  route,
  UNAVAILABLE,
  withBadge,
  type LocalServer,
} from '../../local/proxy.ts';
import { headerValues, loopback, scratch, startFakeHub, testCertificate, type FakeHub } from './local-helpers';

const INDEX = '<!doctype html><html><head><title>t</title></head><body><div id="root"></div></body></html>';

function buildDir(withIndex = true): string {
  const dir = scratch('local-build');
  mkdirSync(join(dir, 'assets', 'sub'), { recursive: true });
  writeFileSync(join(dir, 'assets', 'start-A.js'), 'console.log(1)');
  writeFileSync(join(dir, 'assets', 'font.bin'), 'bin');
  writeFileSync(join(dir, 'build-manifest.json'), '{"files":[]}\n');
  if (withIndex) writeFileSync(join(dir, 'index.html'), INDEX);
  return dir;
}

const lookupResult = (lookup: LookupFunction, all: boolean) =>
  new Promise<unknown>((resolve, reject) =>
    lookup('localhost', { all }, (error, address, family) => (error ? reject(error) : resolve([address, family]))),
  );

describe('address lookup of the hub', () => {
  it('takes the first public IPv4 address, for one or all addresses, and keeps it for its time to live', async () => {
    let clock = 1_000_000;
    const queries: string[] = [];
    const answers = [
      [
        { address: '192.0.2.7', ttl: 60 },
        { address: '192.0.2.8', ttl: 60 },
      ],
      [{ address: '192.0.2.9', ttl: 60 }],
    ];
    const lookup = publicLookup(
      async (host) => (queries.push(host), answers[queries.length - 1]!),
      undefined,
      () => clock,
    );
    expect(await lookupResult(lookup, false)).toEqual(['192.0.2.7', 4]);
    clock += 59_999;
    expect(await lookupResult(lookup, true)).toEqual([[{ address: '192.0.2.7', family: 4 }], undefined]);
    expect(queries).toEqual(['localhost']);
    clock += 1;
    expect(await lookupResult(lookup, false)).toEqual(['192.0.2.9', 4]);
    expect(queries).toEqual(['localhost', 'localhost']);
  });

  it('asks the system resolver when the public one has no address, and only it after the public one failed', async () => {
    const names: string[] = [];
    const fallback = ((hostname: string, _options: unknown, callback: (e: null, a: string, f: number) => void) => {
      names.push(hostname);
      callback(null, '198.51.100.1', 4);
    }) as unknown as LookupFunction;
    let empty = 0;
    const noAddress = publicLookup(async () => (empty++, []), fallback);
    expect(await lookupResult(noAddress, false)).toEqual(['198.51.100.1', 4]);
    expect(await lookupResult(noAddress, false)).toEqual(['198.51.100.1', 4]);
    expect(empty).toBe(2);
    // a blocked public resolver costs one timeout, not one per connection
    let blocked = 0;
    const failing = publicLookup(() => (blocked++, Promise.reject(new Error('timeout'))), fallback);
    expect(await lookupResult(failing, false)).toEqual(['198.51.100.1', 4]);
    expect(await lookupResult(failing, true)).toEqual(['198.51.100.1', 4]);
    expect(blocked).toBe(1);
    expect(names).toHaveLength(4);
  });

  it('refuses an answer of the system resolver that is this machine, so a hosts entry cannot loop', async () => {
    const down = () => Promise.reject(new Error('blocked'));
    const answering = (address: string | LookupAddress[], error: NodeJS.ErrnoException | null = null) =>
      ((_hostname: string, _options: unknown, callback: (...args: unknown[]) => void) =>
        callback(error, address, 4)) as unknown as LookupFunction;
    const refused = { code: 'ELOOP', message: 'localhost resolves to this machine; remove its hosts entry' };
    await expect(lookupResult(publicLookup(down, answering('127.0.0.1')), false)).rejects.toMatchObject(refused);
    const mixed: LookupAddress[] = [
      { address: '198.51.100.2', family: 4 },
      { address: '::1', family: 6 },
    ];
    await expect(lookupResult(publicLookup(down, answering(mixed)), true)).rejects.toMatchObject(refused);
    const remote: LookupAddress[] = [{ address: '198.51.100.2', family: 4 }];
    expect(await lookupResult(publicLookup(down, answering(remote)), true)).toEqual([remote, 4]);
    const missing: NodeJS.ErrnoException = Object.assign(new Error('not found'), { code: 'ENOTFOUND' });
    await expect(lookupResult(publicLookup(down, answering('', missing)), false)).rejects.toBe(missing);
    // the real system resolver: localhost is this machine
    await expect(lookupResult(publicLookup(down), false)).rejects.toMatchObject(refused);
    expect(['127.0.0.1', '127.255.0.9', '::1', '198.51.100.2', '2001:db8::1'].map(isLoopback)).toEqual([
      true,
      true,
      true,
      false,
      false,
    ]);
  });
});

describe('header forwarding', () => {
  it('keeps every end-to-end header with its case, order and repetitions', () => {
    const raw = ['Host', 'agent.dfx.swiss', 'Cookie', 'a=1', 'cookie', 'b=2', 'X-Custom', 'v', 'Accept', '*/*'];
    expect(forwardHeaders(raw)).toEqual(raw);
  });

  it('drops hop-by-hop headers, those Connection names and the given ones', () => {
    const raw = [
      'Connection',
      'keep-alive, X-Hop',
      'Keep-Alive',
      'timeout=5',
      'Transfer-Encoding',
      'chunked',
      'Upgrade',
      'websocket',
      'Proxy-Connection',
      'x',
      'TE',
      'trailers',
      'Trailer',
      'x',
      'Proxy-Authorization',
      'x',
      'Proxy-Authenticate',
      'x',
      'x-hop',
      'gone',
      'ETag',
      '"1"',
      'Set-Cookie',
      's=1',
      'odd',
    ];
    expect(forwardHeaders(raw, new Set(['etag']))).toEqual(['Set-Cookie', 's=1']);
  });
});

describe('HTTP/2 headers', () => {
  it('turns a rawHeaders list into lower-case names with repeated headers as lists', () => {
    expect(
      headerObject(['Content-Type', 'text/html', 'Set-Cookie', 'a=1', 'set-cookie', 'b=2', 'Set-Cookie', 'c=3']),
    ).toEqual({ 'content-type': 'text/html', 'set-cookie': ['a=1', 'b=2', 'c=3'] });
    expect(headerObject([])).toEqual({});
  });
});

describe('badge and routing', () => {
  it('adds the badge tags to the head, or in front of a page without one', () => {
    expect(withBadge('<head><title>t</title></head><body></body>')).toBe(
      `<head><title>t</title>${BADGE_TAGS}</head><body></body>`,
    );
    expect(withBadge('<p>x</p>')).toBe(`${BADGE_TAGS}<p>x</p>`);
    expect(BADGE_TAGS).toBe(
      '<link rel="stylesheet" href="/__local/badge.css"><script type="module" src="/__local/badge.js"></script>',
    );
  });

  it('reads files only inside the directory', () => {
    const dir = buildDir();
    expect(readIn(join(dir, 'assets'), '/start-A.js')?.toString()).toBe('console.log(1)');
    expect(readIn(join(dir, 'assets'), '/sub')).toBeNull();
    expect(readIn(join(dir, 'assets'), '/missing.js')).toBeNull();
    expect(readIn(join(dir, 'assets'), '/../build-manifest.json')).toBeNull();
    expect(readIn(join(dir, 'assets'), '/')).toBeNull();
  });

  it('serves the local build, the badge and the events, and sends everything else to the hub', () => {
    const dir = buildDir();
    const hub = { kind: 'hub' };
    expect(route('GET', '/assets/start-A.js?v=1', dir)).toEqual({
      kind: 'file',
      type: 'text/javascript; charset=utf-8',
      body: Buffer.from('console.log(1)'),
      cache: CACHE_ASSETS,
    });
    expect(route('HEAD', '/assets/font.bin', dir)).toMatchObject({ type: 'application/octet-stream' });
    expect(route('GET', '/build-manifest.json', dir)).toMatchObject({ type: 'application/json', cache: CACHE_INDEX });
    expect(route('GET', '/__local/badge.js', dir)).toMatchObject({
      type: 'text/javascript; charset=utf-8',
      body: readFileSync(join(BADGE_DIR, 'badge.js')),
      cache: CACHE_INDEX,
    });
    expect(route('GET', '/__local/badge.css', dir)).toMatchObject({ type: 'text/css; charset=utf-8' });
    expect(route('GET', EVENTS_PATH, dir)).toEqual({ kind: 'events' });
    for (const [method, url] of [
      ['POST', '/assets/start-A.js'],
      ['GET', '/assets/missing.js'],
      ['GET', '/assets/%2e%2e%2fbuild-manifest.json'],
      ['GET', '/assets/%E0%A4%A'],
      ['GET', '/'],
      ['GET', '/o/x/tasks'],
      ['GET', '/v1/config'],
      ['GET', '/agents.md'],
      ['GET', '/__local/other'],
      ['GET', '/index.html'],
    ] as const) {
      expect(route(method, url, dir), `${method} ${url}`).toEqual(hub);
    }
    expect(route('GET', '/build-manifest.json', scratch('empty'))).toEqual(hub);
  });
});

interface Answer {
  readonly status: number;
  readonly statusMessage: string;
  readonly rawHeaders: string[];
  readonly body: string;
}

describe('local server', () => {
  let hub: FakeHub | null = null;
  let local: LocalServer | null = null;
  let port = 0;

  afterEach(async () => {
    await hub?.close();
    await local?.close();
    hub = null;
    local = null;
  });

  async function start(fake: FakeHub, dir = buildDir()) {
    hub = fake;
    const tls = testCertificate();
    local = createLocalServer({ key: tls.key, cert: tls.cert, buildDir: dir, upstream: fake.upstream });
    await new Promise<void>((resolve) => local!.server.listen(0, '127.0.0.1', resolve));
    port = (local.server.address() as AddressInfo).port;
  }

  /** A request as the browser sends it: to agent.dfx.swiss, which the Chrome instance maps to the local server. */
  function send(method: string, path: string, headers: string[] = [], body?: string): Promise<Answer> {
    return new Promise((resolve, reject) => {
      const outgoing = httpsRequest(
        {
          hostname: HUB_HOST,
          port,
          lookup: loopback,
          ca: testCertificate().cert,
          method,
          path,
          agent: false,
          headers: ['Host', HUB_HOST, ...headers] as unknown as Record<string, string>,
        },
        (response) => {
          const chunks: Buffer[] = [];
          response.on('data', (chunk: Buffer) => chunks.push(chunk));
          response.on('end', () =>
            resolve({
              status: response.statusCode!,
              statusMessage: response.statusMessage!,
              rawHeaders: response.rawHeaders,
              body: Buffer.concat(chunks).toString('utf8'),
            }),
          );
          response.on('error', reject);
        },
      );
      outgoing.on('error', reject);
      outgoing.end(body);
    });
  }

  const header = (answer: Answer, name: string) => headerValues(answer.rawHeaders, name);

  it('serves local assets, the manifest and the badge with the hub security headers, HEAD without body', async () => {
    await start(await startFakeHub(() => expect.unreachable('local files never reach the hub')));
    const asset = await send('GET', '/assets/start-A.js');
    expect([asset.status, asset.body]).toEqual([200, 'console.log(1)']);
    for (const [name, value] of Object.entries(SECURITY_HEADERS)) expect(header(asset, name)).toEqual([value]);
    expect(header(asset, 'cache-control')).toEqual([CACHE_ASSETS]);
    expect(header(asset, 'content-type')).toEqual(['text/javascript; charset=utf-8']);
    const head = await send('HEAD', '/build-manifest.json');
    expect([head.status, head.body, header(head, 'content-length')]).toEqual([200, '', ['13']]);
    expect(header(head, 'cache-control')).toEqual([CACHE_INDEX]);
    const badge = await send('GET', '/__local/badge.css');
    expect(badge.body).toBe(readFileSync(join(BADGE_DIR, 'badge.css'), 'utf8'));
    expect(hub!.seen).toEqual([]);
  });

  it('forwards API requests with Host, SNI, cookies and headers unchanged, and the answer back unchanged', async () => {
    await start(
      await startFakeHub((_req, res, body) => {
        res.sendDate = false;
        res.writeHead(201, 'Made', [
          'Content-Type',
          'application/json',
          'Set-Cookie',
          'a=1; Secure; HttpOnly',
          'Set-Cookie',
          'b=2; Secure',
          'X-Hub',
          'yes',
          'Date',
          'Thu, 01 Jan 2026 00:00:00 GMT',
        ]);
        res.end(JSON.stringify({ echo: body }));
      }),
    );
    const answer = await send(
      'POST',
      '/v1/tasks?x=1',
      [
        'Cookie',
        'sid=1',
        'Cookie',
        'other=2',
        'X-Signature',
        'sig',
        'Origin',
        `https://${HUB_HOST}`,
        'Connection',
        'close',
      ],
      'payload',
    );
    expect([answer.status, answer.statusMessage, answer.body]).toEqual([201, 'Made', '{"echo":"payload"}']);
    expect(header(answer, 'set-cookie')).toEqual(['a=1; Secure; HttpOnly', 'b=2; Secure']);
    expect(header(answer, 'x-hub')).toEqual(['yes']);
    expect(header(answer, 'date')).toEqual(['Thu, 01 Jan 2026 00:00:00 GMT']);
    const [seen] = hub!.seen;
    expect(seen).toMatchObject({ method: 'POST', url: '/v1/tasks?x=1', servername: HUB_HOST, body: 'payload' });
    expect(header({ ...answer, rawHeaders: seen!.rawHeaders }, 'host')).toEqual([HUB_HOST]);
    expect(seen!.rawHeaders).toEqual(
      expect.arrayContaining(['Cookie', 'sid=1', 'Cookie', 'other=2', 'X-Signature', 'sig', 'Origin']),
    );
    expect(headerValues(seen!.rawHeaders, 'connection')).not.toContain('close');
  });

  /** An HTTP/2 connection to the local server, as Chrome opens one (ALPN h2). */
  function h2(): ClientHttp2Session {
    return http2Connect(`https://${HUB_HOST}:${port}`, { ca: testCertificate().cert, lookup: loopback });
  }

  /** One complete HTTP/2 request: its response headers and body. */
  function h2request(session: ClientHttp2Session, headers: OutgoingHttpHeaders) {
    return new Promise<{ headers: IncomingHttpHeaders; body: string }>((resolve, reject) => {
      const stream = session.request(headers);
      const chunks: Buffer[] = [];
      let answer: IncomingHttpHeaders = {};
      stream.on('response', (received) => (answer = received));
      stream.on('data', (chunk: Buffer) => chunks.push(chunk));
      stream.on('end', () => resolve({ headers: answer, body: Buffer.concat(chunks).toString('utf8') }));
      stream.on('error', reject);
      stream.end();
    });
  }

  it('speaks HTTP/2 to the page and HTTP/1.1 to the hub: Host from :authority, cookie fields joined', async () => {
    await start(
      await startFakeHub((req, res) => {
        if (req.url === '/') {
          res.writeHead(200, { 'Content-Type': 'text/html', 'Content-Security-Policy': "default-src 'none'" });
          return void res.end('hub page');
        }
        res.writeHead(201, 'Made', [
          'Content-Type',
          'application/json',
          'Set-Cookie',
          'a=1; Secure',
          'Set-Cookie',
          'b=2; Secure',
          'Connection',
          'keep-alive',
        ]);
        res.end('{"ok":true}');
      }),
    );
    const session = h2();
    const api = await h2request(session, {
      ':method': 'POST',
      ':path': '/v1/tasks?x=1',
      cookie: ['sid=1', 'other=2'],
      'x-signature': 'sig',
    });
    expect([api.headers[':status'], api.body]).toEqual([201, '{"ok":true}']);
    expect(api.headers['set-cookie']).toEqual(['a=1; Secure', 'b=2; Secure']);
    expect(api.headers.connection).toBeUndefined();
    const [seen] = hub!.seen;
    expect(seen).toMatchObject({ method: 'POST', url: '/v1/tasks?x=1', servername: HUB_HOST });
    expect(headerValues(seen!.rawHeaders, 'host')).toEqual([`${HUB_HOST}:${port}`]);
    expect(headerValues(seen!.rawHeaders, 'cookie')).toEqual(['sid=1; other=2']);
    expect(headerValues(seen!.rawHeaders, 'x-signature')).toEqual(['sig']);
    expect(seen!.rawHeaders.filter((name, index) => index % 2 === 0 && name.startsWith(':'))).toEqual([]);
    const page = await h2request(session, { ':path': '/' });
    expect([page.headers[':status'], page.body]).toEqual([200, withBadge(INDEX)]);
    expect(page.headers['content-security-policy']).toBe("default-src 'none'");
    expect(headerValues(hub!.seen[1]!.rawHeaders, 'cookie')).toEqual([]);
    session.close();
  });

  it('keeps more long-lived streams open than HTTP/1.1 allows per host, with requests still answered', async () => {
    let open = 0;
    await start(
      await startFakeHub(
        (req, res) => {
          if (req.url === '/v1/stream') {
            open += 1;
            res.writeHead(200, { 'Content-Type': 'text/event-stream' });
            return void res.write(': open\n\n');
          }
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end('{"ok":true}');
        },
        undefined,
        true,
      ),
    );
    const session = h2();
    // what eight tabs hold: the client's event stream each (and the rebuild events below)
    const streams = Array.from({ length: 8 }, () => session.request({ ':path': '/v1/stream' }));
    const rebuilds = Array.from({ length: 8 }, () => session.request({ ':path': EVENTS_PATH }));
    await Promise.all(
      [...streams, ...rebuilds].map((stream) => new Promise((resolve) => stream.once('data', resolve))),
    );
    expect(open).toBe(8);
    const answer = await h2request(session, { ':path': '/v1/config' });
    expect([answer.headers[':status'], answer.body]).toEqual([200, '{"ok":true}']);
    for (const stream of [...streams, ...rebuilds]) stream.close();
    session.close();
  });

  it('answers a page of the hub with the local index.html under the hub status and headers', async () => {
    await start(
      await startFakeHub((req, res) => {
        res.writeHead(req.url === '/nope' ? 404 : 200, {
          'Content-Type': 'text/html; charset=utf-8',
          'Content-Security-Policy': "default-src 'none'",
          'Cache-Control': 'no-cache',
          ETag: '"hub"',
          'Last-Modified': 'Thu, 01 Jan 2026 00:00:00 GMT',
          'Content-Encoding': 'identity',
        });
        res.end('<html>hub page</html>');
      }),
    );
    const expected = withBadge(INDEX);
    for (const path of ['/', '/o/x/tasks', '/nope']) {
      const answer = await send('GET', path);
      expect(answer.body).toBe(expected);
      expect(answer.status).toBe(path === '/nope' ? 404 : 200);
      expect(header(answer, 'content-security-policy')).toEqual(["default-src 'none'"]);
      expect(header(answer, 'cache-control')).toEqual(['no-cache']);
      expect(header(answer, 'content-length')).toEqual([String(Buffer.byteLength(expected))]);
      for (const name of ['etag', 'last-modified', 'content-encoding']) expect(header(answer, name)).toEqual([]);
    }
    const head = await send('HEAD', '/');
    expect([head.status, head.body]).toEqual([200, '']);
    // a page answer to another method stays the hub's
    expect((await send('POST', '/')).body).toBe('<html>hub page</html>');
  });

  it('passes answers without a content type and refuses the page while no local build exists', async () => {
    await start(
      await startFakeHub((req, res) => {
        if (req.url === '/empty') {
          res.writeHead(204);
          return void res.end();
        }
        res.writeHead(200, { 'Content-Type': 'text/html' });
        res.end('hub');
      }),
      buildDir(false),
    );
    expect((await send('GET', '/empty')).status).toBe(204);
    // what the hub itself answers without a build
    const missing = await send('GET', '/');
    expect([missing.status, missing.body]).toEqual([503, '{"error":"unavailable"}']);
    expect(header(missing, 'content-type')).toEqual(['application/json']);
  });

  it("answers the hub's unavailable when the hub cannot be reached and drops a client when it breaks off", async () => {
    const fake = await startFakeHub((req, res) => {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.write('{"partial":');
      // a hub that closes the connection, and one whose connection is reset (a broken network)
      setTimeout(() => (req.url === '/v1/closed' ? req.socket.destroy() : fake.reset()), 20);
    });
    await start(fake);
    await expect(send('GET', '/v1/closed')).rejects.toThrow();
    await expect(send('GET', '/v1/reset')).rejects.toThrow();
    await fake.close();
    const unreachable = await send('GET', '/v1/config');
    expect([unreachable.status, unreachable.body]).toEqual([503, UNAVAILABLE.toString()]);
    expect(header(unreachable, 'content-security-policy')).toEqual([SECURITY_HEADERS['Content-Security-Policy']]);
    expect(header(unreachable, 'cache-control')).toEqual(['no-store']);
  });

  it('ends the answer when the hub fails while the page still sends its body', async () => {
    await start(
      await startFakeHub(
        (req, res) => {
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.write('{');
          setTimeout(() => req.socket.destroy(), 30);
        },
        undefined,
        true,
      ),
    );
    const outcome = await new Promise<string>((resolve) => {
      const outgoing = httpsRequest(
        {
          hostname: HUB_HOST,
          port,
          lookup: loopback,
          ca: testCertificate().cert,
          method: 'POST',
          path: '/v1/upload',
          agent: false,
        },
        (response) => {
          response.resume();
          response.on('close', () => resolve(response.complete ? 'complete' : 'aborted'));
        },
      );
      outgoing.on('error', () => resolve('aborted'));
      outgoing.write('first');
      setTimeout(() => outgoing.end('last'), 200);
    });
    expect(outcome).toBe('aborted');
  });

  it('streams server-sent events and ends the hub stream when the page closes it', async () => {
    let hubClosed: () => void = () => {};
    const closed = new Promise<void>((resolve) => (hubClosed = resolve));
    await start(
      await startFakeHub((_req, res) => {
        res.writeHead(200, { 'Content-Type': 'text/event-stream' });
        res.write('event: hello\ndata: 1\n\n');
        res.on('close', () => hubClosed());
      }),
    );
    const first = await new Promise<string>((resolve) => {
      const outgoing = httpsRequest(
        { hostname: HUB_HOST, port, lookup: loopback, ca: testCertificate().cert, path: '/v1/stream', agent: false },
        (response) => response.once('data', (chunk: Buffer) => (resolve(chunk.toString()), outgoing.destroy())),
      );
      outgoing.end();
    });
    expect(first).toBe('event: hello\ndata: 1\n\n');
    await closed;
  });

  it('tells open pages about a new build', async () => {
    await start(await startFakeHub(() => expect.unreachable()));
    const received: string[] = [];
    const response = await new Promise<IncomingMessage>((resolve) => {
      httpsRequest(
        { hostname: HUB_HOST, port, lookup: loopback, ca: testCertificate().cert, path: EVENTS_PATH, agent: false },
        resolve,
      ).end();
    });
    expect(response.headers['content-type']).toBe('text/event-stream');
    const twoChunks = new Promise<void>((resolve) =>
      response.on('data', (chunk: Buffer) => {
        received.push(chunk.toString());
        if (received.join('').includes('rebuilt')) resolve();
      }),
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    local!.notify();
    await twoChunks;
    expect(received.join('')).toBe(': local build events\n\nevent: rebuilt\ndata: \n\n');
    response.destroy();
    await new Promise((resolve) => setTimeout(resolve, 50));
    local!.notify();
  });

  /** A raw TLS connection to the local server that sends `text` and collects what comes back. */
  function raw(text: string) {
    const tcp = netConnect({ host: '127.0.0.1', port });
    const socket: TLSSocket = connect({ socket: tcp, servername: HUB_HOST, ca: testCertificate().cert });
    const received: Buffer[] = [];
    socket.on('data', (chunk: Buffer) => received.push(chunk));
    socket.on('error', () => socket.destroy());
    tcp.on('error', () => tcp.destroy());
    const ended = new Promise<void>((resolve) => socket.on('close', () => resolve()));
    socket.write(text);
    const until = async (part: string) => {
      while (!Buffer.concat(received).toString().includes(part)) await new Promise((r) => setTimeout(r, 10));
    };
    return { socket, tcp, received: () => Buffer.concat(received).toString(), until, ended };
  }

  const UPGRADE = `GET /v1/socket HTTP/1.1\r\nHost: ${HUB_HOST}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Key: k\r\nCookie: sid=1\r\n\r\n`;

  it('forwards a WebSocket upgrade with its headers and joins both connections, early bytes included', async () => {
    const upgrades: string[][] = [];
    await start(
      await startFakeHub(
        () => expect.unreachable(),
        (req, socket) => {
          upgrades.push(req.rawHeaders);
          socket.write(
            'HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: a\r\n\r\nhello',
          );
          socket.on('data', (chunk: Buffer) => socket.write(`echo:${chunk}`));
        },
      ),
    );
    // bytes right after the request (the page's first frame) reach the hub once it switched protocols
    const client = raw(`${UPGRADE}early`);
    await client.until('echo:early');
    expect(client.received()).toMatch(/^HTTP\/1\.1 101 Switching Protocols\r\n/);
    expect(client.received()).toContain('Sec-WebSocket-Accept: a\r\n');
    expect(client.received()).toContain('hello');
    client.socket.write('ping');
    await client.until('echo:ping');
    expect(upgrades[0]).toEqual([
      'Host',
      HUB_HOST,
      'Connection',
      'Upgrade',
      'Upgrade',
      'websocket',
      'Sec-WebSocket-Key',
      'k',
      'Cookie',
      'sid=1',
    ]);
    // stopping the server ends an open WebSocket connection as well
    await local!.close();
    local = null;
    await client.ended;
  });

  it('forwards an upgrade without early bytes and ends the client when the hub closes', async () => {
    await start(
      await startFakeHub(
        () => expect.unreachable(),
        (_req, socket) => {
          socket.write('HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n');
          setTimeout(() => socket.end(), 20);
        },
      ),
    );
    const client = raw(UPGRADE);
    await client.ended;
    expect(client.received()).toBe(
      'HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n',
    );
  });

  it("returns a refused upgrade and answers the hub's unavailable when the hub is not reachable", async () => {
    const fake = await startFakeHub((_req, res) => {
      res.sendDate = false;
      res.writeHead(403, 'Forbidden', ['Content-Type', 'text/plain', 'Content-Length', '6']);
      res.end('denied');
    });
    await start(fake);
    const refused = raw(UPGRADE);
    await refused.ended;
    expect(refused.received()).toBe(
      'HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\nContent-Length: 6\r\nConnection: close\r\n\r\ndenied',
    );
    await fake.close();
    const unreachable = raw(UPGRADE);
    await unreachable.ended;
    expect(unreachable.received()).toBe(
      'HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\nContent-Length: 23\r\nConnection: close\r\n\r\n{"error":"unavailable"}',
    );
  });

  it('ends the upgrade request at the hub when the page connection breaks before the hub answered', async () => {
    let hubClosed: () => void = () => {};
    const closed = new Promise<void>((resolve) => (hubClosed = resolve));
    await start(
      await startFakeHub(
        () => expect.unreachable(),
        (_req, socket) => socket.on('close', () => hubClosed()),
      ),
    );
    const client = raw(UPGRADE);
    await new Promise((resolve) => setTimeout(resolve, 100));
    // bytes that are no TLS record make the server's TLS socket fail
    client.tcp.write('this is not a tls record');
    await closed;
  });
});
