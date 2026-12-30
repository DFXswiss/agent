// The passkeys of the account (06-web.md section 3.6) as the section "Passkeys" and its list page
// (`PasskeysScreen.tsx`) both show them: read page by page from `GET /v1/me/passkeys`, newest first, with the hub's total;
// created, last used, whether the passkey unlocks the keys (PRF seen, left out on a phone), the one that signed in this
// session; "Remove" in the row's menu (`DELETE /v1/passkeys/{id}`) behind a confirmation, not offered for the last
// passkey (the hub refuses it with `last_passkey`, e.g. when another device removed one meanwhile). Removing the passkey
// of this session ends the session (the hub ends it with the passkey): the browser signs out. The list is read again
// when the profile is (a passkey was added) and after a removal.
import '../../../../core/i18n/lazy/names';
import { type ReactNode, useCallback, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { loadPasskeys, type PasskeyRow, removePasskey } from '../../../../core/account/passkeys';
import { exactTime, relativeTime, zonedLogTime } from '../../../../core/calm/time';
import { useStore } from '../../../hooks/useStore';
import { useNow } from '../../../countdown/useNow';
import { useI18n } from '../../../i18n';
import { pushSignOut } from '../../../push/start';
import { Dialog } from '../../../screens/members/Dialog';
import { type PagedList, usePagedList } from '../../../screens/members/usePagedList';
import { DIALOG_BUTTON, DialogActions } from '../../../responsive/Sheet';
import { NameWithId } from '../../../calm/NameWithId';
import { ListFailed } from '../../../calm/ReadState';
import type { Column } from '../../../calm/ResponsiveTable';
import { RowMenu } from '../../../calm/RowMenu';
import { TimeCell } from '../../../calm/TimeCell';
import type { AskedView } from '../../../calm/useHubView';
import { useAppEnv } from '../../../shell/context';
import { errorCode } from '../../../shell/errors';

export const PASSKEYS_PATH = '/settings/passkeys';

const NONE: readonly PasskeyRow[] = [];
export const passkeyKey = (row: PasskeyRow): string => row.credentialId;
export const passkeyAttributes = (row: PasskeyRow) => ({
  'data-testid': 'passkeys.item',
  'data-credential': row.credentialId,
  'data-prf': row.prfSeen,
});

/** The passkeys of the account, `limit` a page, in the view `asked` of the list page; read again when the profile is and
 *  when `turn` changes. */
export function usePasskeyPages(limit: number, turn = 0, asked?: AskedView): PagedList<PasskeyRow> {
  const { app } = useAppEnv();
  const { view, took } = asked ?? {};
  const profile = useStore((state) => state.me.profile, app.store);
  const read = useCallback(
    async (before: string | null) => {
      const page = await loadPasskeys(app.client, before, limit, view);
      return took?.(page) ?? page;
    },
    [app, limit, view, took],
  );
  const version = useMemo(() => ({ profile, turn }), [profile, turn]);
  return usePagedList(read, passkeyKey, version);
}

export interface PasskeyRows {
  readonly list: PagedList<PasskeyRow>;
  readonly columns: readonly Column<PasskeyRow>[];
  /** What came of a removal, a failed read with "Try again", and the dialog of a removal. */
  readonly notice: ReactNode;
  readonly dialog: ReactNode;
}

export function usePasskeys(limit: number, asked?: AskedView): PasskeyRows {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const navigate = useNavigate();
  const [turn, setTurn] = useState(0);
  const reload = () => setTurn((value) => value + 1);
  const list = usePasskeyPages(limit, turn, asked);
  const passkeys = list.rows ?? NONE;
  const [removing, setRemoving] = useState<PasskeyRow | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const now = useNow(false);
  // the table's times relative to now (the design's lists), the exact time in their titles
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const when = (ms: number) => relativeTime(ms, { locale, timeZone, now });
  const exact = (ms: number) => exactTime(ms, { locale, timeZone });

  const remove = async (row: PasskeyRow) => {
    setBusy(true);
    // removing the passkey of this session ends the session at the hub: switch push off for this browser first, while
    // the session can still delete its row (if the removal then fails, push stays off here)
    if (row.credentialId === app.credentialId) await pushSignOut(app.client);
    try {
      await removePasskey((method, target) => app.client.request(method, target), row.credentialId);
    } catch (caught) {
      setNotice(error(errorCode(caught)).title);
      setBusy(false);
      setRemoving(null);
      await app.loadMe().catch(() => null);
      reload();
      return;
    }
    if (row.credentialId === app.credentialId) {
      await app.signOut();
      navigate('/login', { replace: true });
      return;
    }
    setBusy(false);
    setRemoving(null);
    setNotice(t('passkeys.removed'));
    await app.loadMe().catch(() => null);
    reload();
  };

  const total = list.total ?? passkeys.length;
  // a passkey is named by the stored time of its creation, to the second and with the UTC offset: the hub names no
  // number, and one counted from the rows held here would move with every row left out (KONZEPT E-101)
  const name = (row: PasskeyRow) =>
    t('passkeys.item.name', { time: zonedLogTime(row.createdAt, { locale, timeZone, now }) });
  // two of one second share that name: the controls name the credential ID as well, which is on the page only behind the
  // copy control (calm pages C9)
  const named = (row: PasskeyRow) => `${name(row)} · ${t('names.id.value', { id: row.credentialId })}`;
  const withId = (row: PasskeyRow, testId: string) => (
    <NameWithId name={named(row)} id={row.credentialId} testId={testId}>
      {name(row)}
    </NameWithId>
  );
  const columns: readonly Column<PasskeyRow>[] = [
    {
      id: 'name',
      header: t('passkeys.col.name'),
      kind: 'title',
      cell: (row) => (
        <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
          {withId(row, 'passkeys.item.name')}
          {row.credentialId === app.credentialId && (
            <span className="text-xs font-normal text-gray-500" data-testid="passkeys.item.current">
              {t('passkeys.item.current')}
            </span>
          )}
        </span>
      ),
    },
    {
      id: 'prf',
      header: t('passkeys.col.prf'),
      kind: 'extra',
      cell: (row) => (
        <span className="text-sm text-gray-700" data-testid="passkeys.item.prf">
          {row.prfSeen ? t('passkeys.item.prf') : t('passkeys.item.no-prf')}
        </span>
      ),
    },
    {
      id: 'used',
      header: t('passkeys.col.used'),
      kind: 'time',
      cell: (row) => (
        <TimeCell label={t('passkeys.col.used')}>
          {row.lastUsedAt === null ? (
            <span title={t('passkeys.item.never-used')}>–</span>
          ) : (
            <span title={t('passkeys.item.last-used', { time: exact(row.lastUsedAt) })}>{when(row.lastUsedAt)}</span>
          )}
        </TimeCell>
      ),
    },
    {
      id: 'created',
      header: t('passkeys.col.created'),
      kind: 'time',
      cell: (row) => (
        <TimeCell label={t('passkeys.col.created')}>
          <span title={t('passkeys.item.created', { time: exact(row.createdAt) })}>{when(row.createdAt)}</span>
        </TimeCell>
      ),
    },
    {
      id: 'menu',
      header: t('passkeys.col.actions'),
      kind: 'menu',
      cell: (row) =>
        total > 1 ? (
          <RowMenu
            name={named(row)}
            testId="passkeys.row"
            items={[
              {
                id: 'remove',
                label: t('passkeys.remove'),
                danger: true,
                testId: 'passkeys.remove',
                onSelect: () => {
                  setNotice(null);
                  setRemoving(row);
                },
              },
            ]}
          />
        ) : null,
    },
  ];

  return {
    list,
    columns,
    notice:
      notice === null && list.code === null ? null : (
        <>
          {notice !== null && (
            <p role="status" className="text-sm text-gray-700" data-testid="passkeys.notice">
              {notice}
            </p>
          )}
          <ListFailed code={list.code} reload={list.reload} testId="passkeys.failed" />
        </>
      ),
    dialog:
      removing === null ? null : (
        <Dialog
          title={t('passkeys.remove.title')}
          testId="passkeys.remove-dialog"
          busy={busy}
          onClose={() => setRemoving(null)}
        >
          <p className="font-semibold">{withId(removing, 'passkeys.remove.name')}</p>
          <p>
            {removing.credentialId === app.credentialId ? t('passkeys.remove.body-current') : t('passkeys.remove.body')}
          </p>
          <DialogActions>
            <button
              type="button"
              className={DIALOG_BUTTON}
              onClick={() => setRemoving(null)}
              disabled={busy}
              data-testid="passkeys.remove.cancel"
            >
              {t('passkeys.remove.cancel')}
            </button>
            <button
              type="button"
              className="min-h-11 rounded bg-red-800 px-4 font-semibold text-white disabled:opacity-60"
              onClick={() => void remove(removing)}
              disabled={busy}
              data-testid="passkeys.remove.confirm"
            >
              {t('passkeys.remove.confirm')}
            </button>
          </DialogActions>
        </Dialog>
      ),
  };
}
