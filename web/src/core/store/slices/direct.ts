// Slice `direct`: the live signal of direct messages (ADR-1050 C6). The frame `direct_message` `{org, id, with}` is
// content-free and tells every open client of both persons that a conversation changed; the slice counts the frames
// per conversation (`<org> <with>`) and nothing else - no message, no figure of the hub. A screen that shows a
// conversation or the list of conversations reads it again from the hub when its count moves (push is a hint, pull is
// the truth; `ui/hooks/useLiveReload.ts` covers a reconnect).
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export interface DirectState {
  /** Frames per conversation `<org> <with>`. */
  readonly pulses: Readonly<Record<string, number>>;
  /** Frames per organization (the list of its conversations). */
  readonly orgs: Readonly<Record<string, number>>;
}

declare module '../store' {
  interface StoreState {
    direct: DirectState;
  }
}

export const slice: Slice<'direct'> = { name: 'direct', initial: () => ({ pulses: {}, orgs: {} }) };

/** The key of one conversation of the signed-in person. */
export const conversationKey = (org: string, other: string): string => `${org} ${other}`;

const isId = (value: unknown): value is string => typeof value === 'string' && value !== '';

/** The `{org, id, with}` of a frame, null if malformed. */
export function frameData(data: unknown): { org: string; id: string; with: string } | null {
  if (!isRecord(data) || !isId(data.org) || !isId(data.id) || !isId(data.with)) return null;
  return { org: data.org, id: data.id, with: data.with };
}

/** Counts one frame for its conversation and its organization. */
export function pulse(store: Store, org: string, other: string): void {
  store.update('direct', (state) => {
    const key = conversationKey(org, other);
    return {
      pulses: { ...state.pulses, [key]: (state.pulses[key] ?? 0) + 1 },
      orgs: { ...state.orgs, [org]: (state.orgs[org] ?? 0) + 1 },
    };
  });
}

/** The frames this slice applies (`core/net/frames.ts`): `direct_message`. */
export const frames = {
  direct_message: (store: Store, data: unknown) => {
    const frame = frameData(data);
    if (frame !== null) pulse(store, frame.org, frame.with);
  },
};
