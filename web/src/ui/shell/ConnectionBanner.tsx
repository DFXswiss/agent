// The state of the live connection in the header (06-web.md sections 12.3a and 12.5): quietly, as the status ring of
// the DFX Work design with its words (`ui/calm/ring.tsx`), never a coloured strip across the page. Live (the ring
// "passed"), Connecting… (working), Reconnecting… (n s) with the live countdown to the next attempt and the wait for a
// free place after `429 rate_limited` (too many open windows or devices, with its countdown; both waiting), Offline
// (`navigator.onLine` false or the channel gave up the network; failed). The words are the same as before, in full: a
// long sentence (the wait for a free place) wraps in smaller type within the header's height and keeps its whole text
// as the tooltip. A polite live region announces each change of the state (section 12.3) – not the seconds of the
// countdown, which would be read out every second.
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

export function ConnectionBanner({ now = Date.now }: { readonly now?: () => number }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const connection = useStore((state) => state.connection, app.store);
  const [, tick] = useState(0);
  const state = banner(connection, now());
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
    <>
      <span
        className={`flex min-w-0 shrink items-center gap-2 px-2 font-medium text-gray-900 ${
          long ? 'max-w-[20rem] text-xs leading-4' : 'shrink-0 text-sm'
        }`}
        title={long ? text : undefined}
        data-testid={`shell.connection.${state.kind}`}
        data-ring={CONNECTION_RING[state.kind]}
      >
        <RingMark kind={CONNECTION_RING[state.kind]} />
        <span className={long ? 'line-clamp-3 min-w-0 [overflow-wrap:anywhere]' : 'whitespace-nowrap'}>{text}</span>
      </span>
      <LiveRegion text={t(`shell.${state.kind}.announce`)} testId="shell.connection.announce" />
    </>
  );
}
