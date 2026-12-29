// Settings section "GitHub" (06-web.md section 8.1, ADR-015, ADR-065): the connection state from the verified,
// decrypted `github` credential (login, how it was made, its scopes – never the token), "Connect GitHub" and "Use an
// existing token" (device request `github.connect`, `Connect.tsx`/`ConnectFlow.tsx`) and
// "Disconnect" (confirmation, `DELETE /v1/me/credentials/github`, then a link to the GitHub settings page where the
// user revokes the app authorization). A connected account shows its release to workgroups (`Release.tsx`, ADR-636).
// Below it the list of all own accounts (`Accounts.tsx`, KOR-47): further
// accounts, the primary badge, reconnect, make primary, disconnect a further account and "Add another account".
import '../../../../core/i18n/lazy/github';
import { useCallback, useEffect, useState } from 'react';
import { disconnectGithub, GITHUB_SETTINGS_URL, loadGithub } from '../../../../core/github/connection';
import { requestErrorCode } from '../../../../core/requests/client';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { REFRESH_MS as SUBSCRIPTIONS_REFRESH_MS } from '../../../subscriptions/useSubscriptions';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { Dialog } from '../../../screens/members/Dialog';
import { useAppEnv } from '../../../shell/context';
import { loadIdentities } from '../../../../core/github/identities';
import { GithubAccounts } from './Accounts';
import { GithubConnect } from './Connect';
import { GithubRelease } from './Release';
import { useReason } from './reason';
import '../../../../core/i18n/lazy/credentials';

const BUTTON =
  'min-h-11 self-start rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 hover:bg-gray-50';

export function GithubSection() {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const reason = useReason();
  // "nicht prüfbar" with the code; for a record whose author is no writer any more the error catalog's text, which
  // names the repair (ADR-082 §9.14) - disconnecting would lose what `credentials rotate --force` re-signs; any other
  // code keeps the plain instruction
  const unverifiable = (code: string): string =>
    code === 'author_not_writer'
      ? t('credentials.unverifiable.why', { code, why: `${error(code).body} ${error(code).action}` })
      : t('github.unverifiable', { code });
  const connection = useStore((state) => state.github, app.store);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [disconnectError, setDisconnectError] = useState<string | null>(null);
  const [disconnected, setDisconnected] = useState<'revoked' | 'kept' | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const load = useCallback(() => {
    loadGithub(app.tasks).then(
      () => setLoadError(null),
      (error: unknown) => setLoadError(requestErrorCode(error)),
    );
  }, [app]);
  useEffect(load, [load]);
  const reload = () => {
    setLoadError(null);
    load();
  };
  // read again while the section is open, never only on mount (owner rule 2026-12-10): as often as the subscription
  // list reads the user's records. A failed re-read says so above the section and clears with the next answer; it
  // never closes a connection flow or the confirmation of a disconnect
  const refresh = useCallback(() => {
    loadGithub(app.tasks).then(
      // an answer ends every failure shown, also one of the first read
      () => {
        setRefreshError(null);
        setLoadError(null);
      },
      (error: unknown) => setRefreshError(requestErrorCode(error)),
    );
  }, [app]);
  useFreshReload(app.store, refresh, SUBSCRIPTIONS_REFRESH_MS);
  const [changes, setChanges] = useState(0);
  const connected = useCallback(() => {
    setDisconnected(null);
    setChanges((count) => count + 1);
    load();
    loadIdentities(app.tasks).catch(() => undefined);
  }, [load, app]);
  const revocable = connection.status === 'connected' && connection.revocable;
  const disconnect = async () => {
    setBusy(true);
    setDisconnectError(null);
    try {
      await disconnectGithub(app.tasks);
      setChanges((count) => count + 1);
      loadIdentities(app.tasks).catch(() => undefined);
      setDisconnected(revocable ? 'revoked' : 'kept');
      setConfirming(false);
    } catch (error) {
      setDisconnectError(requestErrorCode(error));
    } finally {
      setBusy(false);
    }
  };
  if (loadError !== null)
    return (
      <div className="flex flex-col gap-2">
        <p role="alert" data-testid="github.load-failed">
          {t('github.load-failed', { reason: reason(loadError) })}
        </p>
        <button type="button" className={BUTTON} onClick={reload} data-testid="github.reload">
          {t('github.retry')}
        </button>
      </div>
    );
  if (connection.status === 'unknown') return <p data-testid="github.loading">{t('github.loading')}</p>;
  const canConnect = connection.status !== 'connected';
  return (
    <div className="flex flex-col gap-4" data-testid="github.state" data-status={connection.status}>
      {refreshError !== null && (
        <p role="alert" data-testid="github.refresh-failed" data-code={refreshError}>
          {t('github.load-failed', { reason: reason(refreshError) })}
        </p>
      )}
      {connection.status === 'connected' && (
        <div className="flex flex-col gap-1">
          <p data-testid="github.connected">{t('github.connected', { login: connection.login })}</p>
          <p className="text-sm" data-testid="github.source" data-source={connection.source}>
            {t('github.source', { source: t(`github.source.${connection.source}`) })}
          </p>
          <p className="text-sm" data-testid="github.scopes">
            {connection.scopes.length > 0
              ? t('github.scopes', { scopes: connection.scopes.join(', ') })
              : t(`github.scopes.none.${connection.source}`)}
          </p>
          {connection.source === 'token' && connection.scopes.length > 0 && (
            <p className="text-sm text-gray-700" data-testid="github.scopes.classic">
              {t('github.scopes.classic')}
            </p>
          )}
        </div>
      )}
      {connection.status === 'connected' && <GithubRelease wgs={connection.wgs} />}
      {connection.status === 'disconnected' && <p data-testid="github.disconnected">{t('github.disconnected')}</p>}
      {connection.status === 'unverifiable' && (
        <p role="alert" data-testid="github.unverifiable">
          {unverifiable(connection.code)}
        </p>
      )}
      {disconnected === 'revoked' && (
        <p role="status" data-testid="github.disconnected-note" data-revoked="true">
          {t('github.disconnected-note.revoked')}
        </p>
      )}
      {disconnected === 'kept' && (
        <p role="status" data-testid="github.disconnected-note" data-revoked="false">
          {t('github.disconnected-note.kept')}{' '}
          <a
            className="underline"
            href={GITHUB_SETTINGS_URL}
            target="_blank"
            rel="noopener noreferrer"
            data-testid="github.settings-link"
          >
            {t('github.github-settings')}
          </a>
        </p>
      )}
      {canConnect && <GithubConnect onConnected={connected} />}
      {connection.status !== 'disconnected' && (
        <button type="button" className={BUTTON} onClick={() => setConfirming(true)} data-testid="github.disconnect">
          {t('github.disconnect')}
        </button>
      )}
      <GithubAccounts primaryConnected={connection.status === 'connected'} changes={changes} />
      {confirming && (
        <Dialog
          title={t('github.disconnect.title')}
          testId="github.disconnect.dialog"
          busy={busy}
          onClose={() => setConfirming(false)}
        >
          <p data-testid="github.disconnect.body" data-revocable={revocable}>
            {t(revocable ? 'github.disconnect.body.revoked' : 'github.disconnect.body.kept')}
          </p>
          {disconnectError !== null && (
            <p role="alert" data-testid="github.disconnect.failed">
              {t('github.disconnect.failed', { reason: reason(disconnectError) })}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={BUTTON}
              onClick={() => setConfirming(false)}
              disabled={busy}
              data-testid="github.disconnect.cancel"
            >
              {t('github.cancel')}
            </button>
            <button
              type="button"
              className="min-h-11 rounded bg-red-700 px-4 font-semibold text-white"
              onClick={() => void disconnect()}
              disabled={busy}
              data-testid="github.disconnect.confirm"
            >
              {t('github.disconnect')}
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

export const section: SettingsSection = {
  id: 'github',
  page: 'connections',
  order: 50,
  titleKey: 'github.title',
  Component: GithubSection,
};
