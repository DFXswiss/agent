// The Claude subscription login and the credential checks as device requests (06-web.md section 8.2, 05-runner.md
// sections 11.2 and 11.3, ADR-011, 04-crypto.md section 4.5), built on the shared client `core/requests`.
//
// - `startLogin`: `claude.login` `{mode: "manual" | "automatic"}` to the chosen device, in the relay (manual) with
//   the account's `email`, because its login names none and no subscription is stored without one (ADR-1892 section
//   6e); the automatic mode signs in with the mailbox's own address. In the relay the device answers `authorize` with
//   the link; the user authorizes in a new tab and pastes the code, which goes out as a follow-up request
//   (`sendCode`: same kind, header `follows` = the original). The device stores the `claude_subscription` record
//   itself (CK-encrypted) and answers `done` (with the subscription e-mail when the login program reports it) – the
//   token never reaches the browser. It names no record, so it goes only to a device that keeps the mailbox, the name
//   and the note of the one it replaces (`keepsPrimary`; `no_device_available` for another one, and nothing is sent).
//   In the automatic mode (mailbox automation) the device reports `progress` stages;
//   when the automation fails it answers `authorize` with `automation: "failed"`, which the UI shows as
//   `login_automation_failed` and continues as the relay.
// - KOR-73 (ADR-100 section 4): when the automation meets a check for humans the device answers `verify {frame}`; the
//   sandbox's picture of that frame is no stored response but the hub's relayed `picture` of the original request
//   (ADR-100 amendment of 2026-12-12: the hub stores no pictures; `image` null until it is there and verified); the
//   owner's click into it goes out as the follow-up `{click: {x, y}}` (fractions of
//   the picture, `sendClick`), and `{relay: true}` (`sendRelay`) gives the automation up for the link and the code.
//   `authorize` may name why the automation gave up (`reason`). A login of an organization's subscription (ADR-1892,
//   `PreparedRequest.org`) passes its organization to every follow-up (`prepareRequest` takes the root's), so an
//   active admin's code, click and relay reach the device of the organization's key; the device takes the admin's
//   own identity as the person of the check.
// - ADR-106 (section 3a): a login that says `vnc: true` is answered `needs_human {vnc_available}` before the first
//   picture; `screenOffered` tells whether the person can take that screen over instead of clicking into the picture
//   (`core/browser/takeover.ts` `offerLoginScreen`).
// - `loginProgress`: the flow's state from the original request and its follow-up: the newest verified response of
//   either (follow-up last) decides; a hub state that ended the active request without an answer is `timeout`
//   (`expired`) or `request_failed` (`failed`).
// - `startProgramLogin`: the second agent program's subscription login `program.login {kind: "openai_subscription"}`
//   to the chosen device (the owner decision of 2026-12-14), with the modes and options of `claude.login` (the owner's
//   order of 2026-12-27). Its steps are read by the same `loginProgress`; only its `authorize` differs: it names the
//   code to confirm at the address (`user_code`), and no code goes back from here.
// - `startCheck`: `credential.check {kind}` (the API key or the subscription of either program) or `mailbox.check {}`;
//   the second program's subscription only to a device with the capability `program_parallel`, whose runner knows the
//   kind (`no_device_available` for another one, before anything is sent); `checkProgress` reads `done {valid}` or a
//   failure.
import {
  type AutomationReason,
  type LoginPicture,
  REQUEST_FAILED,
  type ResponseBody,
  type VerifyImage,
} from '../requests/bodies';
import {
  type EligibleDevice,
  eligibleDevices,
  type OpenedResponse,
  type PreparedRequest,
  prepareRequest,
  RequestError,
  type RequestsContext,
  type RequestView,
  submitRequest,
} from '../requests/client';
import type { SubscriptionKind } from '../subscriptions/kinds';

export type LoginMode = 'manual' | 'automatic';

/** Client code of a failed mailbox automation (03-api.md section 11). */
export const AUTOMATION_FAILED = 'login_automation_failed';

/** The runner takes a named primary record of the first program for the login of the own sessions, and keeps its name,
 *  note, use and mailbox at a login (`agent_runner.sync.ws.FEATURES`). */
export const OWN_WORDS = 'subscriptions.own_words';

/** Whether a login of the user's primary subscription of the first program, which names no record, keeps on this device
 *  what the record holds: it runs logins with their options and knows `OWN_WORDS`. The purpose alone does not keep an
 *  older runner out, which announces it as well (the twin of `claude login` of the agent tool). */
export const keepsPrimary = ({ can, features }: Pick<EligibleDevice, 'can' | 'features'>): boolean =>
  can.includes('subscription_parallel') && features?.includes(OWN_WORDS) === true;

/** Seals and posts the login of the user's primary subscription of the first program to `device`, only to one that
 *  `keepsPrimary` (`no_device_available`); `email`: the account's address, sent in the relay alone. A check for humans
 *  of the automatic one waits for the person, with the login's screen where the device can offer it. */
export async function startLogin(
  context: RequestsContext,
  device: string,
  mode: LoginMode,
  email: string,
): Promise<PreparedRequest> {
  const able = (await eligibleDevices(context)).find((item) => item.device_id === device && keepsPrimary(item));
  if (able === undefined) throw new RequestError('no_device_available');
  const vnc = able.can.includes('subscription_screen');
  const body = mode === 'manual' ? { mode, email } : { mode, extended: true, ...(vnc && { vnc }) };
  const prepared = await prepareRequest(context, { device, kind: 'claude.login', body });
  await submitRequest(context, prepared);
  return prepared;
}

async function followUp(context: RequestsContext, original: PreparedRequest, body: unknown): Promise<PreparedRequest> {
  const prepared = await prepareRequest(context, {
    device: original.device.device,
    kind: original.kind,
    body,
    follows: original,
  });
  await submitRequest(context, prepared);
  return prepared;
}

/** Seals and posts the authorization code as the follow-up of `original`. */
export function sendCode(context: RequestsContext, original: PreparedRequest, code: string): Promise<PreparedRequest> {
  return followUp(context, original, { code: code.trim() });
}

/** Seals and posts the owner's click into the picture of a check for humans (fractions of its width and height). */
export function sendClick(
  context: RequestsContext,
  original: PreparedRequest,
  x: number,
  y: number,
): Promise<PreparedRequest> {
  const clamp = (value: number) => Math.min(1, Math.max(0, value));
  return followUp(context, original, { click: { x: clamp(x), y: clamp(y) } });
}

/** Gives the automation up: the device continues with the link and the code. */
export function sendRelay(context: RequestsContext, original: PreparedRequest): Promise<PreparedRequest> {
  return followUp(context, original, { relay: true });
}

export type LoginProgress =
  | { readonly step: 'waiting' }
  | { readonly step: 'progress'; readonly stage: string }
  | {
      readonly step: 'authorize';
      readonly url: string;
      /** The code to confirm at the address, where the program shows one (`program.login`). */
      readonly userCode?: string;
      readonly automationFailed: boolean;
      readonly reason: AutomationReason | null;
    }
  /** `image` is the relayed picture of this frame, null while it has not arrived (or did not verify); `frame` is 0
   *  before the first one, when the device has only said that a person is needed. */
  | { readonly step: 'verify'; readonly frame: number; readonly image: VerifyImage | null }
  | { readonly step: 'done'; readonly email: string | null }
  | { readonly step: 'failed'; readonly code: string };

type Verified = Extract<OpenedResponse, { status: 'verified' }>;

const verified = (view: RequestView | null): Verified[] =>
  view === null ? [] : view.responses.filter((item): item is Verified => item.status === 'verified');

/** The failure of a hub state that ended a request without a final answer, else null. */
function ended(view: RequestView): LoginProgress | null {
  if (view.state === 'expired') return { step: 'failed', code: 'timeout' };
  if (view.state === 'failed') return { step: 'failed', code: REQUEST_FAILED };
  return null;
}

function fromBody(body: ResponseBody, picture: LoginPicture | null): LoginProgress | null {
  switch (body.step) {
    case 'done':
      return { step: 'done', email: body.email ?? null };
    case 'failed':
      return { step: 'failed', code: body.code };
    case 'authorize':
      return {
        step: 'authorize',
        url: body.url,
        ...(body.user_code !== undefined && { userCode: body.user_code }),
        automationFailed: body.automation === 'failed',
        reason: body.reason ?? null,
      };
    case 'verify':
      return { step: 'verify', frame: body.frame, image: picture?.frame === body.frame ? picture.image : null };
    case 'needs_human':
      return { step: 'verify', frame: 0, image: null };
    case 'progress':
      return { step: 'progress', stage: body.stage };
    default:
      return null;
  }
}

/** The state of a login flow (module comment). */
export function loginProgress(original: RequestView, followUp: RequestView | null): LoginProgress {
  const last = [...verified(original), ...verified(followUp)].at(-1);
  const fromLast = last === undefined ? null : fromBody(last.body, original.picture ?? null);
  if (fromLast !== null && (fromLast.step === 'done' || fromLast.step === 'failed')) return fromLast;
  const stopped = ended(followUp ?? original);
  if (stopped !== null) return stopped;
  return fromLast ?? { step: 'waiting' };
}

/** Whether the device offers the screen of the check for humans that waits now (the newest `needs_human`, ADR-106). */
export function screenOffered(view: RequestView): boolean {
  if (loginProgress(view, null).step !== 'verify') return false;
  const asked = verified(view).findLast((item) => item.body.step === 'needs_human')?.body;
  return asked?.step === 'needs_human' && asked.vnc_available;
}

// --- the second agent program's subscription login ---

/** Seals and posts `program.login {kind: "openai_subscription"}` to `device` (the owner decision of 2026-12-14): the
 * device runs the program's device-code login, answers `authorize` with the address and, where the program shows one,
 * the code to confirm there - or confirms it itself (`mode` automatic) -, then stores the `openai_subscription` record
 * itself and answers `done`; the token never reaches the browser. With `org` the login of an organization's
 * subscription by an active admin (ADR-1882 as amended). Without `subscriptionId` the owner's primary record, whose own
 * mailbox and address the device finds itself; without a mode as well it is the plain form every device takes, with
 * one always `extended`, so a check for humans waits for the person. With an ID that record - a stored one or a new further one -,
 * named as the request's `slot` too, and only then with what the record holds, which its device stores. */
export async function startProgramLogin(
  context: RequestsContext,
  device: string,
  target: ProgramLoginTarget = {},
): Promise<PreparedRequest> {
  const { org, subscriptionId: id, mode, extended, vnc, record = {} } = target;
  const prepared = await prepareRequest(context, {
    device,
    kind: 'program.login',
    body: {
      kind: 'openai_subscription',
      ...(mode !== undefined && { mode }),
      ...(extended === true && { extended }),
      ...(vnc === true && { vnc }),
      ...(id !== undefined && { subscription_id: id, ...record }),
    },
    ...(org !== undefined && { org }),
    ...(id !== undefined && { slot: id }),
  });
  await submitRequest(context, prepared);
  return prepared;
}

/** The subscription a `program.login` fills and how (`startProgramLogin`). */
export interface ProgramLoginTarget {
  readonly org?: string;
  readonly subscriptionId?: string;
  /** Only to a device with the capability `program_parallel`, like `extended`, an address, an account and a mailbox. */
  readonly mode?: LoginMode;
  readonly extended?: true;
  /** Only to a device with the capability `program_screen`. */
  readonly vnc?: true;
  /** `name`, `note`, `email`, `account` and `mailbox` in the form of the contract. */
  readonly record?: Readonly<Record<string, unknown>>;
}

// --- checks ---

export type CheckKind = 'anthropic_api_key' | SubscriptionKind | 'mailbox';

/** Seals and posts the check of the stored `kind` credential to `device`; for `mailbox` with `subscriptionId` the own
 * mailbox of that further subscription (KOR-73), with `org` of that organization's subscription (ADR-1892). */
export async function startCheck(
  context: RequestsContext,
  device: string,
  kind: CheckKind,
  subscriptionId?: string,
  org?: string,
): Promise<PreparedRequest> {
  if (kind === 'openai_subscription') {
    const able = (await eligibleDevices(context)).some(
      (item) => item.device_id === device && item.can.includes('program_parallel'),
    );
    if (!able) throw new RequestError('no_device_available');
  }
  const mailbox = subscriptionId === undefined ? {} : { subscription_id: subscriptionId };
  const owner = org !== undefined && subscriptionId !== undefined ? { org } : {};
  const prepared =
    kind === 'mailbox'
      ? await prepareRequest(context, { device, kind: 'mailbox.check', body: mailbox, ...owner })
      : await prepareRequest(context, { device, kind: 'credential.check', body: { kind } });
  await submitRequest(context, prepared);
  return prepared;
}

export type CheckProgress =
  | { readonly step: 'waiting' }
  | { readonly step: 'done'; readonly valid: boolean }
  | { readonly step: 'failed'; readonly code: string };

/** The state of a check from its request view. */
export function checkProgress(view: RequestView): CheckProgress {
  const body = verified(view).at(-1)?.body;
  if (body?.step === 'done') return { step: 'done', valid: body.valid === true };
  if (body?.step === 'failed') return { step: 'failed', code: body.code };
  const stopped = ended(view);
  return stopped === null ? { step: 'waiting' } : (stopped as CheckProgress);
}
