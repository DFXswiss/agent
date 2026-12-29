// The user's own GitHub accounts in the settings section "GitHub" (KOR-47, ADR-078, 06-web.md section 8.1): the first
// ten of the hub's list (the primary one, then the ones changed last), which reads no more than those, with the hub's
// total in the link to all of them (`AccountsScreen.tsx`), each verified and opened in the browser (login and
// display name, primary badge, origin, scopes, signing key, connection date – never the token), with "Make primary"
// (`PUT /v1/github-identities/{id}/primary`), "Reconnect" (`github.connect` with `identity_id`: same record, version +
// 1) and, for further accounts, "Disconnect" (confirmation, `DELETE /v1/github-identities/{id}`); the primary account is
// disconnected with the section's own flow above. "Add another account" connects a further account (`github.connect`
// without `identity_id`, optionally with a signing key). After every change the identities and the primary connection
// are loaded again. Texts from GitHub are rendered as text only.
import { PREVIEW } from '../../../../core/org/pages';
import { Overview, OverviewList } from '../../../calm/Overview';
import { useI18n } from '../../../i18n';
import { ConnectPanel } from './ConnectPanel';
import { identityKey } from './identities';
import {
  BUTTON,
  firstOwn,
  OwnAccountRow,
  ownAttributes,
  OwnDialog,
  type OwnItem,
  OwnLoadFailed,
  OwnNotices,
  useOwnAccounts,
} from './own';

export function GithubAccounts(props: {
  readonly primaryConnected: boolean;
  /** Counts the changes of the primary connection above: the accounts are read again with each. */
  readonly changes: number;
}) {
  const { primaryConnected, changes } = props;
  const { t } = useI18n();
  const accounts = useOwnAccounts(PREVIEW, changes);
  const { known, error, items, list, open, setOpen } = accounts;
  const unread = error !== null && <OwnLoadFailed code={error} onRetry={list.reload} />;
  if (!known || (items.length === 0 && !primaryConnected)) return unread || null;
  return (
    <section className="flex flex-col gap-4" aria-labelledby="github-accounts-title" data-testid="github.accounts">
      <h3 id="github-accounts-title" className="font-semibold">
        {t('identities.own.title')}
      </h3>
      {/* a read that failed later leaves the accounts read before */}
      {unread}
      <Overview
        total={list.total}
        more={list.more}
        allTo="/settings/connections/github"
        testId="github.accounts.overview"
      >
        <OverviewList<OwnItem>
          items={firstOwn(items)}
          getKey={identityKey}
          Row={OwnAccountRow}
          rowAttributes={ownAttributes}
          label={t('identities.own.title')}
          testId="github.accounts.list"
        />
      </Overview>
      <OwnNotices accounts={accounts} />
      {open?.kind === 'add' ? (
        <ConnectPanel
          title={t('identities.add')}
          options={{}}
          onConnected={accounts.refresh}
          onClose={() => setOpen(null)}
          testId="github.accounts.add-panel"
        />
      ) : (
        <button
          type="button"
          className={`${BUTTON} self-start`}
          onClick={() => setOpen({ kind: 'add' })}
          data-testid="github.accounts.add"
        >
          {t('identities.add')}
        </button>
      )}
      <OwnDialog accounts={accounts} />
    </section>
  );
}
