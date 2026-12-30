// The filters of the open pull requests linked to tasks of a workgroup, on their list page
// (`../pulls/PullsHubLists.tsx`); a figure of the page "Pull Requests" sets one of them (`OnePullsPage`).
import { useMemo } from 'react';
import { AUTO_FILTERS, STATE_FILTERS } from '../../../core/pulls/order';
import type { FilterDef } from '../../calm/FilterBar';
import { useI18n } from '../../i18n';

/** The keys of the address of the filters of the open list. */
export const LINK_FILTER_KEYS = ['state', 'auto'] as const;

/** The filters "State" and "Auto-merge" of the open list. */
export function useLinkFilters(): readonly FilterDef[] {
  const { t } = useI18n();
  return useMemo(
    () => [
      {
        key: 'state',
        label: t('pulls.filter.state'),
        options: STATE_FILTERS.map((value) => ({ value, label: t(`pulls.filter.state.${value}`) })),
      },
      {
        key: 'auto',
        label: t('pulls.filter.auto'),
        options: AUTO_FILTERS.map((value) => ({ value, label: t(`pulls.filter.auto.${value}`) })),
      },
    ],
    [t],
  );
}
