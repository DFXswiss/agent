// One connection of the browser terminal to a session's Claude Code (KONZEPT E-56 change of 2026-12-04, ADR-647): the
// same way as the local window of ADR-544, with the page in the place of the agent tool and of the person's `ssh`.
//
// 1. The session's device must offer the terminal (`FEATURE` in `GET /v1/me/devices`), else `no_terminal`.
// 2. The page makes the Ed25519 key of this connection (`ssh/key.ts`, non-extractable) and sends the device request
//    `terminal.attach {session, window, public_key}` (sealed to the device, signed by the user; slot = the window, so
//    a reconnect of the same view replaces its former connection).
// 3. The device answers `{step: "terminal", key, host_key}` (sealed to the user, signed by the device, checked by
//    `requests/client.ts`): the tunnel key and the VM's SSH host key. `failed` names why there is no terminal; no
//    answer within `START_MS` is `timeout`.
// 4. The page joins the tunnel at the hub, `GET /v1/sessions/{session}/terminal/{request}` as a WebSocket whose
//    upgrade the session key signs (`SignedClient.upgradeProtocols`). The hub checks the person's right and pairs the
//    two ends; its first message `{"type":"paired","session","access"}` must name this session (`refused` otherwise).
// 5. Inside the tunnel's records (`tunnel.ts`: AES-GCM under the tunnel key, numbered) the page's SSH client
//    (`ssh/client.ts`) talks to the `sshd` of the VM and accepts no host key but the one of step 3. The hub and the
//    runner relay ciphertext only; nothing of the stream is stored anywhere (KONZEPT E-46).
//
// How it ends (`ended`, once): `closed` (detached, the program ended, the view closed), the SSH client's failures
// (`host_key`, `auth`, `protocol`, `rekey`), `refused` (the hub closed the open tunnel for the person's rights at its
// recheck every minute, close code 1008, or its pairing message was not for this session), `not_joined` (the socket
// closed before the pairing: the hub refuses a person without the right before it accepts the upgrade, which a
// browser cannot tell from a hub it does not reach), `lost` (the socket went after the pairing), `broken` (a record
// did not open), the device's failure code or the reason of its final answer, `timeout`, or the code of a refused
// request. Once the tunnel is paired the device's answers are read no more. A person with `read` access watches:
// nothing typed is sent.
import { b64uDecode } from '../encoding/b64u';
import type { SignedClient } from '../net/signedFetch';
import { isRecord } from '../registry';
import { REQUEST_FAILED, type ResponseBody } from '../requests/bodies';
import {
  eligibleDevices,
  prepareRequest,
  RequestError,
  requestErrorCode,
  type RequestsContext,
  type RequestView,
  submitRequest,
} from '../requests/client';
import { ended, watchRequest } from '../requests/watch';
import { SshClient } from '../ssh/client';
import { type ConnectionKey, connectionKey, publicBlob } from '../ssh/key';
import { SshError } from '../ssh/wire';
import { CHUNK, ClientTunnel } from './tunnel';

/** The feature a device announces when its runner offers the terminal (`agent_platform.terminal.FEATURE`). */
export const FEATURE = 'terminal';
/** The user of the VM's `sshd` (`agent_guest.attach`: only root, only the forced command). */
export const USER = 'root';
export const TERM = 'xterm-256color';
/** How long the device may take until the pane is there (it wakes a suspended session first, up to 180 s). */
export const START_MS = 240_000;
/** The close code of a tunnel the hub refuses or ends for the person's rights. */
export const POLICY_VIOLATION = 1008;

export type Access = 'read' | 'write';

export type AttachState =
  | { readonly step: 'requesting' }
  | { readonly step: 'connecting' }
  | { readonly step: 'attached'; readonly access: Access }
  | { readonly step: 'ended'; readonly reason: string };

/** The part of a browser's `WebSocket` the tunnel uses. */
export interface TunnelSocket {
  binaryType: string;
  onmessage: ((event: { readonly data: unknown }) => void) | null;
  onclose: ((event: { readonly code: number }) => void) | null;
  send(data: Uint8Array<ArrayBuffer>): void;
  close(): void;
}

export interface AttachEnv {
  readonly context: RequestsContext;
  readonly client: Pick<SignedClient, 'upgradeProtocols'>;
  /** Opens the WebSocket (`new WebSocket(url, protocols)`). */
  readonly socket: (url: string, protocols: string[]) => TunnelSocket;
  /** The hub's WebSocket origin (`wss://host`). */
  readonly origin: string;
  readonly timer?: {
    readonly start: (run: () => void, ms: number) => unknown;
    readonly stop: (handle: unknown) => void;
  };
}

export interface AttachInput {
  readonly session: string;
  /** The device the session runs on. */
  readonly device: string;
  /** The view's own ID (a UUIDv7): the slot of its connections. */
  readonly window: string;
  readonly cols: number;
  readonly rows: number;
}

export interface AttachHandlers {
  readonly onState: (state: AttachState) => void;
  /** Output of the terminal, in order. */
  readonly onData: (bytes: Uint8Array) => void;
}

export interface Attachment {
  /** Typed or pasted bytes; false when they are not taken (not attached, read access, too much waits). */
  write(data: Uint8Array): boolean;
  resize(cols: number, rows: number): void;
  /** Ends the connection (`closed`). */
  close(): void;
}

/** The access the hub names in its pairing message for `session`; null for anything else. */
export function pairedAccess(message: string, session: string): Access | null {
  let found: unknown;
  try {
    found = JSON.parse(message);
  } catch {
    return null;
  }
  if (!isRecord(found) || found.type !== 'paired' || found.session !== session) return null;
  return found.access === 'read' || found.access === 'write' ? found.access : null;
}

/** The verified answers of the device, oldest first. */
function answers(view: RequestView): ResponseBody[] {
  return view.responses.flatMap((item) => (item.status === 'verified' ? [item.body] : []));
}

const failureCode = (error: unknown): string => (error instanceof SshError ? error.reason : requestErrorCode(error));

/** What the device granted for one request: the tunnel key and the VM's host key of its sealed answer. */
export interface Granted {
  readonly requestId: string;
  /** The key of this connection, whose public line the request named. */
  readonly key: ConnectionKey;
  /** b64u of the 32 bytes of the tunnel key. */
  readonly tunnelKey: string;
  /** The VM's SSH host key as a public line. */
  readonly hostKey: string;
}

/** What the first steps of a connection work with. */
interface Steps {
  readonly end: (reason: string) => void;
  /** Joins the tunnel of the granted request (once; a second grant is ignored). */
  readonly open: (granted: Granted) => void;
  readonly over: () => boolean;
  /** Names how to stop waiting for the device's answers when the connection ends. */
  readonly watching: (stop: () => void) => void;
}

/** One connection: `begin` runs the steps up to the device's grant, the rest is the tunnel and SSH. */
function connect(
  env: Omit<AttachEnv, 'context'>,
  input: Omit<AttachInput, 'device' | 'window'>,
  handlers: AttachHandlers,
  begin: (steps: Steps) => Promise<void>,
): Attachment {
  const timer = env.timer ?? {
    start: (run: () => void, ms: number) => setTimeout(run, ms),
    stop: (handle: unknown) => clearTimeout(handle as ReturnType<typeof setTimeout>),
  };
  let over = false;
  let opened = false;
  let stopWatch = (): void => undefined;
  let socket: TunnelSocket | null = null;
  let ssh: SshClient | null = null;
  let access: Access | null = null;
  let size = { cols: input.cols, rows: input.rows };

  const end = (reason: string): void => {
    if (over) return;
    over = true;
    timer.stop(deadline);
    stopWatch();
    ssh?.close();
    socket?.close();
    handlers.onState({ step: 'ended', reason });
  };
  const deadline = timer.start(() => {
    if (!opened) end('timeout');
  }, START_MS);

  const open = async ({ requestId, key, tunnelKey, hostKey: hostLine }: Granted): Promise<void> => {
    handlers.onState({ step: 'connecting' });
    const hostKey = publicBlob(hostLine);
    const tunnel = await ClientTunnel.create(b64uDecode(tunnelKey), requestId);
    const target = `/v1/sessions/${input.session}/terminal/${requestId}`;
    const protocols = await env.client.upgradeProtocols(target);
    if (over) return;
    const made = env.socket(env.origin + target, protocols);
    socket = made;
    made.binaryType = 'arraybuffer';
    let outbound: Promise<void> = Promise.resolve();
    let inbound: Promise<void> = Promise.resolve();
    const send = (bytes: Uint8Array): void => {
      for (let at = 0; at < bytes.length; at += CHUNK) {
        const record = tunnel.seal(bytes.subarray(at, at + CHUNK)); // numbered now, sent in this order
        outbound = outbound.then(async () => made.send(await record)).catch(() => end('lost'));
      }
    };
    made.onclose = (event) => end(ssh === null ? 'not_joined' : event.code === POLICY_VIOLATION ? 'refused' : 'lost');
    made.onmessage = (event) => {
      if (typeof event.data === 'string') {
        access = ssh === null ? pairedAccess(event.data, input.session) : null;
        if (access === null) return end('refused');
        const granted = access;
        // from here on the tunnel itself says how the connection ends: the device's answers are read no more (a
        // watch reads the hub every few seconds, and a connection may last twelve hours)
        stopWatch();
        ssh = new SshClient(
          { hostKey, key, user: USER, term: TERM, cols: size.cols, rows: size.rows },
          {
            send,
            onData: handlers.onData,
            onReady: () => handlers.onState({ step: 'attached', access: granted }),
            onEnd: end,
          },
        );
        return ssh.start();
      }
      const paired = ssh;
      if (paired === null) return end('refused');
      const record = tunnel.open(new Uint8Array(event.data as ArrayBuffer)); // numbered now, worked off in this order
      inbound = inbound
        .then(async () => {
          const chunk = await record;
          if (chunk.length === 0) end('closed');
          else await paired.receive(chunk);
        })
        .catch(() => end('broken'));
    };
  };

  const steps: Steps = {
    end,
    over: () => over,
    watching: (stop) => (stopWatch = stop),
    open: (granted) => {
      if (opened) return;
      opened = true;
      open(granted).catch((error: unknown) => end(failureCode(error)));
    },
  };
  begin(steps).catch((error: unknown) => end(failureCode(error)));

  return {
    write: (data) => access === 'write' && ssh !== null && ssh.write(data),
    resize: (cols, rows) => {
      size = { cols, rows };
      ssh?.resize(cols, rows);
    },
    close: () => end('closed'),
  };
}

/** Starts one connection (module comment). */
export function attach(env: AttachEnv, input: AttachInput, handlers: AttachHandlers): Attachment {
  return connect(env, input, handlers, async (steps) => {
    handlers.onState({ step: 'requesting' });
    const device = (await eligibleDevices(env.context)).find((item) => item.device_id === input.device);
    if (device?.features?.includes(FEATURE) !== true) throw new RequestError('no_terminal');
    const key = await connectionKey();
    const body = { session: input.session, window: input.window, public_key: key.line };
    const request = { device: input.device, kind: 'terminal.attach', body, slot: input.window } as const;
    const prepared = await prepareRequest(env.context, request);
    await submitRequest(env.context, prepared);
    if (steps.over()) return;
    const onView = (view: RequestView): void => {
      const found = answers(view);
      const failed = found.find((answer) => answer.step === 'failed');
      const done = found.find((answer) => answer.step === 'done');
      const terminal = found.find((answer) => answer.step === 'terminal');
      if (failed !== undefined) steps.end(failed.code);
      else if (done !== undefined)
        steps.end(done.reason!); // a `done` of this kind names its reason (`bodies.ts`)
      else if (ended(view)) steps.end(view.state === 'expired' ? 'timeout' : REQUEST_FAILED);
      else if (terminal !== undefined)
        steps.open({ requestId: view.id, key, tunnelKey: terminal.key, hostKey: terminal.host_key });
    };
    steps.watching(watchRequest(env.context, prepared, { onView }));
  });
}

/**
 * Steps 4 and 5 alone, for a request the device granted already: the tunnel and SSH. The end-to-end test of the
 * browser terminal uses it (`web/e2e/terminal/`), where the test in the person's place sends the sealed request.
 */
export function attachGranted(
  env: Omit<AttachEnv, 'context'>,
  input: Omit<AttachInput, 'device' | 'window'>,
  handlers: AttachHandlers,
  granted: Granted,
): Attachment {
  return connect(env, input, handlers, (steps) => Promise.resolve(steps.open(granted)));
}
