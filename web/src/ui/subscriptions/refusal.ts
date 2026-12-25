// The words of a failed login, change or move of a subscription: a refusal with words of its own says what to do
// (`core/subscriptions/refusals.ts`), an organization's key this browser does not hold as the KAS login says it, every
// other code as every device request (`useReason`).
import { ORG_KEY_MISSING, ORG_READERS_UNKNOWN } from '../../core/credentials/orgkeys';
import { requestErrorCode } from '../../core/requests/client';
import { isRefusal, refusalOf } from '../../core/subscriptions/refusals';
import { useI18n } from '../i18n';
import { useReason } from '../settings/sections/github/reason';
import '../../core/i18n/lazy/subscription-login';

/** The code of a failure as the page shows it (`data-code`). */
export const failureCode = (error: unknown): string => requestErrorCode(refusalOf(error));

export function useRefusal(): (code: string) => string {
  const { t } = useI18n();
  const reason = useReason();
  return (code) =>
    isRefusal(code) || code === ORG_KEY_MISSING || code === ORG_READERS_UNKNOWN
      ? t(`subscription-login.refusal.${code}`)
      : reason(code);
}
