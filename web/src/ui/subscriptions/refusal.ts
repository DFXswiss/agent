// The words of a failed login, change or move of a subscription: a refusal with words of its own says what to do
// (`core/subscriptions/refusals.ts`), an organization's key this browser does not hold as the KAS login says it, every
// other code as every device request (`useReason`).
import { ORG_KEY_MISSING, ORG_READERS_UNKNOWN } from '../../core/credentials/orgkeys';
import { MAX_ORGS } from '../../core/credentials/subscriptions';
import { requestErrorCode } from '../../core/requests/client';
import { isRefusal, refusalOf } from '../../core/subscriptions/refusals';
import { useI18n } from '../i18n';
import { useReason } from '../settings/sections/github/reason';
import '../../core/i18n/lazy/subscription-login';

/** The code of a failure as the page shows it (`data-code`). */
export const failureCode = (error: unknown): string => requestErrorCode(refusalOf(error));

/** The words of a code; `what` failed: the choice of who may use a subscription is only refused as invalid with too many
 *  organizations (`setSubscriptionUse`), and as in use only while a device renews the login (ADR-1882). */
export function useRefusal(): (code: string, what?: unknown) => string {
  const { t } = useI18n();
  const reason = useReason();
  return (code, what) => {
    if (what === 'use' && code === 'invalid_argument')
      return t('subscription-login.use.too-many', { max: String(MAX_ORGS) });
    if (what === 'use' && code === 'in_use') return t('subscription-login.use.renewing');
    return isRefusal(code) || code === ORG_KEY_MISSING || code === ORG_READERS_UNKNOWN
      ? t(`subscription-login.refusal.${code}`)
      : reason(code);
  };
}
