// The company GitHub accounts of an organization as their page (`CompanyAccountsScreen.tsx`, the first ten) and their
// list page (`CompanyAccountsAllScreen.tsx`) show them: `useCompanyAccounts` holds the accounts, the columns with the row
// menu and the changes, `CompanyDialogs` asks and says what one change needs. What the accounts are, and who changes
// them, stands at the page.
import '../../../core/i18n/lazy/github';
import '../../../core/i18n/lazy/identities';
import { useCallback, useState } from 'react';
import {
  type CompanyIdentity,
  forgetIdentities,
  type ListedIdentity,
  readIdentityPage,
  removeIdentity,
  setEnablement,
  setGithubDefault,
} from '../../../core/github/identities';
import { CopyButton } from '../../calm/CopyButton';
import { Info } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import type { Column } from '../../calm/ResponsiveTable';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { StateLabel } from '../../calm/StateLabel';
import { useI18n } from '../../i18n';
import { CheckPicker } from '../../lists/CheckPicker';
import { DialogActions } from '../../responsive/Sheet';
import { identityKey, useIdentityText } from '../../settings/sections/github/identities';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { BUTTON, DANGER, PRIMARY } from '../members/ActionDialog';
import { Dialog } from '../members/Dialog';
import { type PagedList, usePagedList } from '../members/usePagedList';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { ChangeFailed } from './Outdated';

export const companyPath = (org: string): string => `/o/${encodeURIComponent(org)}/github`;

/** The agent-tool command that gives the App of the company record `id` a new key (`file`: the key file's placeholder
 *  in the active language). */
const appKeyCommand = (org: string, appId: number, id: string, file: string): string =>
  `agent-platform github connect --org ${org} --app-id ${appId} --private-key ${file} --identity ${id}`;

type Open =
  | { readonly kind: 'remove'; readonly identity: CompanyIdentity; readonly label: string }
  | { readonly kind: 'key'; readonly identity: CompanyIdentity }
  | { readonly kind: 'workgroups'; readonly id: string; readonly chosen: readonly string[] }
  | null;

/** One account with what its cells show. */
export interface CompanyRow {
  readonly identity: CompanyIdentity;
  /** The organization's default, also one that is not verifiable. */
  readonly isDefault: boolean;
  readonly label: string;
  readonly status: 'default' | 'connected' | 'unverifiable';
  /** The workgroups it is enabled for, as one text. */
  readonly workgroups: string;
  /** The active ones among them. */
  readonly enabled: readonly string[];
}

interface Workgroup {
  readonly id: string;
  readonly name: string;
}

export interface CompanyView {
  readonly org: string;
  /** Why the page lists nothing: the log is not verified yet, or the organization is private. */
  readonly closed: 'unverified' | 'private' | null;
  readonly admin: boolean;
  /** Whether the accounts were read; they stay when a later read fails (`error`). */
  readonly known: boolean;
  readonly error: string | null;
  /** The hub's list of them: its total, its further pages, its reading again. */
  readonly list: Pick<PagedList<ListedIdentity>, 'total' | 'more' | 'paging' | 'reload'>;
  readonly rows: readonly CompanyRow[];
  readonly columns: readonly Column<CompanyRow>[];
  readonly workgroups: readonly Workgroup[];
  readonly open: Open;
  readonly setOpen: (open: Open) => void;
  readonly busy: boolean;
  readonly failed: unknown;
  readonly act: (action: () => Promise<void>) => void;
}

/** The active workgroups of the organization with their names (the ID while no name is known), sorted by name. */
function activeWorkgroups(
  workgroups: ReadonlyMap<string, { readonly id: string; readonly archivedSeq: number | null }>,
  names: ReadonlyMap<string, string>,
): Workgroup[] {
  return [...workgroups.values()]
    .filter((wg) => wg.archivedSeq === null)
    .map((wg) => ({ id: wg.id, name: names.get(wg.id) ?? wg.id }))
    .sort((a, b) => a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
}

const NO_WORKGROUPS = new Map<string, { readonly id: string; readonly archivedSeq: number | null }>();

/** The columns of the accounts, the same in the table of the page and in the rows of its list page. */
function useColumns({
  org,
  admin,
  busy,
  setOpen,
  act,
}: Pick<CompanyView, 'org' | 'admin' | 'busy' | 'setOpen' | 'act'>): readonly Column<CompanyRow>[] {
  const { app } = useAppEnv();
  const { t } = useI18n();
  return [
    {
      id: 'name',
      header: t('identities.company.column.account'),
      kind: 'title',
      sortable: true,
      sortValue: ({ label }) => label,
      cell: ({ identity, label }) => (
        <span className="flex min-w-0 flex-col">
          <span className="break-all" data-testid="company-github.label">
            {label}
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
      sortValue: ({ status }) => status,
      cell: ({ status }) => (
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
      ),
    },
    {
      id: 'workgroups',
      header: t('identities.company.workgroups'),
      kind: 'extra',
      sortable: true,
      sortValue: ({ workgroups }) => workgroups,
      cell: ({ workgroups }) => (
        <span className="text-sm text-gray-600" data-testid="company-github.workgroups">
          {workgroups}
        </span>
      ),
    },
    {
      id: 'menu',
      header: t('identities.company.column.actions'),
      kind: 'menu',
      cell: ({ identity, isDefault, label, enabled }) => {
        if (!admin) return null;
        const items: RowMenuItem[] = [
          {
            id: 'workgroups',
            label: t('identities.company.workgroups.edit'),
            disabled: busy,
            // only active workgroups: an archived one keeps its row but has no checkbox, and the hub refuses it
            onSelect: () => setOpen({ kind: 'workgroups', id: identity.id, chosen: enabled }),
            testId: 'company-github.workgroups.edit',
          },
        ];
        // one that is not verifiable is never made the default; one that is the default can be cleared
        if (isDefault || identity.revokedAuthor !== true)
          items.push({
            id: 'default',
            label: t(isDefault ? 'identities.default.clear' : 'identities.default.set'),
            disabled: busy,
            onSelect: () => act(() => setGithubDefault(app.tasks, 'org', org, isDefault ? null : identity.id)),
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
          onSelect: () => setOpen({ kind: 'remove', identity, label }),
          danger: true,
          testId: 'company-github.remove',
        });
        return <RowMenu name={label} items={items} testId="company-github.menu" />;
      },
    },
  ];
}

/** The company accounts of the organization, `limit` a page; a private organization has none and reads nothing. */
export function useCompanyAccounts(org: string, limit: number): CompanyView {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { state: log, userId } = useOrgView(org);
  const directory = useDirectory(org, log !== null);
  const read = useCallback(
    (before: string | null) => readIdentityPage(app.tasks, org, before, limit),
    [app, org, limit],
  );
  const list = usePagedList(read, identityKey, null, log !== null && !log.private);
  const text = useIdentityText(directory.orgName);
  const [open, setOpen] = useState<Open>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<unknown>(null);
  const admin = log !== null && userId !== null && log.isAdmin(userId);
  const workgroups = activeWorkgroups(log?.workgroups ?? NO_WORKGROUPS, directory.workgroups);
  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setFailed(null);
    try {
      await action();
      setOpen(null);
      list.reload();
      // the choices and the names of the tasks need every account: their own views load them
      forgetIdentities(app.tasks);
    } catch (caught) {
      setFailed(caught);
    } finally {
      setBusy(false);
    }
  };
  const act = (action: () => Promise<void>) => void run(action);
  const columns = useColumns({ org, admin, busy, setOpen, act });
  const rows = (list.rows ?? []).flatMap(({ identity, isDefault, wgs }): CompanyRow[] => {
    if (identity.status !== 'company') return [];
    const named = wgs === null ? [] : workgroups.filter((wg) => wgs.includes(wg.id));
    return [
      {
        identity,
        isDefault,
        label: text(identity),
        status: identity.revokedAuthor === true ? 'unverifiable' : isDefault ? 'default' : 'connected',
        workgroups:
          wgs === null
            ? t('identities.company.workgroups.all')
            : named.length === 0
              ? t('identities.company.workgroups.none')
              : named.map((wg) => wg.name).join(', '),
        enabled: named.map((wg) => wg.id),
      },
    ];
  });
  return {
    org,
    closed: log === null ? 'unverified' : log.private ? 'private' : null,
    admin,
    known: list.rows !== null,
    error: list.code,
    list,
    rows,
    columns,
    workgroups,
    open,
    setOpen,
    busy,
    failed,
    act,
  };
}

export const accountKey = ({ identity }: CompanyRow): string => identity.id;
export const accountAttributes = ({ identity }: CompanyRow) => ({
  'data-testid': 'company-github.item',
  'data-identity': identity.id,
});

/** The page of an organization whose accounts are not listed (`CompanyView.closed`). */
export function CompanyClosed({ closed }: { readonly closed: 'unverified' | 'private' }) {
  const { t } = useI18n();
  if (closed === 'unverified')
    return (
      <p className="p-4" data-testid="company-github.unverified">
        {t('identities.unverified')}
      </p>
    );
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
}

/** The failed read of the accounts, which can be repeated. */
export function CompanyLoadFailed({ code, onRetry }: { readonly code: string; readonly onRetry: () => void }) {
  const { t } = useI18n();
  const reason = useReason();
  return (
    <div className="flex flex-col gap-2">
      <p role="alert" data-testid="company-github.load-failed">
        {t('identities.load-failed', { reason: reason(code) })}
      </p>
      <button type="button" className={`${BUTTON} self-start`} onClick={onRetry} data-testid="company-github.reload">
        {t('github.retry')}
      </button>
    </div>
  );
}

/** Why the last change failed; a dialog that is open says it itself. */
export function CompanyFailed({ view }: { readonly view: CompanyView }) {
  const { org, open, failed } = view;
  if (failed === null || open?.kind === 'remove' || open?.kind === 'workgroups') return null;
  return <ChangeFailed org={org} error={failed} testId="company-github.failed" />;
}

function WorkgroupsDialog({
  view,
  open,
}: {
  readonly view: CompanyView;
  readonly open: { readonly kind: 'workgroups'; readonly id: string; readonly chosen: readonly string[] };
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { org, busy, failed, setOpen } = view;
  return (
    <Dialog
      title={t('identities.company.workgroups.edit')}
      testId="company-github.workgroups.form"
      busy={busy}
      onClose={() => setOpen(null)}
    >
      <fieldset className="flex flex-col gap-1">
        <legend className="sr-only">{t('identities.company.workgroups.edit')}</legend>
        <CheckPicker
          options={view.workgroups}
          chosen={open.chosen}
          onToggle={(id) =>
            setOpen({
              ...open,
              chosen: open.chosen.includes(id) ? open.chosen.filter((item) => item !== id) : [...open.chosen, id],
            })
          }
          attributes={(id) => ({ 'data-testid': 'company-github.workgroups.option', 'data-wg': id })}
          testId="company-github.workgroups.choices"
          label={t('lists.picker.workgroups')}
        />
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
          onClick={() => view.act(() => setEnablement(app.tasks, open.id, open.chosen))}
          data-testid="company-github.workgroups.save"
        >
          {t('identities.company.workgroups.save')}
        </button>
      </DialogActions>
    </Dialog>
  );
}

/** What one change of an account needs: its workgroups, the command of a new key, or the confirmation. */
export function CompanyDialogs({ view }: { readonly view: CompanyView }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { org, open, setOpen, busy, failed, act } = view;
  if (open?.kind === 'workgroups') return <WorkgroupsDialog view={view} open={open} />;
  if (open?.kind === 'key' && open.identity.app !== null) {
    const command = appKeyCommand(org, open.identity.app.appId, open.identity.id, t('identities.company.app.key.file'));
    return (
      <Dialog
        title={t('identities.company.app.key.open')}
        testId="company-github.app-key"
        onClose={() => setOpen(null)}
        dismiss={t('identities.company.close')}
      >
        <p className="text-sm">{t('identities.company.app.key')}</p>
        {/* the command names the IDs the agent tool needs; it is no message of the catalog (rule E-19) */}
        <code className="break-all font-mono text-sm text-gray-900" data-testid="company-github.app-key.command">
          {command}
        </code>
        <CopyButton
          text={command}
          label={t('identities.company.copy-command')}
          copiedLabel={t('identities.company.copied')}
          testId="company-github.app-key.copy"
        />
      </Dialog>
    );
  }
  if (open?.kind !== 'remove') return null;
  return (
    <Dialog
      title={t('identities.remove.title', { label: open.label })}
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
          onClick={() => act(() => removeIdentity(app.tasks, open.identity.id))}
          data-testid="company-github.remove.confirm"
        >
          {t('identities.remove')}
        </button>
      </DialogActions>
    </Dialog>
  );
}
