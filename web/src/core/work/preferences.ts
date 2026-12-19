// The notification preferences of work management in the web client (ADR-906 section 9; the hub of WM-16a, the page
// of WM-17): one switch per preference key of the hub's notification kinds (`core/notifications/work-kinds.ts`
// `PREFERENCES`), stored centrally in the person's settings (E-50) - `settings.work_notifications` of `GET /v1/me`,
// written with `PUT /v1/me/settings` and only the changed key (the hub keeps the others). A key the person never set is
// on. The hub answers the field only while work management is on; without it nothing is known and nothing is shown as a
// choice (a failed or missing read is never "all on").
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { setProfile } from '../store/slices/me';
import type { Store, StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';

/** The person's switches as the hub answered them, null while the profile holds none. */
export function selectPreferences(state: StoreState): Readonly<Record<string, boolean>> | null {
  const settings = state.me.profile?.settings;
  const found = isRecord(settings) ? settings.work_notifications : undefined;
  if (!isRecord(found)) return null;
  return Object.values(found).every((value) => typeof value === 'boolean')
    ? (found as Readonly<Record<string, boolean>>)
    : null;
}

/** Whether `key` is on: the hub's value, on where the person never set it (the hub answers every key it knows). */
export const preferenceOn = (preferences: Readonly<Record<string, boolean>>, key: string): boolean =>
  preferences[key] !== false;

/**
 * Sets one switch (`PUT /v1/me/settings` with the stored model settings, `locale` the one the interface shows, and
 * `work_notifications: {key: on}`). The hub's answer is what the page then shows: an answer that does not carry the
 * value sent is `unavailable`, and nothing changes.
 */
export async function savePreference(
  context: Pick<TasksContext, 'client'> & { readonly store: Store },
  key: string,
  on: boolean,
  locale: string,
): Promise<void> {
  const profile = context.store.getState().me.profile;
  const settings = isRecord(profile?.settings) ? profile.settings : {};
  const body = {
    model_access: typeof settings.model_access === 'string' ? settings.model_access : 'auto',
    model_id: typeof settings.model_id === 'string' ? settings.model_id : null,
    locale,
    work_notifications: { [key]: on },
  };
  const generation = context.store.generation;
  const saved = await context.client.request('PUT', '/v1/me/settings', { body });
  const answered = isRecord(saved) && isRecord(saved.work_notifications) ? saved.work_notifications[key] : undefined;
  if (answered !== on) throw new HubError('unavailable', 200);
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return;
  setProfile(context.store, { ...profile, settings: saved });
}
