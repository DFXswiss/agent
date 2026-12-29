// Every company GitHub account of an organization, the list page `/o/:org/github/all` of the page "Company GitHub
// accounts" (06-web.md section 8.1): in the hub's order (the default, then the ones changed last) or by a column of the
// table there, each with the same facts and the same row menu. The hub's list is read page by page; a page holds more
// accounts than an organization may have, so the search and the order cover all of them. How a GitHub App is
// registered stands on the page itself.
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { type ColumnItem, ColumnRow, columnSorts } from '../../calm/ColumnRow';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven } from '../../calm/orders';
import { useI18n } from '../../i18n';
import { ACCOUNTS_PAGE } from '../../settings/sections/github/identities';
import {
  accountAttributes,
  accountKey,
  CompanyClosed,
  CompanyDialogs,
  CompanyLoadFailed,
  type CompanyRow,
  companyPath,
  CompanyFailed,
  useCompanyAccounts,
} from './company';

type Item = ColumnItem<CompanyRow>;

const itemKey = ({ row }: Item): string => accountKey(row);
const itemAttributes = ({ row }: Item) => accountAttributes(row);
const itemText = ({ row }: Item): string => `${row.label} ${row.workgroups}`;

export function CompanyAccountsAllScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const view = useCompanyAccounts(org, ACCOUNTS_PAGE);
  const { columns, rows, list, known, error, failed } = view;
  const sorts = useMemo<readonly SortDef<Item>[]>(
    () => [
      { id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven },
      ...columnSorts<CompanyRow>(columns, locale),
    ],
    [t, columns, locale],
  );
  if (view.closed !== null) return <CompanyClosed closed={view.closed} />;
  return (
    <>
      <FullListPage<Item>
        listId="github.company"
        title={t('identities.company.title')}
        back={{ to: companyPath(org), label: t('identities.company.title') }}
        {...((error !== null || failed !== null) && {
          intro: (
            <>
              {error !== null && <CompanyLoadFailed code={error} onRetry={list.reload} />}
              <CompanyFailed view={view} />
            </>
          ),
        })}
        items={rows.map((row): Item => ({ row, columns }))}
        getKey={itemKey}
        Row={ColumnRow}
        rowAttributes={itemAttributes}
        text={itemText}
        searchLabel={t('identities.search')}
        searchPlaceholder={t('identities.search')}
        sorts={sorts}
        ready={known}
        empty={
          known ? (
            <p data-testid="company-github.empty">{t('identities.company.none')}</p>
          ) : (
            error === null && <p data-testid="company-github.loading">{t('identities.loading')}</p>
          )
        }
        hasMore={list.paging.hasMore}
        loading={list.paging.loading}
        failed={list.paging.failed}
        onLoadMore={list.paging.loadMore}
        testId="company-github.all"
      />
      <CompanyDialogs view={view} />
    </>
  );
}
