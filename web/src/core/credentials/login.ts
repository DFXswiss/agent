// The Claude subscription login and the credential checks as device requests (06-web.md section 8.2, 05-runner.md
// sections 11.2 and 11.3, ADR-011, 04-crypto.md section 4.5), built on the shared client `core/requests`.
//
// - `startLogin`: `claude.login` `{mode: "manual" | "automatic"}` to the chosen device, in the relay (manual) with
//   the account's `email`, because its login names none and no subscription is stored without one (ADR-1892 section
//   6e); the automatic mode signs in with the mailbox's own address. In the relay the device answers `authorize` with
//   the link; the user authorizes in a new tab and pastes the code, which goes out as a follow-up request
//   (`sendCode`: same kind, header `follows` = the original). The device stores the `claude_subscription` record
//   itself (CK-encrypted) and answers `done` (with the subscription e-mail when the login program reports it) – the
//   token never reaches the browser. In the automatic mode (mailbox automation) the device reports `progress` stages;
//   when the automation fails it answers `authorize` with `automation: "failed"`, which the UI shows as
//   `login_automation_failed` and continues as the relay. This login and a `startProgramLogin` without an ID name no
//   record, and an older device writes the stored one anew, so the caller offers only devices that keep its fields
//   while it holds any (`plainLoginDevices`, `plainProgramLoginDevices` in `subscriptions.ts`).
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
//   to the chosen device (the owner decision of 2026-12-14); `programLoginProgress` reads `authorize {url,
//   user_code?}`, `done` or a failure - the device stores the record itself, the token never reaches the browser.
// - `startCheck`: `credential.check {kind}` (the API key or the subscription) or `mailbox.check {}`; `checkProgress`
//   reads `done {valid}` or a failure.
import {
  type AutomationReason,
  type LoginPicture,
  REQUEST_FAILED,
  type ResponseBody,
  type VerifyImage,
} from '../requests/bodies';
import {
  type OpenedResponse,
  type PreparedRequest,
  prepareRequest,
  type RequestsContext,
  type RequestView,
  submitRequest,
} from '../requests/client';

export type LoginMode = 'manual' | 'automatic';

/** Client code of a failed mailbox automation (03-api.md section 11). */
export const AUTOMATION_FAILED = 'login_automation_failed';

/** Seals and posts `claude.login` to `device`; `email`: the account's address, sent in the relay alone. */
export async function startLogin(
  context: RequestsContext,
  device: string,
  mode: LoginMode,
  email: string,
): Promise<PreparedRequest> {
  const body = mode === 'manual' ? { mode, email } : { mode };
  const prepared = await prepareRequest(context, { device, kind: 'claude.login', body });
  await submitRequest(context, prepared);
  return prepared;
}

async function followUp(context: RequestsContext, original: PreparedRequest, body: unknown): Promise<PreparedRequest> {
  const prepared = await prepareRequest(context, {
    device: original.device.device,
    kind: 'claude.login',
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
 * the code to confirm there, then stores the owner's `openai_subscription` record under `CK` itself and answers `done`
 * - the token never reaches the browser. No follow-up: the person confirms at the provider, not here. With `target` the
 * login of one subscription (ADR-1882 as amended), with `org` an organization's by an active admin, else the user's
 * own. Without `subscriptionId` the record such a form means, which every device takes; with it that record - a stored
 * one or a new one -, named as the request's `slot` too, and only then with a label and a note. */
export async function startProgramLogin(
  context: RequestsContext,
  device: string,
  target?: ProgramLoginTarget,
): Promise<PreparedRequest> {
  const id = target?.subscriptionId;
  const prepared = await prepareRequest(context, {
    device,
    kind: 'program.login',
    body: {
      kind: 'openai_subscription',
      ...(id !== undefined && {
        subscription_id: id,
        ...(target?.name !== undefined && { name: target.name }),
        ...(target?.note !== undefined && { note: target.note }),
      }),
    },
    ...(target?.org !== undefined && { org: target.org }),
    ...(id !== undefined && { slot: id }),
  });
  await submitRequest(context, prepared);
  return prepared;
}

/** The subscription a `program.login` fills (`startProgramLogin`): an organization's, without `org` the user's own. */
export interface ProgramLoginTarget {
  readonly org?: string;
  readonly subscriptionId?: string;
  readonly name?: string;
  readonly note?: string;
  /** An older device logs it in without its ID (`startRecordLogin` of `subscriptions.ts`). */
  readonly plain?: boolean;
}

export type ProgramLoginProgress =
  | { readonly step: 'waiting' }
  | { readonly step: 'authorize'; readonly url: string; readonly userCode: string | null }
  | { readonly step: 'done' }
  | { readonly step: 'failed'; readonly code: string };

/** The state of a `program.login` from its request view: the newest verified response decides; a hub state that ended
 * the request without a final answer is `timeout` or `request_failed`, as for the first program's login. */
export function programLoginProgress(view: RequestView): ProgramLoginProgress {
  const body = verified(view).at(-1)?.body;
  if (body?.step === 'done') return { step: 'done' };
  if (body?.step === 'failed') return { step: 'failed', code: body.code };
  const stopped = ended(view);
  if (stopped !== null) return stopped as ProgramLoginProgress;
  if (body?.step === 'authorize') return { step: 'authorize', url: body.url, userCode: body.user_code ?? null };
  return { step: 'waiting' };
}

// --- checks ---

export type CheckKind = 'anthropic_api_key' | 'claude_subscription' | 'mailbox';

/** Seals and posts the check of the stored `kind` credential to `device`; for `mailbox` with `subscriptionId` the own
 * mailbox of that further subscription (KOR-73), with `org` of that organization's subscription (ADR-1892). */
export async function startCheck(
  context: RequestsContext,
  device: string,
  kind: CheckKind,
  subscriptionId?: string,
  org?: string,
): Promise<PreparedRequest> {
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
