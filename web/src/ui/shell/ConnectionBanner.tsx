// Connection state (06-web.md section 12.5): Live is visible only in the desktop sidebar; below it, banners show
// connecting, Reconnecting… (n s) with the live countdown to the next attempt, and Offline (`navigator.onLine` false
// or the channel gave up the network). A polite live region announces each state change, not each countdown second.
import { useEffect, useState } from 'react';
import { banner } from '../../core/store/slices/connection';
import { useStore } from '../hooks/useStore';
import { LiveRegion } from '../a11y/LiveRegion';
import { useI18n } from '../i18n';
import { useAppEnv } from './context';

const STYLE = {
  live: 'bg-green-50 text-green-900',
  reconnecting: 'bg-amber-50 text-amber-900',
  connecting: 'bg-gray-50 text-gray-800',
  offline: 'bg-red-50 text-red-900',
} as const;

export function useConnectionStatus(now: () => number = Date.now) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const connection = useStore((state) => state.connection, app.store);
  const [, tick] = useState(0);
  const state = banner(connection, now());
  const counting = state.kind === 'reconnecting';
  useEffect(() => {
    if (!counting) return;
    const timer = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(timer);
  }, [counting]);
  const text =
    state.kind === 'none'
      ? null
      : state.kind === 'reconnecting'
        ? t('shell.reconnecting', { seconds: state.seconds })
        : t(`shell.${state.kind}`);
  return { state, text } as const;
}

export function ConnectionBanner({ now = Date.now }: { readonly now?: () => number }) {
  const { t } = useI18n();
  const { state, text } = useConnectionStatus(now);
  if (state.kind === 'none' || text === null) return null;
  const announcement = <LiveRegion text={t(`shell.${state.kind}.announce`)} testId="shell.connection.announce" />;
  // From 861 px the sidebar is the only visible live indicator; below it a banner is useful only for a problem.
  if (state.kind === 'live') {
    return (
      <>
        <p hidden data-testid="shell.connection.live">
          {text}
        </p>
        {announcement}
      </>
    );
  }
  return (
    <>
      <p
        className={`px-4 py-1 text-sm min-[861px]:hidden ${STYLE[state.kind]}`}
        data-testid={`shell.connection.${state.kind}`}
      >
        {text}
      </p>
      {announcement}
    </>
  );
}
