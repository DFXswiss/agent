// Fixtures of the `npm run local` tests: scratch directories, one test certificate for the hub's host name and a
// fake hub (an HTTPS server on 127.0.0.1 that the local server reaches as `agent.dfx.swiss` through a test lookup).
// Nothing here reaches the real hub or any other service.
import { mkdirSync, mkdtempSync } from 'node:fs';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { createServer, type Server } from 'node:https';
import type { AddressInfo, Socket } from 'node:net';
import { join } from 'node:path';
import type { Duplex } from 'node:stream';
import type { TLSSocket } from 'node:tls';
import { ensureCertificate, HUB_HOST, type LocalCertificate } from '../../local/cert.ts';
import { publicLookup, type Upstream } from '../../local/proxy.ts';
import { WEB_DIR } from '../helpers';

export function scratch(name: string): string {
  const base = join(WEB_DIR, 'node_modules', '.tmp');
  mkdirSync(base, { recursive: true });
  return mkdtempSync(join(base, `${name}-`));
}

let certificate: LocalCertificate | null = null;

/** One certificate for `agent.dfx.swiss` per test file (openssl takes a moment). */
export function testCertificate(): LocalCertificate {
  certificate ??= ensureCertificate(scratch('local-tls'));
  return certificate;
}

/** Resolves every name to 127.0.0.1, as the public resolver would resolve the hub's name to the hub. */
export const loopback = publicLookup(async () => [{ address: '127.0.0.1', ttl: 300 }]);

export interface SeenRequest {
  readonly method: string;
  readonly url: string;
  readonly rawHeaders: string[];
  readonly servername: string | false | null;
  readonly body: string;
}

export interface FakeHub {
  readonly server: Server;
  readonly port: number;
  readonly upstream: Upstream;
  readonly seen: SeenRequest[];
  /** Resets every TCP connection (RST), as a broken network does. */
  reset(): void;
  close(): Promise<void>;
}

export type HubHandler = (req: IncomingMessage, res: ServerResponse, body: string) => void;

/**
 * An HTTPS server with the test certificate; `handler` answers each request after its body arrived, or at once
 * (with an empty body) when `early` is set.
 */
export async function startFakeHub(
  handler: HubHandler,
  upgrade?: (req: IncomingMessage, socket: Duplex, head: Buffer) => void,
  early = false,
): Promise<FakeHub> {
  const tls = testCertificate();
  const seen: SeenRequest[] = [];
  const server = createServer({ key: tls.key, cert: tls.cert }, (req, res) => {
    if (early) return handler(req, res, '');
    const chunks: Buffer[] = [];
    req.on('data', (chunk: Buffer) => chunks.push(chunk));
    req.on('end', () => {
      const body = Buffer.concat(chunks).toString('utf8');
      seen.push({
        method: req.method!,
        url: req.url!,
        rawHeaders: req.rawHeaders,
        servername: (req.socket as TLSSocket).servername,
        body,
      });
      handler(req, res, body);
    });
  });
  if (upgrade) server.on('upgrade', upgrade);
  // upgraded connections leave the server's bookkeeping; close() ends them too
  const sockets = new Set<TLSSocket>();
  server.on('secureConnection', (socket: TLSSocket) => {
    sockets.add(socket);
    socket.on('close', () => sockets.delete(socket));
  });
  // the TCP connections below TLS, for a reset like a broken network
  const tcp = new Set<Socket>();
  server.on('connection', (socket: Socket) => {
    tcp.add(socket);
    socket.on('close', () => tcp.delete(socket));
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = (server.address() as AddressInfo).port;
  return {
    server,
    port,
    upstream: { hostname: HUB_HOST, port, lookup: loopback, ca: tls.cert },
    seen,
    reset: () => {
      for (const socket of tcp) socket.resetAndDestroy();
    },
    close: () =>
      new Promise((resolve) => {
        for (const socket of sockets) socket.destroy();
        server.closeAllConnections();
        server.close(() => resolve());
      }),
  };
}

/** The values of header `name` (any case) in a `rawHeaders` list, in order. */
export function headerValues(raw: readonly string[], name: string): string[] {
  const values: string[] = [];
  for (let i = 0; i + 1 < raw.length; i += 2)
    if (raw[i]!.toLowerCase() === name.toLowerCase()) values.push(raw[i + 1]!);
  return values;
}
