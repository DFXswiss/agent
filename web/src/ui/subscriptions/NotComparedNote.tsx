// The organization's subscriptions a login or a move could not be compared with, because their records do not open in
// this browser (ADR-1882, "One account, one record"): whether one of them is of the same account is unknown, and the
// page says so with the short ID of each (the whole one is its tooltip and its copy) - such a record tells no name and
// no address - and its reason.
import type { NotCompared } from '../../core/subscriptions/orgmanage';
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
        {items.map(({ id, code }) => (
          <li key={id} data-code={code}>
            <ShortId id={id} testId={`${testId}.id`} /> {refusal(code)}
          </li>
        ))}
      </ul>
    </div>
  );
}
