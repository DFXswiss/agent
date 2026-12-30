// Platform invitations (06-web.md section 7.4, route `/platform/invites`, right platform:inviter; ADR-026). The right
// comes from the verified platform log; anyone else gets a neutral "not available" page (06-web.md section 12.6,
// without revealing more). An inviter creates an invitation – the code is drawn in the browser and only its ID and the
// validity in hours are sent; the hub sets the expiry – and sees the link `<origin>/invite#<code>` and the code once (copy buttons, confidentiality
// warning); the list shows open, used, revoked and expired invitations, open ones can be revoked. In the DFX Work design
// (the prototype's `invitesPage`): the card of the new invitation, the form card and the card table of the ten newest
// invitations (`invite-list.tsx`) with the hub's total and the link to all of them (`PlatformInvitesAllScreen.tsx`); a
// capped answer of an old hub says so.
import '../../../core/i18n/lazy/platform-invites';
import { useRef, useState } from 'react';
import { actionErrorCode } from '../../../core/org/batch';
import { PREVIEW } from '../../../core/org/pages';
import {
  createPlatformInvite,
  preparePlatformInvite,
  type PreparedPlatformInvite,
  USER_EXPIRY_HOURS,
} from '../../../core/platform/invites';
import { Card, CARD_FORM } from '../../calm/Card';
import { CopyButton } from '../../calm/CopyButton';
import { Overview } from '../../calm/Overview';
import { Page, PageHead } from '../../calm/Page';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { NotAvailable } from '../errors/pages';
import { PRIMARY } from '../members/ActionDialog';
import { ExpirySelect } from '../devices/parts';
import { inviteAttributes, inviteKey, PlatformInviteNotes, usePlatformInvites } from './invite-list';
import { PLATFORM_INVITES_ALL_PATH } from './paths';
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

/** The ten newest invitations in the design's card table, with the hub's total and the link to all of them. */
function InviteList({ version }: { readonly version: number }) {
  const { t } = useI18n();
  const { list, rows, failed, columns } = usePlatformInvites(version, PREVIEW);
  return (
    <Overview total={list.total} more={list.more} allTo={PLATFORM_INVITES_ALL_PATH} testId="platform-invites.newest">
      {/* no number beside the card's title: the link below the card names the hub's total (rule E-58) */}
      <Card title={t('platform-invites.list.title')} testId="platform-invites.list">
        <PlatformInviteNotes failed={failed} list={list} />
        {list.rows !== null && rows.length === 0 && (
          <p className="px-4 pb-4 text-sm text-gray-600" data-testid="platform-invites.list.empty">
            {t('platform-invites.list.empty')}
          </p>
        )}
        {rows.length > 0 && (
          <ResponsiveTable
            label={t('platform-invites.list.title')}
            columns={columns}
            rows={rows}
            getKey={inviteKey}
            rowAttributes={inviteAttributes}
            testId="platform-invites.table"
          />
        )}
      </Card>
    </Overview>
  );
}

export function PlatformInvitesScreen() {
  const { t } = useI18n();
  const inviter = useInviter();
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
