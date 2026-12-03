// The platform admin right of the signed-in user (06-web.md section 7.6), shared by the screen and the header entry; a
// module of its own so the header in the start bundle does not pull the whole screen in (06-web.md section 12.2).
import { isPlatformAdmin } from '../../../core/platform/fleet';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** The verified platform admin right of the signed-in user (null while the platform log is not verified). */
export function usePlatformAdmin(): boolean | null {
  const { app } = useAppEnv();
  const platform = useStore((state) => state.orgs.platform?.state ?? null, app.store);
  const userId = useStore((state) => state.me.userId, app.store);
  return platform === null ? null : isPlatformAdmin(platform, userId);
}
