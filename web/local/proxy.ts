// The local HTTPS server of `npm run local` (docs/platform/runbooks/local-development-and-tests.md section 4). It
// serves the local build's `/assets/…` and `/build-manifest.json` and forwards every other request – API calls,
// streams, WebSocket upgrades, `/agents.md` – unchanged to the real hub. When the hub answers with its page (the
// `text/html` of an SPA route or of its not-found page), the body becomes the local `index.html` while the hub's own
// status and headers (CSP and the other security headers) stay: the local page runs under exactly the headers the hub
// sends. The LOCAL BUILD badge (`/__local/…`) is added to that page here, so it never is part of a build.
import { lookup as systemLookup, type LookupAddress, type LookupOptions } from 'node:dns';
import { readFileSync } from 'node:fs';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { createServer, request, type RequestOptions, type Server } from 'node:https';
import { BlockList, isIPv6, type LookupFunction } from 'node:net';
import { extname, join, resolve, sep } from 'node:path';
import { pipeline, type Duplex } from 'node:stream';
import { fileURLToPath } from 'node:url';
import { MANIFEST_FILE } from '../build/manifest.ts';
import { CACHE_ASSETS, CACHE_INDEX, SECURITY_HEADERS } from '../e2e/fixtures/headers.ts';
import { TYPES } from '../e2e/fixtures/server.ts';

export const LOCAL_PREFIX = '/__local/';
export const EVENTS_PATH = `${LOCAL_PREFIX}events`;
/** The build manifest under the name the build writes it (the hub's route is the same). */
export const MANIFEST_PATH = `/${MANIFEST_FILE}`;
export const BADGE_DIR = fileURLToPath(new URL('./badge/', import.meta.url));
export const BADGE_FILES: Readonly<Record<string, string>> = {
  [`${LOCAL_PREFIX}badge.js`]: 'badge.js',
  [`${LOCAL_PREFIX}badge.css`]: 'badge.css',
};
export const BADGE_TAGS =
  `<link rel="stylesheet" href="${LOCAL_PREFIX}badge.css">` +
  `<script type="module" src="${LOCAL_PREFIX}badge.js"></script>`;

/** Hop-by-hop headers (RFC 9110 section 7.6.1) end at each connection; everything else is passed on unchanged. */
export const HOP_BY_HOP = new Set([
  'connection',
  'keep-alive',
  'proxy-connection',
  'proxy-authenticate',
  'proxy-authorization',
  'te',
  'trailer',
  'transfer-encoding',
  'upgrade',
]);
/** Headers of the hub's page that describe its body, which the local page replaces. */
export const PAGE_BODY_HEADERS = new Set(['content-length', 'content-encoding', 'etag', 'last-modified', 'digest']);

/** The hub as the server reaches it: its name (Host and SNI), port, address lookup and trusted CAs. */
export interface Upstream {
  readonly hostname: string;
  readonly port: number;
  readonly lookup: LookupFunction;
  /** Trusted CA certificates; absent: the system's. */
  readonly ca?: string;
}

/** An IPv4 address with its time to live in seconds (`resolve4` with `ttl: true`). */
export interface Address {
  readonly address: string;
  readonly ttl: number;
}

export type Resolve4 = (hostname: string) => Promise<Address[]>;

const LOOPBACK = new BlockList();
LOOPBACK.addSubnet('127.0.0.0', 8, 'ipv4');
LOOPBACK.addAddress('::1', 'ipv6');

/** Whether `address` is this machine (127.0.0.0/8 or ::1). */
export const isLoopback = (address: string): boolean => LOOPBACK.check(address, isIPv6(address) ? 'ipv6' : 'ipv4');

type LookupCallback = Parameters<LookupFunction>[2];

/**
 * `callback` for an answer of the system resolver, refusing an address of this machine: a hosts entry or a local DNS
 * override of the hub's name (an older setup) would otherwise make the local server forward to itself.
 */
export function refuseLoopback(hostname: string, callback: LookupCallback): LookupCallback {
  return (error, address, family) => {
    if (error) return callback(error, address, family);
    const addresses = typeof address === 'string' ? [address] : address.map((entry) => entry.address);
    if (!addresses.some(isLoopback)) return callback(null, address, family);
    const loop: NodeJS.ErrnoException = new Error(`${hostname} resolves to this machine; remove its hosts entry`);
    loop.code = 'ELOOP';
    callback(loop, address, family);
  };
}

/**
 * A `lookup` for the connections to the hub: the first IPv4 address from `resolve4` (public DNS), kept for its time to
 * live. When the public resolver fails once (a network that blocks it), the system resolver answers from then on, and
 * an address of this machine from it is refused. Public DNS first, because it cannot see a hosts entry of the hub's
 * name; the name mapping of `npm run local` exists only inside its Chrome.
 */
export function publicLookup(
  resolve4: Resolve4,
  fallback: LookupFunction = systemLookup,
  now: () => number = Date.now,
): LookupFunction {
  const cache = new Map<string, { readonly address: string; readonly until: number }>();
  let publicFailed = false;
  return (hostname: string, options: LookupOptions, callback: LookupCallback) => {
    const answer = (address: string) => {
      const all: LookupAddress[] = [{ address, family: 4 }];
      return options.all ? callback(null, all) : callback(null, address, 4);
    };
    const system = () => fallback(hostname, options, refuseLoopback(hostname, callback));
    const cached = cache.get(hostname);
    if (cached && cached.until > now()) return answer(cached.address);
    if (publicFailed) return system();
    resolve4(hostname).then(
      ([record]) => {
        if (record === undefined) return system();
        cache.set(hostname, { address: record.address, until: now() + record.ttl * 1000 });
        return answer(record.address);
      },
      () => {
        publicFailed = true;
        system();
      },
    );
  };
}

/** `raw` (a `rawHeaders` list) without the hop-by-hop headers, those the `Connection` header names and `drop`. */
export function forwardHeaders(raw: readonly string[], drop: ReadonlySet<string> = new Set()): string[] {
  const named = new Set<string>();
  for (let i = 0; i + 1 < raw.length; i += 2) {
    if (raw[i]!.toLowerCase() !== 'connection') continue;
    for (const name of raw[i + 1]!.split(',')) named.add(name.trim().toLowerCase());
  }
  const kept: string[] = [];
  for (let i = 0; i + 1 < raw.length; i += 2) {
    const name = raw[i]!.toLowerCase();
    if (!HOP_BY_HOP.has(name) && !named.has(name) && !drop.has(name)) kept.push(raw[i]!, raw[i + 1]!);
  }
  return kept;
}

/** `html` with the LOCAL BUILD badge in its head. */
export function withBadge(html: string): string {
  return html.includes('</head>') ? html.replace('</head>', `${BADGE_TAGS}</head>`) : `${BADGE_TAGS}${html}`;
}

export type Route =
  | { readonly kind: 'file'; readonly type: string; readonly body: Buffer; readonly cache: string }
  | { readonly kind: 'events' }
  | { readonly kind: 'hub' };

/** The bytes of the file `path` names inside `dir`; null for a path that leaves `dir`, is missing or is no file. */
export function readIn(dir: string, path: string): Buffer | null {
  const root = resolve(dir);
  const full = resolve(root, `.${path}`);
  if (!full.startsWith(root + sep)) return null;
  try {
    return readFileSync(full);
  } catch {
    return null;
  }
}

const file = (path: string, body: Buffer | null, cache: string): Route =>
  body ? { kind: 'file', type: TYPES[extname(path)] ?? 'application/octet-stream', body, cache } : { kind: 'hub' };

/**
 * What answers `method` `url`: a file of the local build (assets, build manifest) or of the badge, the rebuild
 * events, or the hub. A file the local build does not have goes to the hub, which answers as it always does.
 */
export function route(method: string, url: string, buildDir: string): Route {
  if (method !== 'GET' && method !== 'HEAD') return { kind: 'hub' };
  let path: string;
  try {
    path = decodeURIComponent(new URL(url, 'https://localhost').pathname);
  } catch {
    return { kind: 'hub' };
  }
  if (path === EVENTS_PATH) return { kind: 'events' };
  const badge = BADGE_FILES[path];
  if (badge) return file(badge, readIn(BADGE_DIR, `/${badge}`), CACHE_INDEX);
  if (path === MANIFEST_PATH) return file(path, readIn(buildDir, path), CACHE_INDEX);
  if (!path.startsWith('/assets/')) return { kind: 'hub' };
  return file(path, readIn(join(buildDir, 'assets'), path.slice('/assets'.length)), CACHE_ASSETS);
}

/**
 * The hub's own answer when it cannot serve (`503` with `{"error":"unavailable"}`, agent_hub/errors.py; also its page
 * without a build): the client shows its existing text for that code.
 */
export const UNAVAILABLE = Buffer.from('{"error":"unavailable"}');

/** A local answer with the hub's security headers (Node sends no body to a HEAD request). */
function sendLocal(res: ServerResponse, status: number, type: string, cache: string, body: Buffer) {
  res.writeHead(status, {
    ...SECURITY_HEADERS,
    'Content-Type': type,
    'Cache-Control': cache,
    'Content-Length': String(body.length),
  });
  res.end(body);
}

const unavailable = (res: ServerResponse) => sendLocal(res, 503, 'application/json', 'no-store', UNAVAILABLE);

const isPage = (response: IncomingMessage): boolean =>
  /^text\/html\b/i.test(String(response.headers['content-type'] ?? ''));

/** How a connection reaches the hub: its name for SNI and Host, its address through `lookup`, and its CAs. */
export function connectOptions(upstream: Upstream): RequestOptions {
  return {
    hostname: upstream.hostname,
    port: upstream.port,
    servername: upstream.hostname,
    lookup: upstream.lookup,
    ...(upstream.ca === undefined ? {} : { ca: upstream.ca }),
  };
}

function target(upstream: Upstream, req: IncomingMessage, headers: string[]): RequestOptions {
  return {
    ...connectOptions(upstream),
    method: req.method,
    path: req.url,
    headers: headers as unknown as RequestOptions['headers'],
  };
}

export interface LocalServerOptions {
  readonly key: string;
  readonly cert: string;
  readonly buildDir: string;
  readonly upstream: Upstream;
}

export interface LocalServer {
  readonly server: Server;
  /** Tells every open page that a new build is on disk (the badge script reloads it). */
  notify(): void;
  /** Ends every connection, upgraded ones included, and stops listening. */
  close(): Promise<void>;
}

/** The end of a joined pair of streams needs nothing more: `pipeline` destroys both on an error. */
const done = () => {};

export function createLocalServer({ key, cert, buildDir, upstream }: LocalServerOptions): LocalServer {
  const listeners = new Set<ServerResponse>();
  const upgraded = new Set<Duplex>();

  function page(): Buffer | null {
    try {
      return Buffer.from(withBadge(readFileSync(join(buildDir, 'index.html'), 'utf8')));
    } catch {
      return null;
    }
  }

  function forward(req: IncomingMessage, res: ServerResponse) {
    const unreachable = () => unavailable(res);
    const outgoing = request(target(upstream, req, forwardHeaders(req.rawHeaders)), (response) => {
      // from here on the hub's answer is on its way; a failure ends it (pipeline below)
      outgoing.off('error', unreachable).on('error', done);
      res.sendDate = false;
      const status = response.statusCode!;
      if ((req.method === 'GET' || req.method === 'HEAD') && isPage(response)) {
        response.resume();
        const body = page();
        // no local build yet: what the hub answers without a build
        if (!body) return unavailable(res);
        const headers = forwardHeaders(response.rawHeaders, PAGE_BODY_HEADERS);
        res.writeHead(status, response.statusMessage, [...headers, 'Content-Length', String(body.length)]);
        return void res.end(body);
      }
      res.writeHead(status, response.statusMessage, forwardHeaders(response.rawHeaders));
      // a hub that breaks off ends the answer to the page as well
      pipeline(response, res, done);
    });
    outgoing.on('error', unreachable);
    // a stream the page closes ends at the hub as well
    res.on('close', () => {
      if (!res.writableFinished) outgoing.destroy();
    });
    req.pipe(outgoing);
  }

  function events(res: ServerResponse) {
    res.writeHead(200, { ...SECURITY_HEADERS, 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
    res.write(': local build events\n\n');
    listeners.add(res);
    res.on('close', () => listeners.delete(res));
  }

  const server = createServer({ key, cert }, (req, res) => {
    const where = route(req.method!, req.url!, buildDir);
    if (where.kind === 'events') return events(res);
    if (where.kind === 'hub') return forward(req, res);
    sendLocal(res, 200, where.type, where.cache, where.body);
  });
  // streams of the hub stay open as long as the page wants them
  server.requestTimeout = 0;
  server.timeout = 0;
  server.on('upgrade', (req: IncomingMessage, socket: Duplex, head: Buffer) => forwardUpgrade(req, socket, head));

  /** A WebSocket (or other) upgrade: the request goes to the hub unchanged, then both connections are joined. */
  function forwardUpgrade(req: IncomingMessage, socket: Duplex, head: Buffer) {
    const outgoing = request(target(upstream, req, [...req.rawHeaders]));
    const statusLine = (response: IncomingMessage) => `HTTP/1.1 ${response.statusCode} ${response.statusMessage}\r\n`;
    const lines = (raw: readonly string[]) =>
      raw.reduce((text, value, index) => (index % 2 ? `${text}${value}\r\n` : `${text}${value}: `), '');
    upgraded.add(socket);
    socket.on('close', () => upgraded.delete(socket));
    // a page that goes away before the hub answered ends the request at the hub
    socket.on('error', () => outgoing.destroy());
    outgoing.on('upgrade', (response, hub: Duplex, hubHead: Buffer) => {
      socket.write(`${statusLine(response)}${lines(response.rawHeaders)}\r\n`);
      if (hubHead.length) socket.write(hubHead);
      if (head.length) hub.write(head);
      // either side that ends or fails ends the other
      socket.on('close', () => hub.destroy());
      hub.on('close', () => socket.destroy());
      pipeline(hub, socket, done);
      pipeline(socket, hub, done);
    });
    // the hub refused the upgrade: its answer goes back, then the connection ends
    outgoing.on('response', (response) => {
      socket.write(
        `${statusLine(response)}${lines([...forwardHeaders(response.rawHeaders), 'Connection', 'close'])}\r\n`,
      );
      response.pipe(socket);
    });
    outgoing.on('error', () => {
      const headers = ['Content-Type', 'application/json', 'Content-Length', String(UNAVAILABLE.length)];
      socket.end(`HTTP/1.1 503 Service Unavailable\r\n${lines([...headers, 'Connection', 'close'])}\r\n${UNAVAILABLE}`);
    });
    outgoing.end();
  }

  return {
    server,
    notify() {
      for (const res of listeners) res.write('event: rebuilt\ndata: \n\n');
    },
    close() {
      for (const socket of upgraded) socket.destroy();
      server.closeAllConnections();
      return new Promise((resolve) => server.close(() => resolve()));
    },
  };
}
