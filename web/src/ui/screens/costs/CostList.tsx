// One list of a page of the cost monitoring that shows other things as well (ADR-1010, 06-web.md section 9.3) as a card:
// its title and the hub's count, the card table of its first rows, and "Show all {n}" to its full list. The rows are the
// ones the hub answered in its order; a head orders them only when they are the whole list, because the order of a part
// says nothing of the rest (the full list orders by the hub). `linked`: the way to the full list stands also below a whole
// one.
import '../../../core/i18n/lazy/calm';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { Card } from '../../calm/Card';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import type { RowAttributes } from '../../lists/WindowedList';

export function CostList<T>(props: {
  readonly title: string;
  readonly label: string;
  readonly columns: readonly Column<T>[];
  readonly items: readonly T[];
  readonly getKey: (item: T) => string;
  readonly rowAttributes: (item: T) => RowAttributes;
  /** The most rows shown, the `limit` of the page's request (at most 10). */
  readonly limit: number;
  readonly total: number;
  readonly allTo: string;
  readonly none: string;
  /** The full list can do what the card cannot (a search): the way there stands also below a list that is whole. */
  readonly linked?: boolean;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const { sort, onSort, rows } = useTableSort(props.columns, props.items, { locale });
  const whole = props.total <= props.limit;
  return (
    <section className="min-w-0" data-testid={props.testId}>
      <Card title={props.title} count={props.items.length === 0 ? null : props.total}>
        {props.items.length === 0 ? (
          <p className="px-4 pb-4 text-sm text-gray-600" data-testid={`${props.testId}.none`}>
            {props.none}
          </p>
        ) : (
          <>
            <ResponsiveTable
              label={props.label}
              columns={props.columns}
              rows={whole ? rows : props.items.slice(0, props.limit)}
              getKey={props.getKey}
              {...(whole && { sort, onSort })}
              rowAttributes={props.rowAttributes}
              testId={`${props.testId}.list`}
            />
            {/* the way to the full list (ADR-796 C3), in the card's inset below its rows */}
            {(!whole || props.linked === true) && (
              <div className="border-t border-gray-200 px-4 py-2">
                <Link
                  className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8"
                  to={props.allTo}
                  data-testid={`${props.testId}.overview.show-all`}
                  data-total={props.total}
                >
                  {t('calm.overview.show-all', { count: formatNumber(props.total, locale) })}
                </Link>
              </div>
            )}
          </>
        )}
      </Card>
    </section>
  );
}
