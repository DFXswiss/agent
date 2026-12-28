// The organization's subscriptions a login or a move could not be compared with, because their records do not open in
// this browser or one of the two logins names no address (ADR-1882, "One account, one record"): whether one of them is
// of the same account is unknown, and the page says so with the short ID of each (the whole one is its tooltip and its
// copy) - a record that does not open tells no name and no address -, its provider and its reason. Only subscriptions
// of the provider of that login or move are compared, so the provider is known without opening the record.
// It names the first ten and, when there are more, how many there are in all: no page lists them, since only this
// browser knows which records it cannot open.
import '../../core/i18n/lazy/calm';
import { formatNumber } from '../../core/i18n';
import { PREVIEW } from '../../core/org/pages';
import type { NotCompared } from '../../core/subscriptions/orgmanage';
import { providerName } from '../../core/subscriptions/subscriptions';
import { ShortId } from '../calm/ShortId';
import { useI18n } from '../i18n';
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
  const { t, locale } = useI18n();
  const shown = items.slice(0, PREVIEW);
  return (
    <div role="status" className="flex flex-col gap-2 [overflow-wrap:anywhere]" data-testid={testId}>
      <p>{text}</p>
      <ul className="list-disc pl-6">
        {shown.map(({ id, provider, code }) => (
          <li key={id} data-code={code}>
            <ShortId id={id} testId={`${testId}.id`} />{' '}
            <span className="text-gray-600" data-testid={`${testId}.provider`}>
              {providerName(provider)}
            </span>{' '}
            {refusal(code)}
          </li>
        ))}
      </ul>
      {items.length > shown.length && (
        <p className="text-sm text-gray-600" data-testid={`${testId}.count`} data-count={items.length}>
          {t('calm.list.count.filtered', {
            shown: formatNumber(shown.length, locale),
            total: formatNumber(items.length, locale),
          })}
        </p>
      )}
    </div>
  );
}
