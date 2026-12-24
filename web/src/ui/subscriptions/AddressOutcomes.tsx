// The records whose address for the members the page's own writes could not store (ADR-1892 section 6c,
// `writeAddresses` of `core/subscriptions/addresses.ts`): each with its ID, why, and the step that works - a record
// that did not open here (`unreadable`), an organization whose current key the browser does not hold (`unwritable`), a
// refusal of the hub with its reason (`failed`). A stale write loads the page again instead and is not listed; a
// written one is not listed either. Shown on "My subscriptions" for the owner's records and in each organization's
// section for an admin's.
// One item per record and status, as many as the records of the page: a list of the shared `WindowedList` (ADR-086).
import type { AddressOutcome } from '../../core/subscriptions/addresses';
import { useI18n } from '../i18n';
import { type RowAttributes, type RowProps, WindowedList } from '../lists/WindowedList';
import { useReason } from '../settings/sections/github/reason';
import '../../core/i18n/lazy/subscriptions';

/** The list of the outcomes (`core/lists/ids.ts`). */
const LIST_ID = 'subscriptions.address-outcomes';
/** The rows a move of the window adds, and the most it renders. */
const PAGE = 25;
const MAX_ROWS = 200;

/** The outcomes a person acts on: neither written nor loaded again. */
export const addressIssues = (outcomes: readonly AddressOutcome[]): AddressOutcome[] =>
  outcomes.filter((outcome) => outcome.status !== 'written' && outcome.status !== 'stale');

// one record may be `unwritable` in one organization and refused by the hub for the others: one item each
const outcomeKey = (outcome: AddressOutcome): string => `${outcome.id}:${outcome.status}`;

function OutcomeRow({ item }: RowProps<AddressOutcome>) {
  const { t } = useI18n();
  const reason = useReason();
  return item.status === 'failed'
    ? t('subscriptions.address.write.failed', { id: item.id, reason: reason(item.code) })
    : t(`subscriptions.address.write.${item.status}`, { id: item.id });
}

export function AddressOutcomes({
  outcomes,
  testId,
}: {
  readonly outcomes: readonly AddressOutcome[];
  readonly testId: string;
}) {
  const { t } = useI18n();
  const shown = addressIssues(outcomes);
  if (shown.length === 0) return null;
  const attributes = (outcome: AddressOutcome): RowAttributes => ({
    'data-testid': `${testId}.item`,
    // the window's own `data-key` is `<id>:<status>`; the record alone for the reader
    'data-record': outcome.id,
    'data-status': outcome.status,
    ...(outcome.status === 'failed' ? { 'data-code': outcome.code } : {}),
  });
  return (
    <div className="flex flex-col gap-1 px-4 text-sm text-gray-700" role="status" data-testid={testId}>
      <p className="font-medium">{t('subscriptions.address.write.title')}</p>
      <WindowedList
        listId={LIST_ID}
        items={shown}
        getKey={outcomeKey}
        Row={OutcomeRow}
        newest="end"
        page={PAGE}
        maxRows={MAX_ROWS}
        testId={`${testId}.list`}
        className="flex flex-col gap-1 [overflow-wrap:anywhere]"
        rowAttributes={attributes}
      />
    </div>
  );
}
