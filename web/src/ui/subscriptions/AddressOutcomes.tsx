// The records whose address for the members the page's own writes could not store (ADR-1892 section 6c,
// `writeAddresses` of `core/subscriptions/addresses.ts`): each with its ID, why, and the step that works - a record
// that did not open here (`unreadable`), an organization whose current key the browser does not hold (`unwritable`), a
// refusal of the hub with its reason (`failed`). A stale write loads the page again instead and is not listed; a
// written one is not listed either. Shown on "My subscriptions" for the owner's records and in each organization's
// section for an admin's.
import type { AddressOutcome } from '../../core/subscriptions/addresses';
import { useI18n } from '../i18n';
import { useReason } from '../settings/sections/github/reason';
import '../../core/i18n/lazy/subscriptions';

/** The outcomes a person acts on: neither written nor loaded again. */
export const addressIssues = (outcomes: readonly AddressOutcome[]): AddressOutcome[] =>
  outcomes.filter((outcome) => outcome.status !== 'written' && outcome.status !== 'stale');

export function AddressOutcomes({
  outcomes,
  testId,
}: {
  readonly outcomes: readonly AddressOutcome[];
  readonly testId: string;
}) {
  const { t } = useI18n();
  const reason = useReason();
  const shown = addressIssues(outcomes);
  if (shown.length === 0) return null;
  return (
    <div className="flex flex-col gap-1 px-4 text-sm text-gray-700" role="status" data-testid={testId}>
      <p className="font-medium">{t('subscriptions.address.write.title')}</p>
      <ul className="flex flex-col gap-1 [overflow-wrap:anywhere]">
        {shown.map((outcome) => (
          <li
            // one record may be `unwritable` in one organization and refused by the hub for the others: one item each
            key={`${outcome.id}:${outcome.status}`}
            data-testid={`${testId}.item`}
            data-key={outcome.id}
            data-status={outcome.status}
            data-code={outcome.status === 'failed' ? outcome.code : undefined}
          >
            {outcome.status === 'failed'
              ? t('subscriptions.address.write.failed', { id: outcome.id, reason: reason(outcome.code) })
              : t(`subscriptions.address.write.${outcome.status}`, { id: outcome.id })}
          </li>
        ))}
      </ul>
    </div>
  );
}
