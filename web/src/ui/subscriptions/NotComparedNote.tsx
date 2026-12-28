// The organization's subscriptions a login or a move could not be compared with, because their records do not open in
// this browser or one of the two logins names no address (ADR-1882, "One account, one record"): whether one of them is
// of the same account is unknown, and the page says so with the short ID of each (the whole one is its tooltip and its
// copy) - a record that does not open tells no name and no address -, its provider and its reason. Only subscriptions
// of the provider of that login or move are compared, so the provider is known without opening the record.
import type { NotCompared } from '../../core/subscriptions/orgmanage';
import { providerName } from '../../core/subscriptions/subscriptions';
import { ShortId } from '../calm/ShortId';
import { useRefusal } from './refusal';

export function NotComparedNote({
  text,
  items,
  testId,
}: {
  readonly text: string;
  readonly items: readonly NotCompared[];
  readonly testId: string;
}) {
  const refusal = useRefusal();
  return (
    <div role="status" className="flex flex-col gap-2 [overflow-wrap:anywhere]" data-testid={testId}>
      <p>{text}</p>
      <ul className="list-disc pl-6">
        {items.map(({ id, provider, code }) => (
          <li key={id} data-code={code}>
            <ShortId id={id} testId={`${testId}.id`} />{' '}
            <span className="text-gray-600" data-testid={`${testId}.provider`}>
              {providerName(provider)}
            </span>{' '}
            {refusal(code)}
          </li>
        ))}
      </ul>
    </div>
  );
}
