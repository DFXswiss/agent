// The release time as the section "Model access and quotas" and "My subscriptions" write it (ADR-081 section 6,
// ADR-091 section 3). The count of the subscriptions is not here: it is the provider line of "My subscriptions"
// (ADR-091 section 3b).
import { formatClock, localTimeZone } from '../../../../core/i18n';
import { useNow } from '../../../countdown/useNow';
import { useI18n } from '../../../i18n';

/** A release time as `HH:MM` (with the date when it is not today) in the user's zone. */
export function useClock(): (at: number) => string {
  const { locale } = useI18n();
  const now = useNow(false);
  return (at) => formatClock(at, { locale, timeZone: localTimeZone(), now });
}
