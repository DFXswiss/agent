// The platform invitations (06-web.md section 7.4) as their page (the ten newest) and their list page
// (`PlatformInvitesAllScreen.tsx`) show them: the hub's list newest first with its total, the columns of the design's
// card table - the invitation, its state, when that state began, and "Revoke" of an open one in the row's menu -, and
// the revocation, after which what was read is read again.
import '../../../core/i18n/lazy/platform-invites';
import { useCallback, useMemo, useState } from 'react';
import { exactTime } from '../../../core/calm/time';
import { localTimeZone } from '../../../core/i18n';
import { actionErrorCode } from '../../../core/org/batch';
import { listPlatformInvites, type PlatformInviteRow, revokePlatformInvite } from '../../../core/platform/invites';
import type { Column } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { ShortId } from '../../calm/ShortId';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import type { AskedView } from '../../calm/useHubView';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { InviteErrors } from '../members/InviteErrors';
import { type PagedList, usePagedList } from '../members/usePagedList';

/** The ring of an invitation's state (the prototype's `inviteRing`). */
const STATE_TONE: Readonly<Record<PlatformInviteRow['state'], Tone>> = {
  open: 'busy',
  used: 'good',
  revoked: 'neutral',
  expired: 'bad',
};

export const inviteKey = (row: PlatformInviteRow) => row.invite_id;
export const inviteAttributes = (row: PlatformInviteRow) => ({
  'data-testid': 'platform-invites.item',
  'data-invite': row.invite_id,
  'data-state': row.state,
});

/** The columns of an invitation; `busy` while one is being revoked. */
function useInviteColumns(busy: boolean, onRevoke: (id: string) => void): readonly Column<PlatformInviteRow>[] {
  const { t, locale } = useI18n();
  const timeOptions = useMemo(() => ({ locale, timeZone: localTimeZone() }), [locale]);
  // the prototype's columns: the invitation (its short ID in bold, the code is never stored), its state as the ring
  // (with "Passkey registered" of an open one beside it), and when that state began, relative; Revoke in the menu
  return useMemo((): readonly Column<PlatformInviteRow>[] => {
    const when = (row: PlatformInviteRow): string =>
      row.used_at ?? row.revoked_at ?? (row.state === 'expired' ? row.expires_at : row.created_at);
    return [
      {
        id: 'invite',
        header: t('platform-invites.column.invite'),
        kind: 'title',
        cell: (row) => (
          <span className="font-bold">
            <ShortId id={row.invite_id} testId="platform-invites.item.id" />
          </span>
        ),
      },
      {
        id: 'state',
        header: t('platform-invites.column.state'),
        kind: 'status',
        cell: (row) => (
          <span className="inline-flex flex-wrap items-center gap-x-2">
            <StateLabel
              label={t(`platform-invites.state.${row.state}`)}
              tone={STATE_TONE[row.state]}
              code={row.state}
              testId="platform-invites.item.state"
            />
            {row.registered && row.used_at === null && (
              <span className="text-xs text-gray-600">{t('platform-invites.list.registered')}</span>
            )}
          </span>
        ),
      },
      {
        id: 'when',
        header: t('platform-invites.column.when'),
        kind: 'time',
        cell: (row) => <TimeLabel at={Date.parse(when(row))} testId="platform-invites.item.when" />,
      },
      {
        id: 'menu',
        header: t('platform-invites.column.actions'),
        kind: 'menu',
        cell: (row) =>
          row.state === 'open' ? (
            <RowMenu
              // the invitation has no name: the menu is named by when it was made (its ID stands in the title cell
              // as the short ID with its copy control)
              name={t('platform-invites.menu.name', { time: exactTime(Date.parse(row.created_at), timeOptions) })}
              items={[
                {
                  id: 'revoke',
                  label: t('platform-invites.revoke'),
                  onSelect: () => onRevoke(row.invite_id),
                  disabled: busy,
                  danger: true,
                  testId: 'platform-invites.item.revoke',
                },
              ]}
              testId="platform-invites.item.menu"
            />
          ) : null,
      },
    ];
  }, [t, busy, onRevoke, timeOptions]);
}

const NO_ROWS: readonly PlatformInviteRow[] = [];

export interface PlatformInviteList {
  readonly list: PagedList<PlatformInviteRow>;
  readonly rows: readonly PlatformInviteRow[];
  /** The code of the last failed revocation; the one of a failed read is the list's (`InviteErrors`). */
  readonly failed: string | null;
  readonly columns: readonly Column<PlatformInviteRow>[];
}

/** The hub's list, at most `limit` a page; the loaded range is read again after a creation (`version`) or a revocation
 *  and nothing is read while `active` is false; `asked`: the view of the list page. */
export function usePlatformInvites(
  version: number,
  limit?: number,
  active = true,
  asked?: AskedView,
): PlatformInviteList {
  const { view, took } = asked ?? {};
  const { app } = useAppEnv();
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const read = useCallback(
    async (before: string | null) => {
      const page = await listPlatformInvites(app.client, before, limit, view);
      return took?.(page) ?? page;
    },
    [app, limit, view, took],
  );
  const list = usePagedList(read, inviteKey, `${version}/${reload}`, active);
  const revoke = useCallback(
    (id: string) => {
      setBusy(true);
      setFailed(null);
      void revokePlatformInvite(app.client, id)
        .then(
          () => setReload((n) => n + 1),
          (failure: unknown) => setFailed(actionErrorCode(failure)),
        )
        .finally(() => setBusy(false));
    },
    [app],
  );
  const columns = useInviteColumns(busy, revoke);
  return { list, rows: list.rows ?? NO_ROWS, failed, columns };
}

/** Why the invitations could not be read, with "Try again", or revoked, and that an old hub cut its list. */
export function PlatformInviteNotes({ failed, list }: Pick<PlatformInviteList, 'failed' | 'list'>) {
  const { t } = useI18n();
  return (
    <>
      <InviteErrors failed={failed} list={list} testId="platform-invites.list" />
      {list.truncated && (
        <p className="px-4 pb-2 text-sm text-gray-700" role="note" data-testid="platform-invites.list.truncated">
          {t('platform-invites.list.truncated')}
        </p>
      )}
    </>
  );
}
