// The passkeys of `GET /v1/me` (06-web.md section 3.6) as the card table of the DFX Work design: created, last used,
// whether the passkey unlocks the keys (PRF seen, left out on a phone), the one that signed in this session; "Remove"
// in the row's menu (`DELETE /v1/passkeys/{id}`) behind a confirmation, not offered
// for the last passkey (the hub refuses it with `last_passkey`, e.g. when another device removed one meanwhile).
// Removing the passkey of this session ends the session (the hub ends it with the passkey): the browser signs out.
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { type PasskeyRow, passkeysOf, removePasskey } from '../../../../core/account/passkeys';
import { exactTime, relativeTime } from '../../../../core/calm/time';
import { useStore } from '../../../hooks/useStore';
import { useNow } from '../../../countdown/useNow';
import { useI18n } from '../../../i18n';
import { pushSignOut } from '../../../push/start';
import { Dialog } from '../../../screens/members/Dialog';
import { DIALOG_BUTTON, DialogActions } from '../../../responsive/Sheet';
import { type Column, ResponsiveTable } from '../../../calm/ResponsiveTable';
import { RowMenu } from '../../../calm/RowMenu';
import { useAppEnv } from '../../../shell/context';
import { errorCode } from '../../../shell/errors';

export function PasskeyList() {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const navigate = useNavigate();
  const profile = useStore((state) => state.me.profile, app.store);
  const passkeys = passkeysOf(profile);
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
  };

  const name = (row: PasskeyRow) => t('passkeys.item.name', { n: passkeys.length - passkeys.indexOf(row) });
  const columns: readonly Column<PasskeyRow>[] = [
    {
      id: 'name',
      header: t('passkeys.col.name'),
      kind: 'title',
      cell: (row) => (
        <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
          <span>{name(row)}</span>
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
      cell: (row) =>
        row.lastUsedAt === null ? (
          <span title={t('passkeys.item.never-used')}>–</span>
        ) : (
          <span title={t('passkeys.item.last-used', { time: exact(row.lastUsedAt) })}>{when(row.lastUsedAt)}</span>
        ),
    },
    {
      id: 'created',
      header: t('passkeys.col.created'),
      kind: 'time',
      cell: (row) => (
        <span title={t('passkeys.item.created', { time: exact(row.createdAt) })}>{when(row.createdAt)}</span>
      ),
    },
    {
      id: 'menu',
      header: t('passkeys.col.actions'),
      kind: 'menu',
      cell: (row) =>
        passkeys.length > 1 ? (
          <RowMenu
            name={name(row)}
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

  return (
    <div className="flex min-w-0 flex-col gap-4">
      {/* the card table spans the card's width as the design's tables in a card do */}
      <div className="-mx-4 min-w-0" data-testid="passkeys.list">
        <ResponsiveTable
          label={t('passkeys.title')}
          columns={columns}
          rows={passkeys}
          limit={passkeys.length}
          getKey={(row) => row.credentialId}
          rowAttributes={(row) => ({
            'data-testid': 'passkeys.item',
            'data-credential': row.credentialId,
            'data-prf': row.prfSeen,
          })}
          testId="passkeys.table"
        />
      </div>
      {passkeys.length === 1 && (
        <p className="text-sm text-gray-700" data-testid="passkeys.last">
          {t('passkeys.last')}
        </p>
      )}
      {notice !== null && (
        <p role="status" className="text-sm text-gray-700" data-testid="passkeys.notice">
          {notice}
        </p>
      )}
      {removing !== null && (
        <Dialog
          title={t('passkeys.remove.title')}
          testId="passkeys.remove-dialog"
          busy={busy}
          onClose={() => setRemoving(null)}
        >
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
      )}
    </div>
  );
}
