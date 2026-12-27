// Company GitHub accounts of an organization (ADR-078 sections 1 and 3, ADR-681, key model KM-35, route
// `/o/:org/github`), the list page of these accounts itself (`FullListPage`): the organization's accounts by metadata – a GitHub App as "GitHub App <slug>[bot] of <org> ·
// connected <date>", any other company record as "Company account of <org> · connected <date>" – since no browser can
// open them (they are sealed to the organization's devices), and which one is the organization's default. A company
// account is a GitHub App of the organization's GitHub organization; a person's token is none (ADR-681). The browser
// cannot register one: admins see how in a dialog (the agent-tool command `agent-platform github connect --org <org> --app-id <id>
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
import { CheckPicker } from '../../lists/CheckPicker';
import type { RowProps } from '../../lists/WindowedList';
import { Dialog } from '../members/Dialog';
import { useAppEnv } from '../../shell/context';
import { useIdentities, useIdentityText } from '../../settings/sections/github/identities';
import { useReason } from '../../settings/sections/github/reason';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { ChangeFailed } from './Outdated';
import '../../../core/i18n/lazy/identities';
import { CopyButton } from '../../calm/CopyButton';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info, InfoField } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { StateLabel } from '../../calm/StateLabel';
import type { Tone } from '../../calm/tone';
import { DialogActions } from '../../responsive/Sheet';
import { BUTTON, DANGER, PRIMARY } from '../members/ActionDialog';

/** The setup guide of a GitHub App as company account (ADR-681), on GitHub. */
export const SETUP_GUIDE = 'https://github.com/DFXswiss/agent/blob/develop/docs/github-app-company-identity.md';

/** The agent-tool command that gives the App of the company record `id` a new key (`file`: the key file's placeholder
 *  in the active language). */
export const appKeyCommand = (org: string, appId: number, id: string, file: string): string =>
  `agent-platform github connect --org ${org} --app-id ${appId} --private-key ${file} --identity ${id}`;

type Open =
  | { readonly kind: 'register' }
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

type Status = 'default' | 'connected' | 'unverifiable';

const STATUS: Readonly<Record<Status, { readonly tone: Tone; readonly testId: string }>> = {
  default: { tone: 'good', testId: 'company-github.default' },
  connected: { tone: 'neutral', testId: 'company-github.status' },
  unverifiable: { tone: 'bad', testId: 'company-github.unverifiable' },
};

/** What a row shows: the account, its texts and what an admin may do with it (nothing for a member). */
interface AccountEntry {
  readonly identity: CompanyIdentity;
  readonly name: string;
  readonly status: Status;
  readonly enabled: string;
  readonly actions: readonly RowMenuItem[];
}

const accountKey = (entry: AccountEntry): string => entry.identity.id;
const accountAttributes = (entry: AccountEntry) => ({
  'data-testid': 'company-github.item',
  'data-identity': entry.identity.id,
});
const accountText = (entry: AccountEntry): string => `${entry.name} ${entry.enabled}`;

function AccountRow({ item }: RowProps<AccountEntry>) {
  const { t } = useI18n();
  const { identity, name, status, enabled, actions } = item;
  return (
    <div className="flex min-w-0 items-start gap-2">
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
          <span className="min-w-0 break-all font-semibold" data-testid="company-github.label">
            {name}
          </span>
          <StateLabel
            label={t(`identities.company.status.${status}`)}
            tone={STATUS[status].tone}
            code={status}
            testId={STATUS[status].testId}
          />
        </div>
        {/* a revoked agent wrote it: the devices refuse it until it is connected again (ADR-082 §9.14) */}
        {identity.revokedAuthor === true && (
          <span className="text-sm text-gray-600" data-testid="company-github.unverifiable.reason">
            {t('identities.company.unverifiable')}
          </span>
        )}
        <span className="min-w-0 text-sm text-gray-600 [overflow-wrap:anywhere]">
          {`${t('identities.company.workgroups')}: `}
          <span data-testid="company-github.workgroups">{enabled}</span>
        </span>
      </div>
      <RowMenu name={name} items={actions} testId="company-github.menu" />
    </div>
  );
}

export function CompanyAccountsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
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
  const statusOf = (identity: CompanyIdentity): Status =>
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
  const actionsOf = (identity: CompanyIdentity): readonly RowMenuItem[] => {
    if (!admin) return [];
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
    return items;
  };
  const entries = accounts.map((identity): AccountEntry => ({
    identity,
    name: text(identity),
    status: statusOf(identity),
    enabled: enabledText(identity),
    actions: actionsOf(identity),
  }));
  const collator = new Intl.Collator(locale, { sensitivity: 'base', numeric: true });
  const by = (value: (entry: AccountEntry) => string) => (a: AccountEntry, b: AccountEntry) =>
    collator.compare(value(a), value(b));
  const sorts: readonly SortDef<AccountEntry>[] = [
    { id: 'connected', label: t('identities.company.sort.connected'), compare: () => 0 },
    { id: 'name', label: t('identities.company.column.account'), compare: by((entry) => entry.name) },
    { id: 'status', label: t('identities.company.column.status'), compare: by((entry) => entry.status) },
    { id: 'workgroups', label: t('identities.company.workgroups'), compare: by((entry) => entry.enabled) },
  ];
  const rowFailed = failed !== null && open?.kind !== 'remove' && open?.kind !== 'workgroups';
  return (
    <>
      <FullListPage<AccountEntry>
        listId="github.accounts"
        title={t('identities.company.title')}
        info={
          <Info topic={t('identities.company.title')} testId="company-github.info">
            {t('identities.company.intro')}
          </Info>
        }
        {...(admin && {
          tools: (
            <button
              type="button"
              className={BUTTON}
              aria-haspopup="dialog"
              onClick={() => setOpen({ kind: 'register' })}
              data-testid="company-github.register.open"
            >
              {t('identities.company.register.title')}
            </button>
          ),
        })}
        {...((error !== null || rowFailed) && {
          intro: (
            <>
              {error !== null && (
                <div className="flex flex-col gap-2">
                  <p role="alert" data-testid="company-github.load-failed">
                    {t('identities.load-failed', { reason: reason(error) })}
                  </p>
                  <button
                    type="button"
                    className={`${BUTTON} self-start`}
                    onClick={reload}
                    data-testid="company-github.reload"
                  >
                    {t('github.retry')}
                  </button>
                </div>
              )}
              {rowFailed && <ChangeFailed org={org} error={failed} testId="company-github.failed" />}
            </>
          ),
        })}
        items={entries}
        getKey={accountKey}
        Row={AccountRow}
        rowAttributes={accountAttributes}
        text={accountText}
        sorts={sorts}
        ready={state.status === 'loaded' || accounts.length > 0}
        empty={
          state.status === 'loaded' ? (
            <p className="text-sm text-gray-600" data-testid="company-github.empty">
              {t('identities.company.none')}
            </p>
          ) : (
            error === null && <p data-testid="company-github.loading">{t('identities.loading')}</p>
          )
        }
        testId="company-github.screen"
      />
      {open?.kind === 'register' && (
        <Dialog
          title={t('identities.company.register.title')}
          testId="company-github.register"
          onClose={() => setOpen(null)}
          dismiss={t('identities.company.close')}
        >
          <InfoField
            info={
              <Info topic={t('identities.company.register.title')} testId="company-github.register.info">
                {t('identities.company.register.intro')}
              </Info>
            }
          >
            {/* the command as plain monospace text, "Copy command" below it (the prototype's pair code) */}
            <code className="break-all font-mono text-sm text-gray-900" data-testid="company-github.register.command">
              {t('identities.company.register.command', { org })}
            </code>
          </InfoField>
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
        </Dialog>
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
            <CheckPicker
              options={workgroups}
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
    </>
  );
}
