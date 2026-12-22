// The subscriptions of the user's organizations that wait for an admin's login or check, on "My subscriptions"
// (ADR-1892, behind the hub's switch `org_subscriptions`): for every organization the user is an active admin of
// (`adminOrgIds`), the rows the hub names in `owner_requests` of `GET /v1/orgs/{org}/subscriptions` - exactly the
// cases the tile "Needs a decision" counts -, each with its name, address, what it needs and since when, and its
// actions: "Log in now" (the login of KOR-69 on a device of the organization's key, automatic with its own mailbox, so
// the provider's check for humans is shown here and the admin's click goes to the device, `SubscriptionLogin` with
// `org`) and "Own mailbox" (set, replace, remove and check it, `SubscriptionMailbox` with `org`). A key that waits for
// its rotation says so with the command that rotates it; the logins go on meanwhile. Nobody but an active admin sees
// anything of it. On the landing page at most `limit` rows, then "Show all" to the full list of the waiting ones.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import { requestErrorCode } from '../../core/requests/client';
import {
  adminOrgIds,
  loadOrgSubscriptions,
  type OrgSubscriptionRow,
  type OrgSubscriptions as Loaded,
  orgWaiting,
} from '../../core/subscriptions/orgs';
import { CopyButton } from '../calm/CopyButton';
import { COPIED_MS } from '../calm/NameWithId';
import { TimeLabel } from '../calm/TimeLabel';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { BUTTON } from '../settings/sections/credentials/DevicePicker';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { SubscriptionLogin } from './SubscriptionLogin';
import { SubscriptionMailbox } from './SubscriptionMailbox';
import { OrgName } from './UseEditor';
import '../../core/i18n/lazy/subscription-login';
import '../../core/i18n/lazy/subscriptions';

type OrgState =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly found: Loaded }
  | { readonly kind: 'error'; readonly code: string };

/** What runs on one row now: its login (a new one on every click) or its mailbox form. */
type Open = { readonly key: string; readonly what: 'login' | 'mailbox'; readonly round: number } | null;

const LINK = 'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline';

/** The organizations' subscriptions, read when shown and again on `reload` (one read per organization). */
function useOrgSubscriptions(orgs: readonly string[]): {
  readonly states: ReadonlyMap<string, OrgState>;
  readonly reload: () => void;
} {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  const [states, setStates] = useState<ReadonlyMap<string, OrgState>>(new Map());
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useEffect(() => {
    let current = true;
    for (const org of orgs) {
      loadOrgSubscriptions(app.tasks, org).then(
        (found) => current && setStates((before) => new Map(before).set(org, { kind: 'ready', found })),
        (error: unknown) =>
          current && setStates((before) => new Map(before).set(org, { kind: 'error', code: requestErrorCode(error) })),
      );
    }
    return () => {
      current = false;
    };
  }, [app, orgs, round]);
  return { states, reload };
}

function Row({
  row,
  now,
  open,
  onOpen,
  onChanged,
}: {
  readonly row: OrgSubscriptionRow;
  readonly now: number;
  readonly open: Open;
  readonly onOpen: (what: 'login' | 'mailbox') => void;
  readonly onChanged: () => void;
}) {
  const { t } = useI18n();
  const reason = useReason();
  const running = open !== null && open.key === row.key ? open : null;
  // a second click on the open action closes it (`onOpen` toggles), as "Close" of its dialog does
  const closeLogin = () => onOpen('login');
  const closeMailbox = () => onOpen('mailbox');
  return (
    <li className="flex flex-col gap-2 px-4 py-2 text-sm" data-testid="orgsubs.row" data-key={row.key}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-medium" data-testid="orgsubs.row.name">
          {row.name ?? t('subscriptions.unnamed')}
        </span>
        {row.email !== null && (
          <span className="text-gray-600" data-testid="orgsubs.row.email">
            {row.email}
          </span>
        )}
        {row.need !== null && row.need.blocker !== null && (
          <span className="text-red-800" data-testid="orgsubs.row.need" data-blocker={row.need.blocker}>
            {t(`subscriptions.blocker.${row.need.blocker}`)}
          </span>
        )}
        {row.need !== null && <TimeLabel at={row.need.since} now={now} testId="orgsubs.row.since" />}
      </div>
      {row.code !== null ? (
        <p className="text-gray-700" data-testid="orgsubs.row.unopened" data-code={row.code}>
          {t('subscription-login.org.unopened', { reason: reason(row.code) })}
        </p>
      ) : (
        <div className="flex flex-wrap gap-2">
          <button type="button" className={BUTTON} onClick={() => onOpen('login')} data-testid="orgsubs.row.login">
            {t('subscription-login.login-now')}
          </button>
          <button type="button" className={BUTTON} onClick={() => onOpen('mailbox')} data-testid="orgsubs.row.mailbox">
            {t('subscription-login.org.mailbox')}
          </button>
        </div>
      )}
      {running?.what === 'login' && (
        <SubscriptionLogin
          key={`${row.key}:${running.round}`}
          org={row.org}
          // with its own mailbox the login is automatic: the provider's check for humans is shown here at once
          input={{
            subscriptionId: row.key,
            mode: row.mailbox !== null ? 'automatic' : 'manual',
            ...(row.mailbox !== null && { ownMailbox: true }),
          }}
          onDone={() => {
            closeLogin();
            onChanged();
          }}
          onClose={closeLogin}
        />
      )}
      {running?.what === 'mailbox' && (
        <SubscriptionMailbox
          id={row.key}
          email={row.mailbox}
          org={row.org}
          onChanged={onChanged}
          onClose={closeMailbox}
        />
      )}
    </li>
  );
}

function OrgSection({
  state,
  org,
  now,
  limit,
  open,
  onOpen,
  onChanged,
}: {
  readonly state: OrgState | undefined;
  readonly org: string;
  readonly now: number;
  readonly limit: number | null;
  readonly open: Open;
  readonly onOpen: (key: string, what: 'login' | 'mailbox') => void;
  readonly onChanged: () => void;
}) {
  const { t, locale } = useI18n();
  const reason = useReason();
  if (state === undefined || state.kind === 'loading') return null;
  if (state.kind === 'error')
    return (
      <p className="text-sm text-red-800" data-testid="orgsubs.failed" data-org={org} data-code={state.code}>
        {t('subscription-login.org.load-failed', { reason: reason(state.code) })}
      </p>
    );
  const waiting = orgWaiting(state.found);
  if (waiting.length === 0 && !state.found.rotationDue) return null;
  const shown = limit === null ? waiting : waiting.slice(0, limit);
  return (
    <section
      className="flex flex-col gap-2 rounded-lg border border-red-200 bg-white"
      data-testid="orgsubs.org"
      data-org={org}
      data-total={waiting.length}
    >
      <h2 className="px-4 pt-3 font-semibold">
        {t('subscription-login.org.title')} – <OrgName org={org} />
      </h2>
      {state.found.rotationDue && (
        // in words what an admin does; the command (with the organization's ID) only behind its copy control (C9)
        <div className="flex flex-wrap items-center gap-2 px-4 text-sm text-gray-700" data-testid="orgsubs.rotation">
          <span>{t('subscription-login.org.rotation-due')}</span>
          <CopyButton
            text={`agent-platform subscriptions org-rotate --org ${org}`}
            label={t('subscription-login.org.rotation-copy')}
            status={{ copied: t('calm.copy-id.copied'), failed: t('calm.copy-id.failed') }}
            resetMs={COPIED_MS}
            testId="orgsubs.rotation.copy"
          />
        </div>
      )}
      {shown.length > 0 && (
        <ul className="flex flex-col divide-y divide-gray-100" data-testid="orgsubs.list">
          {shown.map((row) => (
            <Row
              key={row.key}
              row={row}
              now={now}
              open={open}
              onOpen={(what) => onOpen(row.key, what)}
              onChanged={onChanged}
            />
          ))}
        </ul>
      )}
      {shown.length < waiting.length && (
        <Link className={`${LINK} px-4 pb-2`} to="/subscriptions/all?waiting=1" data-testid="orgsubs.show-all">
          {t('calm.overview.show-all', { count: formatNumber(waiting.length, locale) })}
        </Link>
      )}
    </section>
  );
}

/** The waiting subscriptions of every organization the user is an active admin of (module comment); `limit` rows per
 *  organization at most (null: all of them, the full list of the waiting ones). */
export function OrgSubscriptions({ now, limit }: { readonly now: number; readonly limit: number | null }) {
  const { app } = useAppEnv();
  // the joined IDs: a new list of the same organizations is no new value (no read again)
  const joined = useStore((state) => adminOrgIds(state).join(','), app.store);
  const orgs = useMemo(() => (joined === '' ? [] : joined.split(',')), [joined]);
  const { states, reload } = useOrgSubscriptions(orgs);
  const [open, setOpen] = useState<Open>(null);
  const onOpen = useCallback(
    (key: string, what: 'login' | 'mailbox') =>
      setOpen((current) =>
        current !== null && current.key === key && current.what === what
          ? null
          : { key, what, round: (current?.round ?? 0) + 1 },
      ),
    [],
  );
  if (orgs.length === 0) return null;
  return (
    <div className="flex flex-col gap-4" data-testid="orgsubs">
      {orgs.map((org) => (
        <OrgSection
          key={org}
          state={states.get(org)}
          org={org}
          now={now}
          limit={limit}
          open={open}
          onOpen={onOpen}
          onChanged={reload}
        />
      ))}
    </div>
  );
}
