// Platform invitations (06-web.md section 7.4, route `/platform/invites`, right platform:inviter; ADR-026). The right
// comes from the verified platform log; anyone else gets a neutral "not available" page (06-web.md section 12.6,
// without revealing more). An inviter creates an invitation – the code is drawn in the browser and only its ID and the
// validity in hours are sent; the hub sets the expiry – and sees the link `<origin>/invite#<code>` and the code once (copy buttons, confidentiality
// warning); the list shows open, used, revoked and expired invitations, open ones can be revoked. In the DFX Work design
// (the prototype's `invitesPage`): the card of the new invitation, the form card and the card table of the invitations,
// windowed (`useRowWindow`: at most `MAX_ROWS` rendered, ADR-086 section 1) over the hub's list read page by page
// ("Load more"); a capped answer of an old hub says so.
import '../../../core/i18n/lazy/platform-invites';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { exactTime } from '../../../core/calm/time';
import { localTimeZone } from '../../../core/i18n';
import type { ListPaging } from '../../../core/lists/window';
import { actionErrorCode } from '../../../core/org/batch';
import {
  createPlatformInvite,
  listPlatformInvites,
  type PlatformInviteRow,
  preparePlatformInvite,
  type PreparedPlatformInvite,
  revokePlatformInvite,
  USER_EXPIRY_HOURS,
} from '../../../core/platform/invites';
import { Card, CARD_FORM } from '../../calm/Card';
import { TimeLabel } from '../../calm/TimeLabel';
import { CopyButton } from '../../calm/CopyButton';
import { Page, PageHead } from '../../calm/Page';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { ShortId } from '../../calm/ShortId';
import { StateLabel } from '../../calm/StateLabel';
import type { Tone } from '../../calm/tone';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { NotAvailable } from '../errors/pages';
import { PRIMARY } from '../members/ActionDialog';
import { useRowWindow } from '../members/lists';
import { usePagedList } from '../members/usePagedList';
import { WindowMoves } from '../members/WindowMoves';
import { ExpirySelect } from '../devices/parts';
import { useInviter } from './useInviter';

/** The card "Create platform invitation" (the prototype's form card): the validity and "Create invitation". */
function CreateForm(props: { readonly onCreated: (created: PreparedPlatformInvite) => void }) {
  const { app, origin } = useAppEnv();
  const { t, error } = useI18n();
  const [hours, setHours] = useState<number>(USER_EXPIRY_HOURS);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  // drawn once: "Try again" after a lost answer sends the identical request, so the validity is fixed after the first
  // attempt (another one would conflict with the invitation the first attempt may already have created)
  const prepared = useRef<PreparedPlatformInvite | null>(null);
  const [attempted, setAttempted] = useState(false);
  const submit = async () => {
    setBusy(true);
    setCode(null);
    setAttempted(true);
    try {
      prepared.current ??= await preparePlatformInvite({ hours, origin });
      await createPlatformInvite(app.client, prepared.current);
      props.onCreated(prepared.current);
    } catch (failure) {
      setCode(actionErrorCode(failure));
      setBusy(false);
    }
  };
  return (
    <Card title={t('platform-invites.create.open')} testId="platform-invites.create">
      <form
        className={`${CARD_FORM} px-4 pb-4`}
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
        data-testid="platform-invites.form"
      >
        <ExpirySelect
          label={t('platform-invites.expiry')}
          disabled={attempted}
          value={hours}
          onChange={setHours}
          testId="platform-invites.expiry"
        />
        {/* the design's form: the button left below the fields, as wide as its word */}
        <button type="submit" className={`${PRIMARY} self-start`} disabled={busy} data-testid="platform-invites.submit">
          {t('platform-invites.create.submit')}
        </button>
        {code !== null && (
          <p
            role="alert"
            className="basis-full text-sm text-red-800"
            data-testid="platform-invites.error"
            data-code={code}
          >
            {error(code).title}
          </p>
        )}
      </form>
    </Card>
  );
}

/** The card "New platform invitation": the link and the code once, each with its copy button, and "Done". */
function Result(props: { readonly created: PreparedPlatformInvite; readonly onDone: () => void }) {
  const { created } = props;
  const { t } = useI18n();
  return (
    <Card title={t('platform-invites.result.title')} testId="platform-invites.result">
      <div className="flex min-w-0 flex-col gap-4 px-4 pb-4">
        <p role="note" className="text-sm" data-testid="platform-invites.warning">
          {t('platform-invites.result.warning')}
        </p>
        <p
          className="break-all rounded-[10px] border border-gray-200 bg-gray-50 px-3 py-2 font-mono text-sm"
          data-testid="platform-invites.link"
        >
          {created.link}
        </p>
        <p
          className="break-all rounded-[10px] border border-gray-200 bg-gray-50 px-3 py-2 font-mono text-sm font-bold"
          data-testid="platform-invites.code"
        >
          {created.code}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <CopyButton
            text={created.link}
            label={t('platform-invites.copy-link')}
            copiedLabel={t('platform-invites.copied')}
            testId="platform-invites.copy-link"
          />
          <CopyButton
            text={created.code}
            label={t('platform-invites.copy-code')}
            copiedLabel={t('platform-invites.copied')}
            testId="platform-invites.copy-code"
          />
          <button type="button" className={PRIMARY} onClick={props.onDone} data-testid="platform-invites.done">
            {t('platform-invites.done')}
          </button>
        </div>
      </div>
    </Card>
  );
}

/** The ring of an invitation's state (the prototype's `inviteRing`). */
const STATE_TONE: Readonly<Record<PlatformInviteRow['state'], Tone>> = {
  open: 'busy',
  used: 'good',
  revoked: 'neutral',
  expired: 'bad',
};

const inviteKey = (row: PlatformInviteRow) => row.invite_id;
const inviteAttributes = (row: PlatformInviteRow) => ({
  'data-testid': 'platform-invites.item',
  'data-invite': row.invite_id,
  'data-state': row.state,
});

/** The invitation rows in the hub's order (newest first) as the design's card table – the invitation, its state, when
 *  it was made, when it expires, what became of it and "Revoke" of an open one in the row's menu –, windowed
 *  (`useRowWindow`), with "Load more" of the hub's next page. */
export function PlatformInviteRows(props: {
  readonly rows: readonly PlatformInviteRow[];
  readonly busy: boolean;
  readonly onRevoke: (id: string) => void;
  readonly paging?: ListPaging;
}) {
  const { rows, busy, onRevoke, paging } = props;
  const { t, locale } = useI18n();
  const timeOptions = useMemo(() => ({ locale, timeZone: localTimeZone() }), [locale]);
  // the prototype's columns: the invitation (its short ID in bold, the code is never stored), its state as the ring
  // (with "Passkey registered" of an open one beside it), and when that state began, relative; Revoke in the menu
  const columns = useMemo((): readonly Column<PlatformInviteRow>[] => {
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
  const window = useRowWindow(rows);
  return (
    <>
      {rows.length > 0 && (
        <ResponsiveTable
          label={t('platform-invites.list.title')}
          columns={columns}
          rows={window.rows}
          limit={window.rows.length}
          getKey={inviteKey}
          rowAttributes={inviteAttributes}
          listId="platform-invites"
          testId="platform-invites.table"
        />
      )}
      <div className="px-4 empty:hidden [&:not(:empty)]:py-4">
        <WindowMoves
          window={window}
          above="platform-invites.list.above"
          below="platform-invites.list.more"
          {...(paging !== undefined && { paging })}
          testId="platform-invites.rows"
        />
      </div>
    </>
  );
}

const platformKey = (row: PlatformInviteRow) => row.invite_id;
const NO_ROWS: readonly PlatformInviteRow[] = [];

/** The hub's list page by page (`usePagedList`); the loaded range is read again after a creation or a revocation. */
function InviteList({ version }: { readonly version: number }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const read = useCallback((before: string | null) => listPlatformInvites(app.client, before), [app]);
  const list = usePagedList(read, platformKey, `${version}/${reload}`);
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
  const code = failed ?? list.code;
  const rows = list.rows ?? NO_ROWS;
  return (
    // no number beside the card's title: the invitations are read in pages (rule E-58)
    <Card title={t('platform-invites.list.title')} testId="platform-invites.list">
      {code !== null && (
        <p
          role="alert"
          className="px-4 pb-2 text-sm text-red-800"
          data-testid="platform-invites.list.error"
          data-code={code}
        >
          {error(code).title}
        </p>
      )}
      {list.rows !== null && rows.length === 0 && (
        <p className="px-4 pb-4 text-sm text-gray-600" data-testid="platform-invites.list.empty">
          {t('platform-invites.list.empty')}
        </p>
      )}
      {list.truncated && (
        <p className="px-4 pb-2 text-sm text-gray-700" role="note" data-testid="platform-invites.list.truncated">
          {t('platform-invites.list.truncated')}
        </p>
      )}
      <PlatformInviteRows rows={rows} busy={busy} onRevoke={revoke} paging={list.paging} />
    </Card>
  );
}

export function PlatformInvitesScreen() {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const inviter = useInviter();
  // the platform log is verified by the log job of an org; a fresh session may not have run it yet
  const activeOrg = useStore((state) => state.session.activeOrg, app.store);
  useEffect(() => {
    if (inviter === null && activeOrg !== null) app.tasks.refreshLog(activeOrg).catch(() => false);
  }, [app, inviter, activeOrg]);
  const [created, setCreated] = useState<PreparedPlatformInvite | null>(null);
  const [version, setVersion] = useState(0);
  if (inviter === null)
    return (
      <p className="p-4" data-testid="platform-invites.loading">
        {t('platform-invites.loading')}
      </p>
    );
  // anyone without the right sees the neutral "not available" page (06-web.md section 12.6)
  if (!inviter) return <NotAvailable testId="platform-invites.forbidden" />;
  // the prototype's page: the new invitation once, the form card, the card table of the invitations
  return (
    <Page
      head={<PageHead title={t('platform-invites.title')} testId="platform-invites" />}
      testId="platform-invites.screen"
    >
      {created !== null && <Result created={created} onDone={() => setCreated(null)} />}
      {/* a new form per invitation: the next one draws its own code */}
      <CreateForm
        key={version}
        onCreated={(invite) => {
          setCreated(invite);
          setVersion((n) => n + 1);
        }}
      />
      <InviteList version={version} />
    </Page>
  );
}
