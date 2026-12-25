// The only way out of the Node processes of a run against a running system (07-testing.md section 6.1): `passOn` sends one
// checked read on a connection of its own and measures it. `closeNetwork` closes every other TCP and TLS connection of
// the process at `net.Socket#connect`, which http, https, `fetch`, `WebSocket` and Playwright's own request client use;
// Playwright reaches its browser and its runner over pipes.
import http from 'node:http';
import https from 'node:https';
import net from 'node:net';
import zlib from 'node:zlib';
import { devices } from '@playwright/test';
import { noteRequest } from './environment-pace.ts';
import { refusal, type Answer, type EnvironmentRun } from './test-environments.ts';

/** What a request names that the browser did not send itself: the run's own browser (playwright.environments.config.ts). */
export const USER_AGENT = devices['Desktop Chrome'].userAgent;

export class Refused extends Error {}
export class TimedOut extends Error {}

let passing = false;
let closed = false;

/** Refuses every connection `passOn` does not open itself; `onRefused` gets where it was going. */
export function closeNetwork(onRefused: (target: string) => void): void {
  if (closed) return;
  closed = true;
  const connect = net.Socket.prototype.connect as (this: net.Socket, ...args: unknown[]) => net.Socket;
  net.Socket.prototype.connect = function guarded(this: net.Socket, ...args: unknown[]) {
    if (passing) return connect.apply(this, args);
    const [first] = args.flat() as [{ host?: string; port?: number; path?: string } | number | string];
    const target =
      typeof first === 'object' ? (first.path ?? `${first.host ?? 'localhost'}:${first.port}`) : `${first}`;
    onRefused(target);
    throw new Refused(`Blocked a connection to ${target}: only the request guard sends requests`);
  } as typeof net.Socket.prototype.connect;
}

const DECODERS: Record<string, (body: Buffer) => Buffer> = {
  gzip: zlib.gunzipSync,
  deflate: zlib.inflateSync,
  br: zlib.brotliDecompressSync,
};
/** Headers of one connection, never passed on; the body handed on is decoded. */
const HOP_HEADERS = ['connection', 'keep-alive', 'transfer-encoding', 'content-length', 'content-encoding', 'host'];

/** Sends one read of the run's allowed list and measures it; never follows a redirect. */
export function passOn(
  run: EnvironmentRun,
  method: string,
  url: string,
  given: Record<string, string> = {},
): Promise<Answer> {
  const reason = refusal(run, method, url);
  if (reason !== null) return Promise.reject(new Refused(reason));
  const headers = Object.fromEntries(
    Object.entries(given).filter(([name]) => !name.startsWith(':') && !HOP_HEADERS.includes(name.toLowerCase())),
  );
  headers['user-agent'] ??= USER_AGENT;
  headers['accept-encoding'] = Object.keys(DECODERS).join(', ');
  noteRequest(run, url);
  return new Promise((resolve, reject) => {
    const start = Date.now();
    const began = performance.now();
    let connected: number | null = null;
    let sent: number | null = null;
    const receive = (response: http.IncomingMessage) => {
      const first = performance.now();
      const chunks: Buffer[] = [];
      response.on('data', (chunk: Buffer) => chunks.push(chunk));
      response.on('error', reject);
      response.on('end', () => {
        const end = performance.now();
        const raw = Buffer.concat(chunks);
        try {
          resolve({
            status: response.statusCode!,
            headers: Object.fromEntries(
              Object.entries(response.headers)
                .filter(([name]) => !HOP_HEADERS.includes(name))
                .map(([name, value]) => [name, Array.isArray(value) ? value.join('\n') : value!]),
            ),
            // the answer to a HEAD names an encoding but has no body
            body: raw.length > 0 ? (DECODERS[response.headers['content-encoding'] ?? '']?.(raw) ?? raw) : raw,
            size: raw.length,
            start,
            connect: connected === null ? null : connected - began,
            wait: sent === null ? null : first - sent,
            download: end - first,
            total: end - began,
          });
        } catch (error) {
          reject(error);
        }
      });
    };
    const secure = url.startsWith('https:');
    // `agent: false` opens the connection inside this call, so exactly it passes
    passing = true;
    let outgoing: http.ClientRequest;
    try {
      outgoing = (secure ? https : http).request(
        url,
        { method, headers, agent: false, timeout: run.timeoutMs },
        receive,
      );
    } finally {
      passing = false;
    }
    outgoing.on('socket', (socket) =>
      socket.once(secure ? 'secureConnect' : 'connect', () => (connected = performance.now())),
    );
    outgoing.on('finish', () => (sent = performance.now()));
    outgoing.on('timeout', () => outgoing.destroy(new TimedOut(`no answer within ${run.timeoutMs} ms`)));
    outgoing.on('error', reject);
    outgoing.end();
  });
}
