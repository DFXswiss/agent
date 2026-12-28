// The use of an own subscription (KOR-69, ADR-090 section 3): whether it serves the user's own sessions (several may,
// ADR-1882, owner decision of 2026-12-27), and beside it "only measure" (the default) or "for sessions of" the
// organizations of the user (and, for a user with the platform role `operator`, the operator's pool). Saved as the
// sealed use of the record (`setSubscriptionUse`); nobody else's session uses the subscription otherwise.
import { useState } from 'react';
import { meOrgs } from '../../core/account/session';
import { type SubscriptionUse, setSubscriptionUse } from '../../core/credentials/subscriptions';
import { isPlatformOperator } from '../../core/platform/admin';
import { requestErrorCode } from '../../core/requests/client';
import { orgEntry } from '../../core/store/slices/orgs';
import { ADMIN_PRIVATE_ACCESSES, featureOn } from '../../core/work/features';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useDirectory } from '../screens/tasks/hooks';
import { PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { OrgChecks } from './OrgChecks';
import '../../core/i18n/lazy/subscription-login';

export function OrgName({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  const directory = useDirectory(org, verified);
  return <>{directory.orgName ?? org.slice(0, 8)}</>;
}

/** What a release to an organization also does while the hub has `admin_private_accesses` on (ADR-1907): it serves
 *  the private organization of each admin of that organization as well. Nothing while the switch is off. */
export function AdminPrivateNote({ id }: { readonly id: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const on = useStore((state) => featureOn(state.config.config, ADMIN_PRIVATE_ACCESSES), app.store);
  if (!on) return null;
  return (
    <p className="text-sm text-gray-700" data-testid={`${id}.admin-private`}>
      {t('subscription-login.orgs.admin-private')}
    </p>
  );
}

function PoolChoice({
  show,
  pool,
  onPool,
}: {
  readonly show: boolean;
  readonly pool: boolean;
  readonly onPool: () => void;
}) {
  const { t } = useI18n();
  // nothing to show while the editor is closed
  if (!show) return null;
  return (
    <label className="flex min-h-11 items-center gap-2">
      <input type="checkbox" checked={pool} onChange={onPool} data-testid="subuse.pool" />
      {t('subscription-login.use.pool')}
    </label>
  );
}

function Choices({
  showPool,
  pool,
  onPool,
  orgs,
  chosen,
  onToggle,
}: {
  readonly showPool: boolean;
  readonly pool: boolean;
  readonly onPool: () => void;
  readonly orgs: readonly string[];
  readonly chosen: readonly string[];
  readonly onToggle: (org: string) => void;
}) {
  return (
    <div className="ml-6 flex flex-col gap-1">
      <AdminPrivateNote id="subuse" />
      <PoolChoice show={showPool} pool={pool} onPool={onPool} />
      <OrgChecks id="subuse.org" orgs={orgs} chosen={chosen} onToggle={onToggle} />
    </div>
  );
}

export function UseEditor({
  id,
  use,
  own,
  onSaved,
}: {
  readonly id: string;
  readonly use: SubscriptionUse;
  /** It serves the user's own sessions now. */
  readonly own: boolean;
  readonly onSaved: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const profile = useStore((state) => state.me.profile, app.store);
  const platform = useStore((state) => (state.orgs.platform === null ? null : state.orgs.platform.state), app.store);
  const userId = useStore((state) => state.me.userId, app.store);
  const operator = isPlatformOperator(platform, userId);
  // an organization the user left, or the pool after losing the role, stays visible so it can be switched off
  const orgs = [...new Set([...meOrgs(profile).map((item) => item.org_id), ...use.orgs])];
  const showPool = operator || use.pool;
  const [ownSessions, setOwnSessions] = useState(own);
  const [shared, setShared] = useState(use.pool || use.orgs.length > 0);
  const [pool, setPool] = useState(use.pool);
  const [chosen, setChosen] = useState<readonly string[]>(use.orgs);
  const [state, setState] = useState<{ readonly kind: 'idle' | 'saving' | 'saved' } | { kind: 'error'; code: string }>({
    kind: 'idle',
  });
  const toggle = (org: string) =>
    setChosen((current) => (current.includes(org) ? current.filter((item) => item !== org) : [...current, org]));
  const save = async () => {
    setState({ kind: 'saving' });
    try {
      // the own sessions are named only when they change, so a save of the sharing leaves them as they are
      await setSubscriptionUse(
        app.tasks,
        id,
        shared ? { pool, orgs: chosen } : null,
        ownSessions === own ? undefined : ownSessions,
      );
      setState({ kind: 'saved' });
      onSaved();
    } catch (error) {
      setState({ kind: 'error', code: requestErrorCode(error) });
    }
  };
  return (
    <fieldset className="flex flex-col gap-1" data-testid="subuse">
      <legend>{t('subscription-login.use.label')}</legend>
      <label className="flex min-h-11 items-center gap-2">
        <input
          type="checkbox"
          checked={ownSessions}
          onChange={() => setOwnSessions(!ownSessions)}
          data-testid="subuse.own"
        />
        {t('subscription-login.use.own')}
      </label>
      <label className="flex min-h-11 items-center gap-2">
        <input
          type="radio"
          name={`subuse-${id}`}
          checked={!shared}
          onChange={() => setShared(false)}
          data-testid="subuse.measure"
        />
        {t('subscription-login.use.measure')}
      </label>
      <label className="flex min-h-11 items-center gap-2">
        <input
          type="radio"
          name={`subuse-${id}`}
          checked={shared}
          onChange={() => setShared(true)}
          data-testid="subuse.shared"
        />
        {t('subscription-login.use.shared')}
      </label>
      {shared && (
        <Choices
          showPool={showPool}
          pool={pool}
          onPool={() => setPool(!pool)}
          orgs={orgs}
          chosen={chosen}
          onToggle={toggle}
        />
      )}
      <button
        type="button"
        className={PRIMARY}
        disabled={state.kind === 'saving'}
        onClick={() => void save()}
        data-testid="subuse.save"
      >
        {t('subscription-login.use.save')}
      </button>
      {state.kind === 'saved' && (
        <p role="status" data-testid="subuse.saved">
          {t('subscription-login.saved')}
        </p>
      )}
      {state.kind === 'error' && (
        <p role="alert" data-testid="subuse.failed" data-code={state.code}>
          {t('subscription-login.save-failed', { reason: reason(state.code) })}
        </p>
      )}
    </fieldset>
  );
}
