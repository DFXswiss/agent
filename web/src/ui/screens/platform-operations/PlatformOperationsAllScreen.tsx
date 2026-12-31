// Every item of the operation, the list page `/platform/operations/all` of the operations page (06-web.md section 7.8,
// right platform:admin; calm pages C4): the same facts per item as there (`operations-list.tsx`, `ColumnRow`), by kind, so
// the items of one kind stand together, or the worst first. Both orders are the hub's, which the page asks for (E-101),
// and so is the number of items. The hub answers at most `OPERATIONS_MAX`; beyond them the page says how many of how
// many it shows.
import '../../../core/i18n/lazy/platform-operations';
import { useMemo } from 'react';
import { SORT_KEY } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { isOld, OPERATIONS_MAX } from '../../../core/platform/operations';
import { type ColumnItem, ColumnRow } from '../../calm/ColumnRow';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven } from '../../calm/orders';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import { NotAvailable } from '../errors/pages';
import { sameValue } from '../members/lists';
import { usePlatformAdmin } from '../platform-fleet/usePlatformAdmin';
import {
  OperationsInfo,
  type OperationsRow,
  operationsRows,
  rowAttributes,
  rowKey,
  useOperationsColumns,
} from './operations-list';
import { OPERATIONS_PATH } from './paths';
import { useOperations } from './useOperations';

type Item = ColumnItem<OperationsRow>;

const itemKey = (item: Item) => rowKey(item.row);
const itemAttributes = (item: Item) => rowAttributes(item.row);

const TEXTS = {
  failed: 'platform-operations.failed',
  loading: 'platform-operations.loading',
  testId: 'platform-operations',
} as const;

export function PlatformOperationsAllScreen() {
  const { t, locale } = useI18n();
  const admin = usePlatformAdmin();
  const order = useQueryParam(SORT_KEY)[0] === 'state' ? 'state' : 'kind';
  const read = useOperations(admin === true, order, OPERATIONS_MAX);
  const { answer, now } = read;
  const columns = useOperationsColumns();
  const items = useMemo(
    () => operationsRows(answer?.items ?? [], now).map((row): Item => ({ row, columns })),
    [answer, now, columns],
  );
  const sorts = useMemo(
    (): readonly SortDef<Item>[] =>
      (['kind', 'state'] as const).map((id) => ({ id, label: t(`platform-operations.sort.${id}`), compare: asGiven })),
    [t],
  );
  if (admin === false) return <NotAvailable testId="platform-operations.forbidden" />;
  const summary = answer?.summary ?? null;
  const total = summary !== null && !isOld(summary, now) ? summary.total : null;
  const count = formatNumber(OPERATIONS_MAX, locale);
  return (
    <FullListPage<Item>
      title={t('platform-operations.all')}
      info={<OperationsInfo />}
      back={{ to: OPERATIONS_PATH, label: t('platform-operations.title') }}
      listId="platform-operations"
      {...(answer !== null &&
        (read.error !== null || answer.truncated) && {
          intro: (
            <>
              <StaleFailure read={read} {...TEXTS} />
              {answer.truncated && (
                <p className="text-sm text-gray-700" role="note" data-testid="platform-operations.truncated">
                  {total === null
                    ? t('platform-operations.truncated', { count })
                    : t('platform-operations.truncated.of', { count, total: formatNumber(total, locale) })}
                </p>
              )}
            </>
          ),
        })}
      byHub={{
        searched: false,
        narrowed: false,
        asked: order,
        resting: false,
        total,
      }}
      items={items}
      getKey={itemKey}
      Row={ColumnRow}
      same={sameValue}
      rowAttributes={itemAttributes}
      sorts={sorts}
      ready={answer !== null}
      empty={
        answer === null ? (
          <ReadState read={read} {...TEXTS} />
        ) : (
          <p className="text-sm text-gray-600" data-testid="platform-operations.empty">
            {t('platform-operations.empty')}
          </p>
        )
      }
      testId="platform-operations.all"
    />
  );
}
