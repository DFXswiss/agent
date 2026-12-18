// The state of the live connection (06-web.md sections 12.3a and 12.5): quietly, as the status ring of the DFX Work
// design with its words (`ui/calm/ring.tsx`), never a coloured strip across the page. As in the design's shell it stands
// in the account menu (`AccountMenu`), under the person, not in the header: Live (the ring "passed"), Connecting…
// (working), Reconnecting… (n s) with the live countdown to the next attempt and the wait for a free place after
// `429 rate_limited` (too many open windows or devices, with its countdown; both waiting), Offline (`navigator.onLine`
// false or the channel gave up the network; failed). The words are the same as before, in full: a long sentence (the
// wait for a free place) wraps in smaller type and keeps its whole text as the tooltip.
//
// Every state stays announced and reachable with the menu closed: `ConnectionAnnouncer` is a polite live region of the
// header that says each change of the state (section 12.3) – not the seconds of the countdown, which would be read out
// every second –, and `useConnectionNote` gives the account button the state as its description while it is not Live.
import { useEffect, useState } from 'react';
import { banner } from '../../core/store/slices/connection';
import { type RingKind, RingMark } from '../calm/ring';
import { useStore } from '../hooks/useStore';
import { LiveRegion } from '../a11y/LiveRegion';
import { useI18n } from '../i18n';
import { useAppEnv } from './context';

/** The ring of each state of the connection. */
export const CONNECTION_RING: Readonly<
  Record<'live' | 'connecting' | 'reconnecting' | 'limited' | 'offline', RingKind>
> = {
  live: 'ok',
  connecting: 'work',
  reconnecting: 'wait',
  limited: 'wait',
  offline: 'bad',
};

/** The kind of the connection's state, or `none` while there is no live channel to speak of. */
function useConnectionKind(now: () => number = Date.now) {
  const { app } = useAppEnv();
  const connection = useStore((state) => state.connection, app.store);
  return banner(connection, now());
}

/** The state of the connection in words, with its ring: the account menu's line under the person. */
export function ConnectionBanner({ now = Date.now }: { readonly now?: () => number }) {
  const { t } = useI18n();
  const [, tick] = useState(0);
  const state = useConnectionKind(now);
  const counting = state.kind === 'reconnecting' || state.kind === 'limited';
  useEffect(() => {
    if (!counting) return;
    const timer = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(timer);
  }, [counting]);
  if (state.kind === 'none') return null;
  const text =
    state.kind === 'reconnecting' || state.kind === 'limited'
      ? t(`shell.${state.kind}`, { seconds: state.seconds })
      : t(`shell.${state.kind}`);
  const long = state.kind === 'limited';
  return (
    <span
      className={`flex min-w-0 items-center gap-2 font-medium text-gray-900 ${long ? 'text-xs leading-4' : 'text-sm'}`}
      title={long ? text : undefined}
      data-testid={`shell.connection.${state.kind}`}
      data-ring={CONNECTION_RING[state.kind]}
    >
      <RingMark kind={CONNECTION_RING[state.kind]} />
      <span className={long ? 'min-w-0 [overflow-wrap:anywhere]' : 'whitespace-nowrap'}>{text}</span>
    </span>
  );
}

/** The polite live region that says each change of the connection's state, whether the account menu is open or not. */
export function ConnectionAnnouncer() {
  const { t } = useI18n();
  const state = useConnectionKind();
  if (state.kind === 'none') return null;
  return <LiveRegion text={t(`shell.${state.kind}.announce`)} testId="shell.connection.announce" />;
}

/** The state as a sentence while the connection is not Live (null while Live or without a channel): the description
 *  of the account button, so the state is reachable without opening the menu. */
export function useConnectionNote(): string | null {
  const { t } = useI18n();
  const state = useConnectionKind();
  if (state.kind === 'none' || state.kind === 'live') return null;
  return t(`shell.${state.kind}.announce`);
}
