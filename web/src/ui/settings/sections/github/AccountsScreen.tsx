// Every GitHub account of the user, the list page `/settings/connections/github` below the page "Connections" (06-web.md
// section 8.1): the account changed last first, or by name, each with the same facts and actions as in the section
// "GitHub". The hub answers with every account at once, so the search and the order cover all of them. An account is
// added in the section, not here.
import { FullListPage } from '../../../calm/FullListPage';
import { useI18n } from '../../../i18n';
import { useListSorts } from '../../../screens/task/work/sorts';
import {
  OwnAccountRow,
  ownAttributes,
  OwnDialog,
  type OwnItem,
  ownKey,
  OwnLoadFailed,
  OwnNotices,
  useOwnAccounts,
} from './own';

const labelOf = ({ label }: OwnItem): string => label;
const connecting = (item: OwnItem): boolean => item.connecting;

export function AccountsScreen() {
  const { t } = useI18n();
  const accounts = useOwnAccounts();
  const { known, error, items, failed, notMoved } = accounts;
  const sorts = useListSorts(items, ownKey, { given: 'newest', back: true, name: labelOf });
  return (
    <>
      <FullListPage<OwnItem>
        listId="settings.github"
        title={t('identities.own.title')}
        back={{ to: '/settings/connections', label: t('shell.page.connections') }}
        {...((error !== null || failed !== null || notMoved !== null) && {
          intro: (
            <>
              {error !== null && <OwnLoadFailed code={error} onRetry={accounts.reload} />}
              <OwnNotices accounts={accounts} />
            </>
          ),
        })}
        items={items}
        getKey={ownKey}
        Row={OwnAccountRow}
        rowAttributes={ownAttributes}
        text={labelOf}
        held={connecting}
        searchLabel={t('identities.search')}
        searchPlaceholder={t('identities.search')}
        sorts={sorts}
        ready={known}
        empty={
          known ? (
            <p data-testid="github.accounts.all.empty">{t('identities.own.none')}</p>
          ) : (
            error === null && <p data-testid="github.accounts.all.loading">{t('identities.loading')}</p>
          )
        }
        testId="github.accounts.all"
      />
      <OwnDialog accounts={accounts} />
    </>
  );
}
