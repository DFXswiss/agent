// `/login` (06-web.md section 3.4, 04-crypto.md section 5.4): one button. The gesture certifies a new
// non-extractable session key and returns the PRF output that opens the passkey slot; then `GET /v1/me`, log and wrap
// verification of every org, and the route to `next` (or the start page). Without a usable PRF output (`prf_missing`,
// or `decrypt_failed` of the slot) this browser's device key unlocks if the user chose "Remember this browser";
// otherwise the `prf_missing` guidance of WEB-14 (`ui/prf-missing`: recovery code once, no rotation; remember this
// browser; a PRF passkey from another device). After an unlock without PRF of a PRF-capable passkey whose slot is
// missing, the slot is uploaded so the next sign-in needs only the passkey. Only after a sign-in the user started has
// failed (cancelled or refused) does the page offer "Recover your account" (`/recover`) beside the error; a new attempt,
// a success and a fresh page hide it again. The page has no "Stay signed in" switch: the sign-in stays signed in as
// `Prefs` says (rule E-40, on unless switched off for this browser), so the unlock keeps the identity with this
// browser's device key and a reload, a new tab or a restart opens without the passkey; signing out ends it.
import { useState } from 'react';
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { APP_START } from './StartRedirect';
import { CeremonyCancelled } from '../../../core/account/ceremony';
import { type SignIn, signIn } from '../../../core/account/login';
import type { Identity } from '../../../core/crypto/keys';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { unlockSignIn, uploadMissingSlot } from '../../prf-missing/device';
import { PrfMissing } from '../../prf-missing/PrfMissing';
import { signOutHere } from '../../push/start';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import { afterSignIn } from '../../shell/guard';

type Status =
  | { readonly step: 'idle'; readonly notice: string | null }
  | { readonly step: 'working' }
  | { readonly step: 'recovery'; readonly signIn: SignIn };

const BUTTON = 'min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-60';

export function LoginScreen() {
  const { app, credentials, origin } = useAppEnv();
  const { t, error } = useI18n();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  // with the fragment the page that sent the user here had (a search text, an anchor: `loginTarget`)
  const { hash } = useLocation();
  const target = afterSignIn(params.get('next'), hash, APP_START);
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const [status, setStatus] = useState<Status>({ step: 'idle', notice: null });
  if (unlocked && status.step === 'idle') return <Navigate to={target} replace />;

  const finish = async (result: SignIn, identity: Identity) => {
    await app.unlock(identity);
    // unlocked by the device key: a PRF-capable passkey without slot gets its slot now
    await uploadMissingSlot(app, result, identity);
    navigate(target, { replace: true });
  };

  const start = async () => {
    setStatus({ step: 'working' });
    let result: SignIn;
    try {
      result = await signIn({ anon: app.anon, credentials, origin });
      await app.begin(result);
    } catch (caught) {
      const notice = caught instanceof CeremonyCancelled ? t('login.cancelled') : error(errorCode(caught)).title;
      setStatus({ step: 'idle', notice });
      return;
    }
    const unlocking = await unlockSignIn(app, result);
    if (unlocking === null) {
      setStatus({ step: 'recovery', signIn: result });
      return;
    }
    try {
      await finish(result, unlocking);
    } catch (caught) {
      const code = errorCode(caught);
      // an identity that is not the registered one: the §3.3 options (recovery code) instead of a dead end
      if (code === 'decrypt_failed') setStatus({ step: 'recovery', signIn: result });
      else setStatus({ step: 'idle', notice: error(code).title });
    }
  };

  const signOut = async () => {
    await signOutHere(app);
    setStatus({ step: 'idle', notice: null });
  };

  return (
    <main className="mx-auto flex max-w-md flex-col gap-4 p-6" data-testid="login.page">
      <h1 className="text-2xl font-bold tracking-tight">{t('login.title')}</h1>
      {status.step !== 'recovery' ? (
        <>
          <p>{t('login.explain')}</p>
          <button
            type="button"
            className={BUTTON}
            onClick={() => void start()}
            disabled={status.step === 'working'}
            data-testid="login.submit"
          >
            {status.step === 'working' ? t('login.working') : t('login.submit')}
          </button>
          {status.step === 'idle' && status.notice !== null && (
            <div className="flex flex-col gap-1">
              <p role="alert" data-testid="login.error">
                {status.notice}
              </p>
              <Link className="min-h-11 self-start py-2 underline" to="/recover" data-testid="login.recover">
                {t('recover-shell.login-link')}
              </Link>
            </div>
          )}
        </>
      ) : (
        <PrfMissing
          signIn={status.signIn}
          unlock={(identity) => app.unlock(identity)}
          onUnlocked={() => navigate(target, { replace: true })}
          onCancel={() => void signOut()}
        />
      )}
    </main>
  );
}
