// Every item of the operation, the list page `/platform/operations/all` of the operations page (06-web.md section 7.8,
// right platform:admin; calm pages C4): the same facts per item as there (`operations-list.tsx`, `ColumnRow`), by kind, so
// the items of one kind stand together, or the worst first. Both orders are the hub's, which the page asks for (E-101),
// and so is the number of items. The hub answers at most `OPERATIONS_MAX`; beyond them the page says how many of how
// many it shows. The hub searches as well, among all its items and not only the ones shown: by their names and, for it
// knows no words, by the codes whose words on the page hold the text. The text stands in the fragment of the address, as
// on every list, and goes to the hub in the body of the request.
import '../../../core/i18n/lazy/platform-operations';
import { useMemo } from 'react';
import { SEARCH_KEY, searchMatches, SORT_KEY } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { RULE_IDS } from '../../../core/i18n/lazy/platform-alerts';
import { searchText } from '../../../core/lists/view';
import { isOld, numberedText, OPERATIONS_MAX, operationsSearch } from '../../../core/platform/operations';
import { type ColumnItem, ColumnRow } from '../../calm/ColumnRow';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven } from '../../calm/orders';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useRested } from '../../calm/useHubView';
import { useQueryParam, useUrlFilters } from '../../calm/useQuery';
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

const SEARCHED = [SEARCH_KEY];

const TEXTS = {
  failed: 'platform-operations.failed',
  loading: 'platform-operations.loading',
  testId: 'platform-operations',
} as const;

export function PlatformOperationsAllScreen() {
  const { t, locale } = useI18n();
  const admin = usePlatformAdmin();
  const order = useQueryParam(SORT_KEY)[0] === 'state' ? 'state' : 'kind';
  const typed = searchText(useUrlFilters(SEARCHED).values[SEARCH_KEY]!);
  const text = useRested(typed);
  const search = useMemo(() => {
    if (text === '') return null;
    const mark = t('platform-operations.numbered', { name: '', number: '' });
    const found = operationsSearch(text, RULE_IDS, (key) => searchMatches(t(key), text, locale));
    const numbered = numberedText(text, mark, t('platform-operations.unnamed'));
    return numbered === text ? found : { ...found, numbered };
  }, [text, t, locale]);
  const read = useOperations(admin === true, order, OPERATIONS_MAX, search);
  const { answer, now, searches } = read;
  const narrowed = searches && search !== null;
  const columns = useOperationsColumns();
  const items = useMemo(
    () => (answer === null ? [] : operationsRows(answer, now)).map((row): Item => ({ row, columns })),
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
                  {total === null || narrowed
                    ? t('platform-operations.truncated', { count })
                    : t('platform-operations.truncated.of', { count, total: formatNumber(total, locale) })}
                </p>
              )}
            </>
          ),
        })}
      byHub={{
        searched: searches,
        narrowed,
        asked: JSON.stringify([order, narrowed ? text : '']),
        resting: searches && typed !== text,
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
