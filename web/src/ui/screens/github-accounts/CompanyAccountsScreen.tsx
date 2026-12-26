// Company GitHub accounts of an organization (ADR-078 sections 1 and 3, ADR-681, key model KM-35, route
// `/o/:org/github`): the organization's accounts by metadata – a GitHub App as "GitHub App <slug>[bot] of <org> ·
// connected <date>", any other company record as "Company account of <org> · connected <date>" – since no browser can
// open them (they are sealed to the organization's devices), and which one is the organization's default. A company
// account is a GitHub App of the organization's GitHub organization; a person's token is none (ADR-681). The browser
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
import '../../../core/i18n/lazy/github';
import { useState } from 'react';
import { useParams } from 'react-router-dom';
import {
  type CompanyIdentity,
  enabledWorkgroups,
  removeIdentity,
  setEnablement,
  setGithubDefault,
} from '../../../core/github/identities';
import { useI18n } from '../../i18n';
import { Dialog } from '../members/Dialog';
import { useAppEnv } from '../../shell/context';
import { useIdentities, useIdentityText } from '../../settings/sections/github/identities';
import { useReason } from '../../settings/sections/github/reason';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { ChangeFailed } from './Outdated';
import '../../../core/i18n/lazy/identities';
import { Card, CARD_BODY } from '../../calm/Card';
import { CopyButton } from '../../calm/CopyButton';
import { Info } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { StateLabel } from '../../calm/StateLabel';
import { useTableSort } from '../../calm/useTableSort';
import { DialogActions } from '../../responsive/Sheet';
import { BUTTON, DANGER, PRIMARY } from '../members/ActionDialog';

/** The setup guide of a GitHub App as company account (ADR-681), on GitHub. */
export const SETUP_GUIDE = 'https://github.com/DFXswiss/agent/blob/develop/docs/github-app-company-identity.md';

/** The agent-tool command that gives the App of the company record `id` a new key (`file`: the key file's placeholder
 *  in the active language). */
export const appKeyCommand = (org: string, appId: number, id: string, file: string): string =>
  `agent-platform github connect --org ${org} --app-id ${appId} --private-key ${file} --identity ${id}`;

type Open =
  | { readonly kind: 'remove'; readonly identity: CompanyIdentity }
  | { readonly kind: 'key'; readonly identity: CompanyIdentity }
  | { readonly kind: 'workgroups'; readonly id: string; readonly chosen: readonly string[] }
  | null;

/** The active workgroups of the organization with their names (the ID while no name is known), sorted by name. */
function activeWorkgroups(
  workgroups: ReadonlyMap<string, { readonly id: string; readonly archivedSeq: number | null }>,
  names: ReadonlyMap<string, string>,
): { readonly id: string; readonly name: string }[] {
  return [...workgroups.values()]
    .filter((wg) => wg.archivedSeq === null)
    .map((wg) => ({ id: wg.id, name: names.get(wg.id) ?? wg.id }))
    .sort((a, b) => a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
}

/** The company accounts as the design's card table, ordered by a column on request. */
function AccountsTable({
  columns,
  accounts,
}: {
  readonly columns: readonly Column<CompanyIdentity>[];
  readonly accounts: readonly CompanyIdentity[];
}) {
  const { t, locale } = useI18n();
  const sorted = useTableSort(columns, accounts, { locale });
  return (
    <ResponsiveTable
      label={t('identities.company.title')}
      columns={columns}
      rows={sorted.rows}
      limit={sorted.rows.length}
      getKey={(identity) => identity.id}
      sort={sorted.sort}
      onSort={sorted.onSort}
      rowAttributes={(identity) => ({ 'data-testid': 'company-github.item', 'data-identity': identity.id })}
      testId="company-github.list"
    />
  );
}

export function CompanyAccountsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const { state: log, userId } = useOrgView(org);
  const directory = useDirectory(org, log !== null);
  const { state, error, reload } = useIdentities();
  const text = useIdentityText(directory.orgName);
  const [open, setOpen] = useState<Open>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<unknown>(null);
  if (log === null)
    return (
      <p className="p-4" data-testid="company-github.unverified">
        {t('identities.unverified')}
      </p>
    );
  if (log.private)
    return (
      <Page
        head={
          <PageHead
            title={t('identities.company.title')}
            info={
              <Info topic={t('identities.company.title')} testId="company-github.private.info">
                {t('identities.company.private.about')}
              </Info>
            }
          />
        }
        testId="company-github.screen"
      >
        <p data-testid="company-github.private">{t('identities.company.private')}</p>
      </Page>
    );
  const admin = userId !== null && log.isAdmin(userId);
  const workgroups = activeWorkgroups(log.workgroups, directory.workgroups);
  const accounts = state.identities.filter(
    (item): item is CompanyIdentity => item.status === 'company' && item.ownerId === org,
  );
  const orgDefault = state.defaults.find((item) => item.scope === 'org' && item.scopeId === org)?.identityId ?? null;
  const statusOf = (identity: CompanyIdentity): 'default' | 'connected' | 'unverifiable' =>
    identity.revokedAuthor === true ? 'unverifiable' : identity.id === orgDefault ? 'default' : 'connected';
  const namedOf = (identity: CompanyIdentity) => {
    const enabled = enabledWorkgroups(state.enablement, identity.id);
    return enabled === null ? [] : workgroups.filter((wg) => enabled.includes(wg.id));
  };
  const enabledText = (identity: CompanyIdentity) => {
    if (enabledWorkgroups(state.enablement, identity.id) === null) return t('identities.company.workgroups.all');
    const named = namedOf(identity);
    return named.length === 0 ? t('identities.company.workgroups.none') : named.map((wg) => wg.name).join(', ');
  };
  const done = () => {
    setOpen(null);
    reload();
  };
  const act = async (action: () => Promise<void>) => {
    setBusy(true);
    setFailed(null);
    try {
      await action();
      done();
    } catch (caught) {
      setFailed(caught);
    } finally {
      setBusy(false);
    }
  };
  const columns: readonly Column<CompanyIdentity>[] = [
    {
      id: 'name',
      header: t('identities.company.column.account'),
      kind: 'title',
      sortable: true,
      sortValue: (identity) => text(identity),
      cell: (identity) => (
        <span className="flex min-w-0 flex-col">
          <span className="break-all" data-testid="company-github.label">
            {text(identity)}
          </span>
          {/* a revoked agent wrote it: the devices refuse it until it is connected again (ADR-082 §9.14) */}
          {identity.revokedAuthor === true && (
            <span className="text-sm font-normal text-gray-600" data-testid="company-github.unverifiable.reason">
              {t('identities.company.unverifiable')}
            </span>
          )}
        </span>
      ),
    },
    {
      id: 'status',
      header: t('identities.company.column.status'),
      kind: 'status',
      sortable: true,
      sortValue: (identity) => statusOf(identity),
      cell: (identity) => {
        const status = statusOf(identity);
        return (
          <StateLabel
            label={t(`identities.company.status.${status}`)}
            tone={status === 'unverifiable' ? 'bad' : status === 'default' ? 'good' : 'neutral'}
            code={status}
            testId={
              status === 'default'
                ? 'company-github.default'
                : status === 'unverifiable'
                  ? 'company-github.unverifiable'
                  : 'company-github.status'
            }
          />
        );
      },
    },
    {
      id: 'workgroups',
      header: t('identities.company.workgroups'),
      kind: 'extra',
      sortable: true,
      sortValue: (identity) => enabledText(identity),
      cell: (identity) => (
        <span className="text-sm text-gray-600" data-testid="company-github.workgroups">
          {enabledText(identity)}
        </span>
      ),
    },
    {
      id: 'menu',
      header: t('identities.company.column.actions'),
      kind: 'menu',
      cell: (identity) => {
        if (!admin) return null;
        const isDefault = identity.id === orgDefault;
        const items: RowMenuItem[] = [
          {
            id: 'workgroups',
            label: t('identities.company.workgroups.edit'),
            disabled: busy,
            // only active workgroups: an archived one keeps its row but has no checkbox, and the hub refuses it
            onSelect: () =>
              setOpen({ kind: 'workgroups', id: identity.id, chosen: namedOf(identity).map((wg) => wg.id) }),
            testId: 'company-github.workgroups.edit',
          },
        ];
        // one that is not verifiable is never made the default; one that is the default can be cleared
        if (isDefault || identity.revokedAuthor !== true)
          items.push({
            id: 'default',
            label: t(isDefault ? 'identities.default.clear' : 'identities.default.set'),
            disabled: busy,
            onSelect: () => void act(() => setGithubDefault(app.tasks, 'org', org, isDefault ? null : identity.id)),
            testId: isDefault ? 'company-github.clear-default' : 'company-github.make-default',
          });
        // a GitHub App gets a new key through the agent tool, never through a browser (ADR-681)
        if (identity.app !== null)
          items.push({
            id: 'key',
            label: t('identities.company.app.key.open'),
            onSelect: () => setOpen({ kind: 'key', identity }),
            testId: 'company-github.app-key.open',
          });
        items.push({
          id: 'remove',
          label: t('identities.remove'),
          onSelect: () => setOpen({ kind: 'remove', identity }),
          danger: true,
          testId: 'company-github.remove',
        });
        return <RowMenu name={text(identity)} items={items} testId="company-github.menu" />;
      },
    },
  ];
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
      {error !== null && (
        <div className="flex flex-col gap-2">
          <p role="alert" data-testid="company-github.load-failed">
            {t('identities.load-failed', { reason: reason(error) })}
          </p>
          <button type="button" className={`${BUTTON} self-start`} onClick={reload} data-testid="company-github.reload">
            {t('github.retry')}
          </button>
        </div>
      )}
      {state.status === 'unknown' && error === null && (
        <p data-testid="company-github.loading">{t('identities.loading')}</p>
      )}
      {(state.status === 'loaded' || accounts.length > 0) && (
        // the prototype's card "Company GitHub accounts" with its number, also around the empty state
        <Card title={t('identities.company.title')} count={accounts.length} testId="company-github.card">
          {accounts.length === 0 ? (
            <p className="px-4 pb-4 text-sm text-gray-600" data-testid="company-github.empty">
              {t('identities.company.none')}
            </p>
          ) : (
            <AccountsTable columns={columns} accounts={accounts} />
          )}
        </Card>
      )}
      {failed !== null && open?.kind !== 'remove' && open?.kind !== 'workgroups' && (
        <ChangeFailed org={org} error={failed} testId="company-github.failed" />
      )}
      {admin && (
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
      )}
      {open?.kind === 'workgroups' && (
        <Dialog
          title={t('identities.company.workgroups.edit')}
          testId="company-github.workgroups.form"
          busy={busy}
          onClose={() => setOpen(null)}
        >
          <fieldset className="flex flex-col gap-1">
            <legend className="sr-only">{t('identities.company.workgroups.edit')}</legend>
            {workgroups.map((wg) => (
              <label key={wg.id} className="flex min-h-11 items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={open.chosen.includes(wg.id)}
                  onChange={(event) =>
                    setOpen({
                      ...open,
                      chosen: event.target.checked
                        ? [...open.chosen, wg.id]
                        : open.chosen.filter((item) => item !== wg.id),
                    })
                  }
                  data-testid="company-github.workgroups.option"
                  data-wg={wg.id}
                />
                <span className="break-all">{wg.name}</span>
              </label>
            ))}
          </fieldset>
          {failed !== null && <ChangeFailed org={org} error={failed} testId="company-github.failed" />}
          <DialogActions>
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => setOpen(null)}
              data-testid="company-github.workgroups.cancel"
            >
              {t('github.cancel')}
            </button>
            <button
              type="button"
              className={PRIMARY}
              disabled={busy}
              onClick={() => void act(() => setEnablement(app.tasks, open.id, open.chosen))}
              data-testid="company-github.workgroups.save"
            >
              {t('identities.company.workgroups.save')}
            </button>
          </DialogActions>
        </Dialog>
      )}
      {open?.kind === 'key' && open.identity.app !== null && (
        <Dialog
          title={t('identities.company.app.key.open')}
          testId="company-github.app-key"
          onClose={() => setOpen(null)}
          dismiss={t('identities.company.close')}
        >
          <p className="text-sm">{t('identities.company.app.key')}</p>
          {/* the command names the IDs the agent tool needs; it is no message of the catalog (rule E-19) */}
          <code className="break-all font-mono text-sm text-gray-900" data-testid="company-github.app-key.command">
            {appKeyCommand(org, open.identity.app.appId, open.identity.id, t('identities.company.app.key.file'))}
          </code>
          <CopyButton
            text={appKeyCommand(org, open.identity.app.appId, open.identity.id, t('identities.company.app.key.file'))}
            label={t('identities.company.copy-command')}
            copiedLabel={t('identities.company.copied')}
            testId="company-github.app-key.copy"
          />
        </Dialog>
      )}
      {open?.kind === 'remove' && (
        <Dialog
          title={t('identities.remove.title', { label: text(open.identity) })}
          testId="company-github.remove.dialog"
          busy={busy}
          onClose={() => setOpen(null)}
        >
          <p>{t('identities.company.remove.body')}</p>
          {failed !== null && <ChangeFailed org={org} error={failed} testId="company-github.remove.failed" />}
          <DialogActions>
            <button
              type="button"
              className={BUTTON}
              disabled={busy}
              onClick={() => setOpen(null)}
              data-testid="company-github.remove.cancel"
            >
              {t('github.cancel')}
            </button>
            <button
              type="button"
              className={DANGER}
              disabled={busy}
              onClick={() => void act(() => removeIdentity(app.tasks, open.identity.id))}
              data-testid="company-github.remove.confirm"
            >
              {t('identities.remove')}
            </button>
          </DialogActions>
        </Dialog>
      )}
    </Page>
  );
}
