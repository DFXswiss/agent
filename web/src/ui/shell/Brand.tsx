// The brand of the shell (06-web.md section 12.3a): the DFX logo and the word "Agent", a link into the app (`/app`) while
// signed in, else to the landing page (`/`). Signed in it heads the sidebar, as in the design's shell (on the icon rail
// the logo alone, 44 px wide); signed out, without a sidebar, it heads the header.
import { Link } from 'react-router-dom';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { APP_START } from '../screens/login/StartRedirect';
import { useAppEnv } from './context';
import { DfxLogo } from './DfxLogo';

export function Brand({ className, textClassName }: { readonly className: string; readonly textClassName: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  return (
    <Link className={className} to={unlocked ? APP_START : '/'} aria-label={t('shell.brand')} data-testid="shell.brand">
      <DfxLogo label={t('shell.logo.alt')} />
      <span className={textClassName} data-testid="shell.brand.text">
        {t('shell.brand')}
      </span>
    </Link>
  );
}
