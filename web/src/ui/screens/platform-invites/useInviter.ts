// The inviter right of the signed-in user (06-web.md section 7.4) for the screen; the navigation entry reads the same
// right from the store (`nav.ts`), so the start bundle does not pull the screen in (06-web.md section 12.2).
import { useEffect } from 'react';
import { isInviter } from '../../../core/platform/invites';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** The verified inviter right of the signed-in user (null while the platform log is not verified). The platform log is
 *  verified by the log job of an org; a fresh session may not have run it yet, so a page without it asks for it. */
export function useInviter(): boolean | null {
  const { app } = useAppEnv();
  const platform = useStore((state) => state.orgs.platform?.state ?? null, app.store);
  const userId = useStore((state) => state.me.userId, app.store);
  const activeOrg = useStore((state) => state.session.activeOrg, app.store);
  const missing = platform === null;
  useEffect(() => {
    if (missing && activeOrg !== null) app.tasks.refreshLog(activeOrg).catch(() => false);
  }, [app, missing, activeOrg]);
  return platform === null ? null : isInviter(platform, userId);
}
