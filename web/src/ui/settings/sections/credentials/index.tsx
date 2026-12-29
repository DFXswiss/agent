// Settings section "Credentials" (06-web.md section 8.2, ADR-010, ADR-011): the stored credentials (list with version
// and "Delete"), the API keys, the Claude and the ChatGPT subscription (`ProgramSubscription.tsx`), both with the same
// login (`ProgramLogin.tsx`: relay or mailbox automation) and a field for a token entered by hand, and the mailbox of
// the automation. A finished login closes and names the address it connected. For an expired subscription token the
// one control of the login reads "Log in again"; `?renew=1` (`RENEW_PARAM`) opens the Claude login at once,
// `?renew=openai` (`RENEW_OPENAI`) the ChatGPT one.
// All records are encrypted and opened in the browser
// under the user's `CK` (`core/credentials/records.ts`); only their non-secret summary is shown. GitHub has its own
// section (WEB-09). While the hub has `org_kas` and `org_subscriptions` on, an active admin also finds the KAS login of each of its
// organizations here, below the list (`OrgKas.tsx`, ADR-418 and ADR-1892 as amended on 2026-12-23).
import { useCallback, useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { MULTI_AGENT } from '../../../../core/credentials/central';
import { RENEW_PARAM, renewProgram } from '../../../../core/subscriptions/subscriptions';
import { loadCredentials } from '../../../../core/credentials/records';
import type { Program } from '../../../../core/credentials/subscriptions';
import { requestErrorCode } from '../../../../core/requests/client';
import { featureOn } from '../../../../core/work/features';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { REFRESH_MS as SUBSCRIPTIONS_REFRESH_MS } from '../../../subscriptions/useSubscriptions';
import { useStore } from '../../../hooks/useStore';
import { useNow } from '../../../countdown/useNow';
import { CLOCK_MS } from '../../../calm/TimeLabel';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import { ApiKey } from './ApiKey';
import { CredentialList } from './CredentialList';
import { BUTTON } from './DevicePicker';
import { loginState } from './loginState';
import { Mailbox } from './Mailbox';
import { ModelAccess } from './ModelAccess';
import { OrgKasLogins } from './OrgKas';
import { ProgramLogin } from './ProgramLogin';
import { ProgramSubscription } from './ProgramSubscription';
import '../../../../core/i18n/lazy/credentials';

/** A login finished here: the address the device named, if it did, and whether the records were read since. */
interface Connected {
  readonly email: string | null;
  readonly read: boolean;
}

export function CredentialsSection() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const entries = useStore((state) => state.credentials.entries, app.store);
  // ADR-1027: the parts of the further programs' families (`openai`, `google`) only while the hub has `multi_agent` on
  const multiAgent = useStore((state) => featureOn(state.config.config, MULTI_AGENT), app.store);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [connected, setConnected] = useState<Partial<Readonly<Record<Program, Connected>>>>({});
  const [refreshError, setRefreshError] = useState<string | null>(null);
  // the organizations' KAS logins are read again after the user moved its own one to an organization
  const [kasRound, setKasRound] = useState(0);
  const load = useCallback(
    (onRead?: () => void) => {
      loadCredentials(app.tasks).then(
        () => {
          setLoadError(null);
          onRead?.();
        },
        (error: unknown) => setLoadError(requestErrorCode(error)),
      );
    },
    [app],
  );
  useEffect(() => load(), [load]);
  const reload = () => {
    setLoadError(null);
    load();
  };
  // read again while the section is open, never only on mount (owner rule 2026-12-10): as often as the subscription
  // list reads the user's records. A failed re-read says so above the section and clears with the next answer; it
  // never closes a login, the key field or the mailbox the user is working in
  const refresh = useCallback(() => {
    // the organizations' KAS logins join the same refresh: each shown card reads its record again (`OrgKas.tsx`)
    setKasRound((value) => value + 1);
    loadCredentials(app.tasks).then(
      // an answer ends every failure shown, also one of the first read
      () => {
        setRefreshError(null);
        setLoadError(null);
      },
      (error: unknown) => setRefreshError(requestErrorCode(error)),
    );
  }, [app]);
  useFreshReload(app.store, refresh, SUBSCRIPTIONS_REFRESH_MS);
  // a link that asks for a login (`RENEW_PARAM`, the action of "My subscriptions" and the hub's notification): that
  // login opens at once (state derived during render, as `?login=` of "My subscriptions"); the mark is taken once and
  // the section's anchor stays, so the page keeps the login in view
  const location = useLocation();
  const navigate = useNavigate();
  const wanted = new URLSearchParams(location.search).get(RENEW_PARAM);
  const [taken, setTaken] = useState<string | null>(null);
  // the login a link asks for: kept while the section has nothing to show it in (a failed load), cleared once that login
  // answered it, so a later load opens nothing again
  const [asked, setAsked] = useState<Program | null>(null);
  // a login that opens ends what the page said of the one before
  const opened = useCallback((program: Program) => {
    setAsked((current) => (current === program ? null : current));
    setConnected((current) => ({ ...current, [program]: undefined }));
  }, []);
  if (wanted !== taken) {
    setTaken(wanted);
    if (wanted !== null) setAsked(renewProgram(wanted));
  }
  useEffect(() => {
    if (wanted === null) return;
    const next = new URLSearchParams(location.search);
    next.delete(RENEW_PARAM);
    void navigate({ search: next.toString(), hash: location.hash }, { replace: true });
  }, [wanted, location.search, location.hash, navigate]);
  // one clock of the section, shared with the list, at the pace of every shown time (`CLOCK_MS` of `TimeLabel`): a
  // token that ends while the page is open shows as ended
  const now = useNow(true, CLOCK_MS);
  // the address a device does not name is the one of the record it stored, known once the records are read again
  const done = useCallback(
    (program: Program, email: string | null) => {
      setConnected((current) => ({ ...current, [program]: { email, read: false } }));
      load(() =>
        setConnected((current) => {
          const known = current[program];
          return known === undefined ? current : { ...current, [program]: { ...known, read: true } };
        }),
      );
    },
    [load],
  );
  if (loadError !== null)
    return (
      <div className="flex flex-col gap-2">
        <p role="alert" data-testid="credentials.load-failed" data-code={loadError}>
          {t('credentials.load-failed', { reason: reason(loadError) })}
        </p>
        <button type="button" className={BUTTON} onClick={reload} data-testid="credentials.reload">
          {t('credentials.retry')}
        </button>
      </div>
    );
  if (entries === null) return <p data-testid="credentials.loading">{t('credentials.loading')}</p>;
  const stored = (kind: string) => entries.some((entry) => entry.kind === kind && entry.status === 'verified');
  // the login of either provider: one that has ended reads "Log in again" on its one control (`loginLabel`)
  const claude = loginState(entries, 'claude_subscription', now);
  const openai = loginState(entries, 'openai_subscription', now);
  // its device signs in with the mailbox its own record holds, else with the general one
  const login = (program: Program, state: typeof claude) => {
    const known = connected[program];
    return (
      <ProgramLogin
        program={program}
        login={state}
        automatic={stored('mailbox') || state.mailbox}
        connected={known && (known.email ?? (known.read ? state.email : null))}
        unused={known?.read === true && state.unused}
        asked={asked === program}
        onOpened={opened}
        onDone={done}
      />
    );
  };
  // what a token entered by hand says of the use it kept, unless the finished login above it says it
  const unused = (program: Program, state: typeof claude) => state.unused && connected[program] === undefined;
  return (
    <div className="flex flex-col gap-6" data-testid="credentials.section">
      {refreshError !== null && (
        <p role="alert" data-testid="credentials.refresh-failed" data-code={refreshError}>
          {t('credentials.load-failed', { reason: reason(refreshError) })}
        </p>
      )}
      <CredentialList
        entries={entries}
        onChanged={load}
        onMoved={() => {
          load();
          setKasRound((value) => value + 1);
        }}
        now={now}
      />
      <OrgKasLogins round={kasRound} now={now} />
      <ApiKey stored={stored('anthropic_api_key')} onSaved={load} />
      <ProgramSubscription
        provider="claude"
        stored={claude.stored}
        unused={unused('claude', claude)}
        onSaved={load}
      >
        {login('claude', claude)}
      </ProgramSubscription>
      <Mailbox stored={stored('mailbox')} onSaved={load} />
      {multiAgent && (
        // the second agent program's API key and subscription login: records under `CK` in the same list and flow as
        // the first program's (the owner decision of 2026-12-14, ADR-1027)
        <>
          <ApiKey kind="openai_api_key" stored={stored('openai_api_key')} onSaved={load} />
          <ProgramSubscription
            provider="openai"
            stored={openai.stored}
            unused={unused('openai', openai)}
            onSaved={load}
          >
            {login('openai', openai)}
          </ProgramSubscription>
        </>
      )}
      {multiAgent && <ModelAccess />}
    </div>
  );
}

export const section: SettingsSection = {
  id: 'credentials',
  page: 'access',
  order: 62,
  titleKey: 'credentials.title',
  Component: CredentialsSection,
};
