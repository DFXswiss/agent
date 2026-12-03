// `/app`: the way into the app (06-web.md section 2.4). Unauthenticated → `/login`; unlocked → the last org used on
// this browser (`/o/:org`), or the settings when the user has no org yet. `/` is the public landing page (section
// 2.4a); every way into the app that used to go to `/` (sign-in without `next`, "to my account", not found, the
// installed app's start URL) goes here.
import { Navigate } from 'react-router-dom';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** The path of the way into the app. */
export const APP_START = '/app';

/** Where an unlocked browser enters the app: its landing org, else the settings. */
export function startTarget(org: string | null): string {
  return org === null ? '/settings' : `/o/${org}`;
}

export function StartRedirect() {
  const { app } = useAppEnv();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  if (!unlocked) return <Navigate to="/login" replace />;
  return <Navigate to={startTarget(app.landingOrg())} replace />;
}
