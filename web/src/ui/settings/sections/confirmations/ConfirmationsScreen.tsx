// Every open confirmation of a step of the person, the list page `/settings/confirmations` below the page "Account"
// (06-web.md section 8.3, ADR-1750 gap G1): newest first, read page by page as the list is scrolled, each confirmed or
// declined as in the section (`rows.tsx`). The search covers the step in words, the agent and the target; the orders
// are the hub's and its reverse, the request that has waited longest first. While the feature `step_confirmation` is off there is no such page, as there
// is no such section.
import '../../../../core/i18n/lazy/confirmations';
import '../../../../core/i18n/lazy/lists';
import { useCallback } from 'react';
import { STEP_CONFIRMATION } from '../../../../core/account/stepConfirmations';
import { LIMIT } from '../../../../core/org/pages';
import { featureOn } from '../../../../core/work/features';
import { FullListPage } from '../../../calm/FullListPage';
import { Info } from '../../../calm/Info';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { NotAvailable } from '../../../screens/errors/pages';
import { useListSorts } from '../../../screens/task/work/sorts';
import { useAppEnv } from '../../../shell/context';
import {
  confirmationAttributes,
  type ConfirmationItem,
  confirmationKey,
  ConfirmationRow,
  ConfirmationsNotice,
  useConfirmations,
  useStepText,
} from './rows';

export function ConfirmationsScreen() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const on = useStore((state) => featureOn(state.config.config, STEP_CONFIRMATION), app.store);
  const { list, items, notice } = useConfirmations(LIMIT, on);
  const sorts = useListSorts(items, confirmationKey, { given: 'newest', back: true }, list.paging);
  const words = useStepText();
  const text = useCallback(
    ({ row, agent }: ConfirmationItem) => [words(row), agent, row.target].join(' '),
    [words],
  );
  if (!on) return <NotAvailable testId="confirmations.not-available" />;
  const none = list.rows === null ? 'lists.loading' : 'confirmations.none';
  return (
    <FullListPage<ConfirmationItem>
      listId="settings.confirmations"
      title={t('confirmations.title')}
      info={
        <Info topic={t('confirmations.title')} testId="confirmations.all.info">
          {t('confirmations.explain')}
        </Info>
      }
      back={{ to: '/settings', label: t('shell.page.account-title') }}
      {...((notice !== null || list.code !== null) && { intro: <ConfirmationsNotice text={notice} list={list} /> })}
      items={items}
      getKey={confirmationKey}
      Row={ConfirmationRow}
      rowAttributes={confirmationAttributes}
      text={text}
      sorts={sorts}
      ready={list.rows !== null}
      empty={
        (list.rows !== null || list.code === null) && (
          <p className="text-gray-600" data-testid={none}>
            {t(none)}
          </p>
        )
      }
      hasMore={list.paging.hasMore}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="confirmations.all"
    />
  );
}
