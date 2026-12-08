// The expiry of a code the user enters elsewhere (the GitHub device code, the Telegram link code): the time left as
// `m:ss`, re-read every second, then "expired". A live region announces it once per started minute and at expiry, not
// every second (06-web.md section 12.3). Its test IDs are `<testId>.expires` and `<testId>.announce`.
import { LiveRegion } from '../a11y/LiveRegion';
import { useI18n } from '../i18n';
import { useNow } from './useNow';

/** `m:ss` of a remaining time. */
export function remaining(ms: number): string {
  const seconds = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

export function CodeExpiry({ expiresAt, testId }: { readonly expiresAt: number; readonly testId: string }) {
  const { t } = useI18n();
  const now = useNow(true, 1000);
  const left = expiresAt - now;
  return (
    <>
      <p data-testid={`${testId}.expires`} data-expired={left <= 0}>
        {left > 0 ? t('github.code.expires', { time: remaining(left) }) : t('github.code.expired')}
      </p>
      <LiveRegion
        text={
          left > 0 ? t('github.code.expires.announce', { minutes: Math.ceil(left / 60_000) }) : t('github.code.expired')
        }
        testId={`${testId}.announce`}
      />
    </>
  );
}
