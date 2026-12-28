// A person takes the screen of a session's platform browser, or of a subscription login whose check for humans waits,
// over with the VNC viewer of their own computer (ADR-106 section 3a; 06-web.md sections 5.4b and 8.2), the steps
// behind the button "Bildschirm übernehmen":
//
// 1. `offerScreen`: the device request `vnc.open {kind: "session", id, browser_id}`, sealed to the session's device and
//    signed with the person's own identity. It names the browser session the person sees, so the device never offers
//    another one that took its place meanwhile. `offerLoginScreen` sends `{kind: "login", id}` with the login's request
//    to the login's device instead. The device answers the tunnel key and a one-time password; its final response names
//    why the connection ended.
// 2. `screenPass`: the hub's pass to exactly this request (`POST /v1/vnc/{request}/passes`), for one use within a
//    minute. The hub gives none to an agent.
// 3. `screenLink`: the link the helper of `agent-platform window install` takes. It holds the pass and the tunnel key,
//    never the password: the person reads that on the page and types it into the viewer, so another program on the
//    computer that sees the link still cannot open the screen.
//
// The bodies of `vnc.open` register themselves here (`core/requests/bodies.ts`): the browser asks for the screen of a
// session or a login, never of a Mac.
import { isUuid7 } from '../encoding/ids';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import {
  B64U_32_RE,
  isInt,
  keysAre,
  matches,
  optionalUuid,
  registerKind,
  REQUEST_FAILED,
  VNC_ENDS,
  type VncEnd,
} from '../requests/bodies';
import {
  latestResponse,
  type PreparedRequest,
  prepareRequest,
  type RequestInput,
  type RequestsContext,
  type RequestView,
  submitRequest,
} from '../requests/client';
import { BROWSER_ID_RE } from './shape';

const PASSWORD_RE = /^[A-Za-z0-9]{8}$/;

registerKind('vnc.open', {
  request: (body, followUp) =>
    !followUp &&
    isUuid7(body.id) &&
    (body.kind === 'login'
      ? keysAre(body, ['kind', 'id'], ['owner']) && optionalUuid(body.owner)
      : body.kind === 'session' &&
        keysAre(body, ['kind', 'id', 'browser_id']) &&
        matches(body.browser_id, BROWSER_ID_RE)),
  response: (body) =>
    body.step === 'vnc'
      ? keysAre(body, ['step', 'key', 'password', 'idle_seconds']) &&
        matches(body.key, B64U_32_RE) &&
        matches(body.password, PASSWORD_RE) &&
        isInt(body.idle_seconds, 1, 900)
      : body.step === 'done' &&
        keysAre(body, ['step', 'reason']) &&
        (VNC_ENDS as readonly unknown[]).includes(body.reason),
});

/** Asks `device` for the screen of exactly the platform browser `browser` of `session`. */
export async function offerScreen(
  context: RequestsContext,
  device: string,
  session: string,
  browser: string,
): Promise<PreparedRequest> {
  const body = { kind: 'session', id: session, browser_id: browser };
  return send(context, { device, kind: 'vnc.open', body, slot: session });
}

/** Asks the device of the login request `login` (either provider) for the screen of its check for humans. The login of an
 *  organization's subscription names its organization here too (ADR-1892), under which the device offers it. */
export async function offerLoginScreen(context: RequestsContext, login: PreparedRequest): Promise<PreparedRequest> {
  const body = { kind: 'login', id: login.id };
  const org = login.org !== undefined && { org: login.org };
  return send(context, { device: login.device.device, kind: 'vnc.open', body, slot: login.id, ...org });
}

async function send(context: RequestsContext, input: RequestInput): Promise<PreparedRequest> {
  const prepared = await prepareRequest(context, input);
  await submitRequest(context, prepared);
  return prepared;
}

/** A pass to the screen of `request`; a malformed answer is `unavailable`. */
export async function screenPass(context: RequestsContext, request: string): Promise<string> {
  const target = `/v1/vnc/${encodeURIComponent(request)}/passes`;
  const answer = await context.client.request('POST', target, { body: {} });
  if (!isRecord(answer) || !matches(answer.pass, B64U_32_RE)) throw new HubError('unavailable', 200);
  return answer.pass;
}

/** The link of the button: exactly the form the helper takes (`agent_platform.screenlink.LINK`). */
export const screenLink = (request: string, pass: string, key: string): string =>
  `dfx-agent://screen?request=${request}&pass=${pass}&key=${key}`;

export type TakeOverProgress =
  | { readonly step: 'waiting' }
  | { readonly step: 'offered'; readonly key: string; readonly password: string }
  | { readonly step: 'ended'; readonly reason: VncEnd }
  | { readonly step: 'failed'; readonly code: string };

/** Where the take-over stands: the device's final answer first, then a hub state that ends the request without one. */
export function takeOverProgress(view: RequestView): TakeOverProgress {
  const body = latestResponse(view)?.body;
  if (body?.step === 'done' && body.reason !== undefined) return { step: 'ended', reason: body.reason };
  if (body?.step === 'failed') return { step: 'failed', code: body.code };
  if (view.state === 'expired') return { step: 'ended', reason: 'timeout' };
  // `answered` here: the final answer is there and did not verify
  if (view.state === 'failed' || view.state === 'answered') return { step: 'failed', code: REQUEST_FAILED };
  if (body?.step === 'vnc') return { step: 'offered', key: body.key, password: body.password };
  return { step: 'waiting' };
}
