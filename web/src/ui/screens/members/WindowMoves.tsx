// The moves of a card table's window (`useRowWindow`): "N above – show" and "N more – show" as quiet buttons below
// the card, only while rows stand outside the window, and "Load more" of a list the hub hands out page by page.
import '../../../core/i18n/lazy/lists';
import { useI18n } from '../../i18n';
import type { ListPaging } from '../../../core/lists/window';
import { BUTTON } from './ActionDialog';
import type { RowWindow } from './lists';

export function WindowMoves(props: {
  readonly window: Pick<RowWindow<unknown>, 'above' | 'below' | 'earlier' | 'later'>;
  /** The catalog keys of the two moves (with `{count}`). */
  readonly above: string;
  readonly below: string;
  readonly paging?: ListPaging;
  readonly testId: string;
  /** The test id of "Load more" where a page keeps its own (default `<testId>.load-more`). */
  readonly loadMoreTestId?: string;
}) {
  const { window, paging, testId } = props;
  const { t } = useI18n();
  const more = paging !== undefined && paging.hasMore;
  if (window.above === 0 && window.below === 0 && !more) return null;
  return (
    <div className="flex flex-wrap items-center gap-2">
      {window.above > 0 && (
        <button type="button" className={BUTTON} onClick={window.earlier} data-testid={`${testId}.above`}>
          {t(props.above, { count: window.above })}
        </button>
      )}
      {window.below > 0 && (
        <button type="button" className={BUTTON} onClick={window.later} data-testid={`${testId}.below`}>
          {t(props.below, { count: window.below })}
        </button>
      )}
      {more && (
        <button
          type="button"
          className={BUTTON}
          disabled={paging.loading}
          onClick={paging.loadMore}
          data-testid={props.loadMoreTestId ?? `${testId}.load-more`}
        >
          {paging.loading ? t('lists.loading') : t('lists.load-more')}
        </button>
      )}
    </div>
  );
}
