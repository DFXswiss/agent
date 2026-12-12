// The platform admin right of the signed-in user (06-web.md section 7.6) for the screen; the navigation entry reads the
// same right from the store (`nav.ts`), so the start bundle does not pull the screen in (06-web.md section 12.2).
import { isPlatformAdmin, isPlatformOperator } from '../../../core/platform/admin';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';

/** The verified platform admin right of the signed-in user (null while the platform log is not verified). */
export function usePlatformAdmin(): boolean | null {
  const { app } = useAppEnv();
  const platform = useStore((state) => state.orgs.platform?.state ?? null, app.store);
  const userId = useStore((state) => state.me.userId, app.store);
  return platform === null ? null : isPlatformAdmin(platform, userId);
}

/** The verified platform role `operator` of the signed-in user (false while the platform log is not verified). */
export function usePlatformOperator(): boolean {
  const { app } = useAppEnv();
  const platform = useStore((state) => state.orgs.platform?.state ?? null, app.store);
  const userId = useStore((state) => state.me.userId, app.store);
  return isPlatformOperator(platform, userId);
}
