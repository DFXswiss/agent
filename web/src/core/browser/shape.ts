// The event bodies of the platform browser (13-work-vm.md section 13.5, ADR-085 sections 4 and 7), checked like the
// work VM bodies (`core/chat/shape.ts`: every field present and valid, no other field); anything else is null and the
// web shows a neutral row instead of content:
//
// - `browser.action`: one entry of the action record per tool call (a watched kind: read with `kinds=browser.action`
//   or received as `browser_action` frame while the session's browser is watched). `text` is shown as stored – the
//   runner already replaced a password with "••••". The body carries no picture: the hub stores no images. An older
//   stored event may still hold the former fields `image` and `image_omitted` (`LEGACY_FIELDS`); they are left out
//   whatever they hold, so such an entry reads like any other one;
// - `browser.state`: the browser session's state (`starting` before the VM is obtained, `open`, `restarted` after a
//   failure, `closed` with its reason), in the general fan-out like every chat event.
// The checks follow `contracts/events/objects.json` (`body_browser_action`, `body_browser_state`).
import { isRecord } from '../registry';
import { type Check, count, flag, integer, matches, nullable, oneOf, pattern, text, time, uuid } from '../chat/shape';

export const ACTION_KIND = 'browser.action';
export const STATE_KIND = 'browser.state';
/** The operation types of the platform browser (ADR-085 section 1). */
export const OPEN_TYPE = 'browser.open';
export const CLOSE_TYPE = 'browser.close';

export const BROWSER_STATES = ['starting', 'open', 'restarted', 'closed'] as const;
export type BrowserStateName = (typeof BROWSER_STATES)[number];

/** Why a browser session closed or its VM was replaced (13-work-vm.md section 13.2, `browser_close_reason`). */
export const BROWSER_REASONS = [
  'browser_closed',
  'browser_idle',
  'session_ended',
  'task_closed',
  'credit_exhausted',
  'restart',
  'failed',
  'vm_lost',
  // ADR-1836: the VM was larger than the hub's cap of an ordinary work VM and was replaced
  'resized',
] as const;
export type BrowserReason = (typeof BROWSER_REASONS)[number];

/** The tools of the platform browser (13-work-vm.md section 13.4). */
export const BROWSER_TOOLS = [
  'browser_navigate',
  'browser_snapshot',
  'browser_click',
  'browser_hover',
  'browser_type',
  'browser_select',
  'browser_press',
  'browser_scroll',
  'browser_wait',
  'browser_evaluate',
  'browser_upload',
  'browser_dialog',
  'browser_tabs',
  'browser_download',
  'browser_screenshot',
] as const;

/** The fields of the picture a `browser.action` body carried before the hub stored no images; left out when read. */
export const LEGACY_FIELDS = ['image', 'image_omitted'] as const;

export interface BrowserAction {
  readonly browser_id: string;
  readonly seq: number;
  readonly tool: string;
  readonly action: string;
  readonly target: string | null;
  /** What was typed; `"••••"` for a password field and for a typing that did not succeed (masked by the runner). */
  readonly text: string | null;
  readonly url: string;
  readonly title: string;
  readonly tab: number;
  readonly ok: boolean;
  readonly error: string | null;
  readonly notice: string | null;
  readonly at: string;
  readonly duration_ms: number;
}

export interface BrowserState {
  readonly browser_id: string;
  readonly operation_id: string | null;
  readonly implicit: boolean;
  readonly state: BrowserStateName;
  readonly workvm_id: string | null;
  readonly reason: BrowserReason | null;
  readonly url: string | null;
  readonly actions: number;
  readonly ready_ms: number | null;
  readonly idle_seconds: number;
  readonly opened_at: string | null;
  readonly closed_at: string | null;
}

export const BROWSER_ID_RE = /^br-[0-9a-f]{12}$/;
export const browserId = pattern(BROWSER_ID_RE);

const ACTION_SHAPE: Readonly<Record<keyof BrowserAction, Check>> = {
  browser_id: browserId,
  seq: integer(1, Number.MAX_SAFE_INTEGER),
  tool: oneOf(...BROWSER_TOOLS),
  action: (value) => text(64)(value) && value !== '',
  target: nullable(text(1024)),
  text: nullable(text(1024)),
  url: text(8192),
  title: text(1024),
  tab: integer(0, 63),
  ok: flag,
  error: nullable(text(2048)),
  notice: nullable(text(1024)),
  at: time,
  duration_ms: count,
};

const STATE_SHAPE: Readonly<Record<keyof BrowserState, Check>> = {
  browser_id: browserId,
  operation_id: nullable(uuid),
  implicit: flag,
  state: oneOf(...BROWSER_STATES),
  workvm_id: nullable(pattern(/^wvm-[0-9a-f]{8}$/)),
  reason: nullable(oneOf(...BROWSER_REASONS)),
  url: nullable(text(8192)),
  actions: count,
  ready_ms: nullable(count),
  idle_seconds: integer(60, 3600),
  opened_at: nullable(time),
  closed_at: nullable(time),
};

/** A `browser.action` body without the `LEGACY_FIELDS` of an older event, or null when it breaks the contract. */
export function parseBrowserAction(body: unknown): BrowserAction | null {
  if (!isRecord(body)) return null;
  const current: Record<string, unknown> = { ...body };
  for (const field of LEGACY_FIELDS) delete current[field];
  return matches(current, ACTION_SHAPE) ? (current as unknown as BrowserAction) : null;
}

/** A `browser.state` body, or null when it does not follow the contract. */
export const parseBrowserState = (body: unknown): BrowserState | null =>
  matches(body, STATE_SHAPE) ? (body as unknown as BrowserState) : null;
