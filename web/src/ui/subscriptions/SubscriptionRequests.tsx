// The subscriptions that need their owner, at the top of the list of the tile "Needs a decision" on the home page
// (2026-12-01: "Die Anfrage erscheint sofort und dauerhaft in „Braucht deine Entscheidung“"): one entry per
// subscription that asks for a login or a check for humans (`ownerRequests`: the rows the hub names in `owner_requests`
// of its summary, the longest waiting first) – its name, its provider (SUB-PROVIDER), what is to be done with the link
// to it and since when (`NeedLine`). The entry stays as long as the hub names the need: it never expires by itself; one
// click opens the login on the list of the subscriptions (`/subscriptions/all`) at once, and a new login starts a new
// check when the provider's one ran out.
import { ownerRequests, providerName, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { NeedLine } from './ProviderList';
import { useTexts } from './texts';

export function SubscriptionRequests({
  rows,
  asking: named,
  now,
}: {
  readonly rows: readonly SubscriptionRow[] | null;
  /** The hub's keys of the subscriptions that ask their owner (`Summary.asking`; null: none named, `ownerAsks`). */
  readonly asking: readonly string[] | null;
  readonly now: number;
}) {
  const { t, fullName } = useTexts();
  const asking = rows === null ? [] : ownerRequests(rows, named);
  if (asking.length === 0) return null;
  return (
    <ul className="flex flex-col gap-2" data-testid="attention.subscriptions">
      {asking.map((row) => (
        <li
          key={row.key}
          className="flex flex-col gap-1 rounded border border-red-200 bg-red-50 px-4 py-2 text-sm"
          data-testid="attention.subscription"
          data-key={row.key}
        >
          <span className="font-medium" data-testid="attention.subscription.name">
            {t('subscriptions.needs.item', { name: fullName(row) })}
          </span>
          <span className="text-gray-700" data-testid="attention.subscription.provider" data-provider={row.provider}>
            {providerName(row.provider)}
          </span>
          <NeedLine row={row} now={now} />
        </li>
      ))}
    </ul>
  );
}
