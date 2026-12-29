// Company GitHub accounts of an organization (ADR-078 sections 1 and 3, ADR-681, key model KM-35, route
// `/o/:org/github`): the organization's accounts by metadata – a GitHub App as "GitHub App <slug>[bot] of <org> ·
// connected <date>", any other company record as "Company account of <org> · connected <date>" – since no browser can
// open them (they are sealed to the organization's devices), and which one is the organization's default: the first ten
// of the hub's list (the default, then the ones changed last) with its total and the link to all of them
// (`CompanyAccountsAllScreen.tsx`). A company account is a GitHub App of the organization's GitHub organization; a person's token is none (ADR-681). The browser
// cannot register one: admins see how (the agent-tool command `agent-platform github connect --org <org> --app-id <id>
// --private-key <file>` and the setup guide), and for each App the command that gives it a new key (`--identity`).
// Admins remove an account (confirmation, `DELETE /v1/github-identities/{id}`), set or clear the organization's
// default (`PUT /v1/github-defaults/org/{org}`; `409 peer_outdated` names the devices to update) and choose the
// workgroups each account is enabled for (ADR-113, `PUT /v1/github-identities/{id}/workgroups`; only there can a task
// choose it, a workgroup make it its default and the organization's default act). Members see the list and the enabled
// workgroups without controls. In a private organization the screen says that every GitHub action uses the task
// owner's own account and offers no company account. An organization whose log is not verified yet shows "being checked". An
// account whose newest version a revoked agent wrote (ADR-082 section 9.14) says "not verifiable": the devices refuse
// it until an admin connects it again with the agent tool, and it is not offered as the default (one that is the
// default can still be cleared).
import { useParams } from 'react-router-dom';
import { PREVIEW } from '../../../core/org/pages';
import { Card, CARD_BODY } from '../../calm/Card';
import { CopyButton } from '../../calm/CopyButton';
import { Info } from '../../calm/Info';
import { Overview } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
import { useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import {
  accountAttributes,
  accountKey,
  CompanyClosed,
  CompanyDialogs,
  CompanyFailed,
  CompanyLoadFailed,
  companyPath,
  type CompanyView,
  useCompanyAccounts,
} from './company';

/** The setup guide of a GitHub App as company account (ADR-681), on GitHub. */
export const SETUP_GUIDE = 'https://github.com/DFXswiss/agent/blob/develop/docs/github-app-company-identity.md';

/** The first ten company accounts as the design's card table, ordered by a column on request where they are all: ten of
 *  more would be put in an order that is not the list's. */
function AccountsTable({ view }: { readonly view: CompanyView }) {
  const { t, locale } = useI18n();
  const { org, columns, rows, list } = view;
  const sorted = useTableSort(columns, rows, { locale });
  return (
    <div className="[&>section>div]:px-4 [&>section>div]:pb-2">
      <Overview total={list.total} more={list.more} allTo={`${companyPath(org)}/all`} testId="company-github.overview">
        <ResponsiveTable
          label={t('identities.company.title')}
          columns={columns}
          rows={list.more ? rows : sorted.rows}
          getKey={accountKey}
          {...(!list.more && { sort: sorted.sort, onSort: sorted.onSort })}
          rowAttributes={accountAttributes}
          testId="company-github.list"
        />
      </Overview>
    </div>
  );
}

/** How an admin registers a GitHub App (module comment). */
function Register({ org }: { readonly org: string }) {
  const { t } = useI18n();
  return (
    <Card
      title={t('identities.company.register.title')}
      info={
        <Info topic={t('identities.company.register.title')} testId="company-github.register.info">
          {t('identities.company.register.intro')}
        </Info>
      }
      testId="company-github.register"
    >
      <div className={CARD_BODY}>
        {/* the command as plain monospace text, "Copy command" below it (the prototype's pair code) */}
        <code className="break-all font-mono text-sm text-gray-900" data-testid="company-github.register.command">
          {t('identities.company.register.command', { org })}
        </code>
        <div className="flex flex-wrap items-center gap-2">
          <CopyButton
            text={t('identities.company.register.command', { org })}
            label={t('identities.company.copy-command')}
            copiedLabel={t('identities.company.copied')}
            testId="company-github.register.copy"
          />
          <a
            className="inline-flex min-h-11 items-center text-sm text-blue-800 hover:underline md:min-h-8"
            href={SETUP_GUIDE}
            target="_blank"
            rel="noopener noreferrer"
            data-testid="company-github.register.guide"
          >
            {t('identities.company.register.guide')}
          </a>
        </div>
      </div>
    </Card>
  );
}

export function CompanyAccountsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const view = useCompanyAccounts(org, PREVIEW);
  const { rows, known, error } = view;
  if (view.closed !== null) return <CompanyClosed closed={view.closed} />;
  return (
    <Page
      head={
        <PageHead
          title={t('identities.company.title')}
          info={
            <Info topic={t('identities.company.title')} testId="company-github.info">
              {t('identities.company.intro')}
            </Info>
          }
        />
      }
      testId="company-github.screen"
    >
      {error !== null && <CompanyLoadFailed code={error} onRetry={view.list.reload} />}
      {!known && error === null && <p data-testid="company-github.loading">{t('identities.loading')}</p>}
      {known && (
        // the prototype's card "Company GitHub accounts" with its number, also around the empty state
        <Card title={t('identities.company.title')} count={view.list.total} testId="company-github.card">
          {rows.length === 0 ? (
            <p className="px-4 pb-4 text-sm text-gray-600" data-testid="company-github.empty">
              {t('identities.company.none')}
            </p>
          ) : (
            <AccountsTable view={view} />
          )}
        </Card>
      )}
      <CompanyFailed view={view} />
      {view.admin && <Register org={org} />}
      <CompanyDialogs view={view} />
    </Page>
  );
}
