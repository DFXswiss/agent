// What a paged hub list shows beside its rows (`usePagedList`): the note that the hub cut its unpaged answer at its
// cap. "Load more" while no row is shown yet but older pages exist (a page whose rows the verified log filtered out
// entirely) is the windowed list's own button, below its empty state.
import { useI18n } from '../../i18n';
import type { PagedList } from './usePagedList';

export function PagedNotes(props: {
  readonly list: Pick<PagedList<unknown>, 'truncated'>;
  /** The catalog key of the truncation note. */
  readonly note: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  if (!props.list.truncated) return null;
  return (
    <p className="rounded bg-gray-100 p-3 text-gray-800" role="note" data-testid={`${props.testId}.truncated`}>
      {t(props.note)}
    </p>
  );
}
