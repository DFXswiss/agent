// The user's own GitHub accounts as the settings section "GitHub" (`Accounts.tsx`, the first ten) and their list page
// (`AccountsScreen.tsx`) show them: `useOwnAccounts` holds the accounts and their changes, `OwnAccountRow` is one of
// them, `OwnNotices` says what failed (a release that did not follow, with the way to all of its workgroups,
// `NotMovedAll.tsx`), `OwnDialog` asks before one is disconnected.
import '../../../../core/i18n/lazy/github';
import '../../../../core/i18n/lazy/identities';
import { useCallback, useState } from 'react';
import { loadGithub } from '../../../../core/github/connection';
import {
  type CompanyIdentity,
  forgetIdentities,
  type GithubIdentity,
  type ListedIdentity,
  makePrimary,
  readIdentityPage,
  removeIdentity,
} from '../../../../core/github/identities';
import { ReleaseNotMoved } from '../../../../core/github/release';
import { PREVIEW } from '../../../../core/org/pages';
import { requestErrorCode } from '../../../../core/requests/client';
import { type GithubNotMoved, setGithubNotMoved } from '../../../../core/store/slices/githubIdentities';
import { Overview, OverviewList } from '../../../calm/Overview';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { Dialog } from '../../../screens/members/Dialog';
import { type PagedList, usePagedList } from '../../../screens/members/usePagedList';
import { useAppEnv } from '../../../shell/context';
import { useReleasable, WorkgroupLabel } from '../../ReleaseChoice';
import { ConnectPanel } from './ConnectPanel';
import { identityKey, useDate, useIdentityText } from './identities';
import { useReason } from './reason';

export const BUTTON =
  'min-h-11 rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 hover:bg-gray-50';

type Open =
  | { readonly kind: 'add' }
  | { readonly kind: 'reconnect'; readonly identity: OwnIdentity }
  | { readonly kind: 'remove'; readonly identity: GithubIdentity }
  | null;

/** An identity of a user: verified or not verifiable, never a company account (those are the organization's). */
type OwnIdentity = Exclude<GithubIdentity, CompanyIdentity>;

const NONE: readonly ListedIdentity[] = [];

/** One account with what its row shows and does. */
export interface OwnItem {
  readonly identity: OwnIdentity;
  readonly label: string;
  readonly busy: boolean;
  /** Its sign-in at GitHub is open in the row. */
  readonly connecting: boolean;
  readonly setOpen: (open: Open) => void;
  readonly promote: () => void;
  readonly refresh: () => void;
}

export interface OwnAccounts {
  /** Whether the accounts were read; they stay when a later read fails (`error`). */
  readonly known: boolean;
  readonly error: string | null;
  /** The hub's list of them: its total, its further pages, its reading again. */
  readonly list: Pick<PagedList<ListedIdentity>, 'total' | 'more' | 'paging' | 'reload'>;
  readonly refresh: () => void;
  readonly items: readonly OwnItem[];
  readonly open: Open;
  readonly setOpen: (open: Open) => void;
  readonly busy: boolean;
  readonly failed: string | null;
  readonly notMoved: GithubNotMoved | null;
  readonly remove: (identity: GithubIdentity) => void;
}

/** The accounts of the user, `limit` a page; read again after a change of its own and when `version` changes. */
export function useOwnAccounts(limit: number, version: unknown = null): OwnAccounts {
  const { app } = useAppEnv();
  const userId = useStore((current) => current.me.userId, app.store);
  const read = useCallback(
    (before: string | null) => readIdentityPage(app.tasks, userId!, before, limit),
    [app, userId, limit],
  );
  const list = usePagedList(read, identityKey, version, userId !== null);
  const text = useIdentityText(null);
  const [open, setOpen] = useState<Open>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  // "make primary" took the release off but could not write it again (`ReleaseNotMoved`): the workgroups to release it
  // to again, whether the mark moved or not; the store keeps them for their list page and the way back from it
  const notMoved = useStore((state) => state.githubIdentities.notMoved, app.store);
  const setNotMoved = (value: GithubNotMoved | null) => setGithubNotMoved(app.store, value);
  // a page of the user holds no company account (only those are owned by an organization)
  const listed = (list.rows ?? NONE)
    .map(({ identity }) => identity)
    .filter((identity) => identity.status !== 'company');
  // the account being connected again stays, as it was read, when a later read no longer names it on the pages read:
  // its row holds the open sign-in
  const connecting = open?.kind === 'reconnect' ? open.identity : null;
  const gone = connecting !== null && !listed.some((identity) => identity.id === connecting.id);
  const own = gone ? [...listed, connecting] : listed;
  // a change ends the flow it came from (`flow`, null: none), never one that was opened while it ran
  const changed = (flow: Open) => {
    setOpen((now) => (now === flow ? null : now));
    list.reload();
    // the choices and the names of the tasks need every account: their own views load them
    forgetIdentities(app.tasks);
    loadGithub(app.tasks).catch(() => undefined);
  };
  const refresh = () => changed(open);
  const act = async (flow: Open, action: () => Promise<void>) => {
    const { generation } = app.store;
    // an answer after a sign-out writes nothing into the next person's store and reads nothing for them
    const left = () => app.store.generation !== generation;
    setBusy(true);
    setFailed(null);
    setNotMoved(null);
    try {
      await action();
      if (!left()) changed(flow);
    } catch (caught) {
      if (left()) return;
      if (caught instanceof ReleaseNotMoved) {
        setNotMoved({ wgs: caught.wgs, promoted: caught.promoted });
        changed(flow);
      } else setFailed(requestErrorCode(caught));
    } finally {
      setBusy(false);
    }
  };
  return {
    known: list.rows !== null,
    error: list.code,
    list,
    refresh,
    items: own.map((identity) => ({
      identity,
      label: text(identity),
      busy,
      connecting: identity.id === connecting?.id,
      setOpen,
      promote: () => void act(null, () => makePrimary(app.tasks, identity.id)),
      refresh,
    })),
    open,
    setOpen,
    busy,
    failed,
    notMoved,
    remove: (identity) => void act(open, () => removeIdentity(app.tasks, identity.id)),
  };
}

/** The first ten of `items` for the section: the account being connected again has one of the ten places until its
 *  sign-in ends, and the last one before it makes way. */
export function firstOwn(items: readonly OwnItem[]): readonly OwnItem[] {
  const at = items.findIndex((item) => item.connecting);
  return at < PREVIEW ? items.slice(0, PREVIEW) : [...items.slice(0, PREVIEW - 1), items[at]!];
}

export const ownKey = ({ identity }: OwnItem): string => identity.id;
export const ownAttributes = ({ identity }: OwnItem) => ({
  'data-testid': 'github.accounts.item',
  'data-identity': identity.id,
  'data-status': identity.status,
});

function Details({ identity }: { readonly identity: OwnIdentity }) {
  const { t, error } = useI18n();
  const date = useDate();
  if (identity.status === 'unverifiable') {
    // never used by a session (ADR-082 section 9.14): why, from the error catalog's text of its code
    const reason = error(identity.code);
    return (
      <p className="text-sm text-gray-700" data-testid="github.accounts.unverifiable" data-code={identity.code}>
        {reason.body} {reason.action}
      </p>
    );
  }
  const { account } = identity;
  return (
    <ul className="flex flex-col text-sm text-gray-700">
      <li data-testid="github.accounts.source" data-source={account.source}>
        {t('github.source', { source: t(`github.source.${account.source}`) })}
      </li>
      <li data-testid="github.accounts.scopes">
        {account.scopes.length > 0
          ? t('github.scopes', { scopes: account.scopes.join(', ') })
          : t(`github.scopes.none.${account.source}`)}
      </li>
      <li data-testid="github.accounts.signing" data-signing={account.signingKey}>
        {t(account.signingKey ? 'identities.signing.yes' : 'identities.signing.no')}
      </li>
      <li>{t('identities.connected-at', { date: date(account.connectedAt) })}</li>
    </ul>
  );
}

/** One own account: its name, its facts, its actions and, while it is connected again, the sign-in at GitHub. */
export function OwnAccountRow({ item }: RowProps<OwnItem>) {
  const { t } = useI18n();
  const { identity, label, busy, connecting, setOpen, promote, refresh } = item;
  return (
    <div className="flex min-w-0 flex-col gap-2 py-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="break-all font-medium" data-testid="github.accounts.login">
          {label}
        </span>
        {identity.primary && (
          <span className="rounded bg-blue-100 px-2 text-xs text-blue-900" data-testid="github.accounts.primary">
            {t('identities.primary')}
          </span>
        )}
      </div>
      <Details identity={identity} />
      <div className="flex flex-wrap gap-2">
        {!identity.primary && identity.status === 'verified' && (
          <button
            type="button"
            className={BUTTON}
            disabled={busy}
            onClick={promote}
            data-testid="github.accounts.make-primary"
          >
            {t('identities.make-primary')}
          </button>
        )}
        <button
          type="button"
          className={BUTTON}
          onClick={() => setOpen({ kind: 'reconnect', identity })}
          data-testid="github.accounts.reconnect"
        >
          {t('identities.reconnect')}
        </button>
        {!identity.primary && (
          <button
            type="button"
            className={BUTTON}
            onClick={() => setOpen({ kind: 'remove', identity })}
            data-testid="github.accounts.remove"
          >
            {t('github.disconnect')}
          </button>
        )}
      </div>
      {connecting && (
        <ConnectPanel
          title={t('identities.reconnect.title', { label })}
          options={{ identityId: identity.id }}
          onConnected={refresh}
          onClose={() => setOpen(null)}
          testId="github.accounts.reconnect-panel"
        />
      )}
    </div>
  );
}

/** The failed read of the accounts, which can be repeated. */
export function OwnLoadFailed({ code, onRetry }: { readonly code: string; readonly onRetry: () => void }) {
  const { t } = useI18n();
  const reason = useReason();
  return (
    <div className="flex flex-col gap-2">
      <p role="alert" data-testid="github.accounts.load-failed">
        {t('identities.load-failed', { reason: reason(code) })}
      </p>
      <button type="button" className={`${BUTTON} self-start`} onClick={onRetry} data-testid="github.accounts.reload">
        {t('github.retry')}
      </button>
    </div>
  );
}

/** The list page of the workgroups to release the connection to again (`AccountsScreen.tsx`). */
export const NOT_MOVED_LIST = 'release-again';

const wgKey = (wg: string): string => wg;
const wgAttributes = (wg: string) => ({ 'data-testid': `github.accounts.release-not-moved.${wg}` });

function NotMovedRow({ item: wg }: RowProps<string>) {
  const { t } = useI18n();
  const releasable = useReleasable();
  return (
    <WorkgroupLabel
      org={releasable.get(wg)}
      wg={wg}
      format={(workgroup, org) => t('github.release.workgroup', { workgroup, org })}
    />
  );
}

/** The first workgroups to release the connection to again (at most 50, `MAX_GITHUB_WGS`), the way to all. */
function NotMoved({ notMoved }: { readonly notMoved: GithubNotMoved }) {
  const { t } = useI18n();
  return (
    <div role="alert" data-testid="github.accounts.release-not-moved" data-promoted={notMoved.promoted}>
      <p>{t(notMoved.promoted ? 'identities.release-not-moved' : 'identities.release-not-given-back')}</p>
      <Overview
        total={notMoved.wgs.length}
        allTo="/settings/connections/github"
        filters={{ list: NOT_MOVED_LIST }}
        testId="github.accounts.release-not-moved.overview"
      >
        <OverviewList<string>
          items={notMoved.wgs}
          getKey={wgKey}
          Row={NotMovedRow}
          rowAttributes={wgAttributes}
          label={t('identities.release-again.title')}
          framed={false}
          testId="github.accounts.release-not-moved.list"
        />
      </Overview>
    </div>
  );
}

/** What the last change left to say: a release that did not follow, or why it failed. */
export function OwnNotices({ accounts }: { readonly accounts: OwnAccounts }) {
  const { t } = useI18n();
  const reason = useReason();
  const { notMoved, failed, open } = accounts;
  return (
    <>
      {notMoved !== null && <NotMoved notMoved={notMoved} />}
      {failed !== null && open?.kind !== 'remove' && (
        <p role="alert" data-testid="github.accounts.failed">
          {t('identities.failed', { reason: reason(failed) })}
        </p>
      )}
    </>
  );
}

/** The confirmation before an account is disconnected. */
export function OwnDialog({ accounts }: { readonly accounts: OwnAccounts }) {
  const { t } = useI18n();
  const reason = useReason();
  const text = useIdentityText(null);
  const { open, setOpen, busy, failed, remove } = accounts;
  if (open?.kind !== 'remove') return null;
  const { identity } = open;
  return (
    <Dialog
      title={t('identities.remove.title', { label: text(identity) })}
      testId="github.accounts.remove.dialog"
      busy={busy}
      onClose={() => setOpen(null)}
    >
      <p>
        {t(
          identity.status === 'verified' && identity.account.revocable
            ? 'github.disconnect.body.revoked'
            : 'github.disconnect.body.kept',
        )}
      </p>
      {failed !== null && (
        <p role="alert" data-testid="github.accounts.remove.failed">
          {t('github.disconnect.failed', { reason: reason(failed) })}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className={BUTTON}
          disabled={busy}
          onClick={() => setOpen(null)}
          data-testid="github.accounts.remove.cancel"
        >
          {t('github.cancel')}
        </button>
        <button
          type="button"
          className="min-h-11 rounded bg-red-700 px-4 font-semibold text-white"
          disabled={busy}
          onClick={() => remove(identity)}
          data-testid="github.accounts.remove.confirm"
        >
          {t('github.disconnect')}
        </button>
      </div>
    </Dialog>
  );
}
