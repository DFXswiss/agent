// The audit screen (06-web.md section 9.2, route `/o/:org/audit`, right org:member; an admin sees every row of the org,
// a member the rows of the workgroups it reads and its own actions, 03-api.md section 4.11). Admins verify the chain.
// The page is the list of the audit rows alone: its filters in the design's card, then every row the hub finds under
// them, the newest or the oldest first, read page by page while the list is scrolled.
import { useParams } from 'react-router-dom';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import {
  type AuditItem,
  AuditLine,
  attributes,
  keyOf,
  MAX_ROWS,
  useAuditView,
  VerifyButton,
  VerifyResultBlock,
} from './AuditView';

export function AuditScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const { admin, query, ready, items, sorts, paging, filterCard, failure, none } = useAuditView(org, null);
  return (
    <FullListPage<AuditItem>
      listId="audit"
      title={t('audit.title')}
      {...(admin && { tools: <VerifyButton org={org} /> })}
      intro={
        <>
          {filterCard}
          {failure}
          {admin && <VerifyResultBlock org={org} />}
        </>
      }
      {...(sorts !== undefined && { sorts })}
      sortStays
      items={items}
      getKey={keyOf}
      Row={AuditLine}
      rowAttributes={attributes}
      maxRows={MAX_ROWS}
      // the filters stand in the card of the audit; the hub names no number of the rows, so the page states none (E-101)
      narrowedBy={query}
      uncounted
      ready={ready || paging.hasMore}
      empty={none}
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={paging.loadMore}
      testId="audit"
    />
  );
}
