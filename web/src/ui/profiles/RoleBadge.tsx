// The role of a session (ADR-094 section 7): the name of the rights profile it works with, as the hub serves it on the
// session row (`effective_profile`: its own, its ancestors' and its task's; contracts/changes/TASK-SESSION-FACTS.md),
// a built-in role in the catalog's words, an own profile by its name; nothing for a session without a profile. A
// main agent of the start page (no session row) shows its task's profile (`task_row.agent_profile`), the profile its
// main sessions work with.
import '../../core/i18n/lazy/profiles';
import { profileOf, ROLES } from '../../core/profiles/profiles';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';

type Source = { readonly session: string; readonly profile?: never } | { readonly profile: unknown };

export function RoleBadge(source: Source) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const effective = useStore(
    (state) => ('session' in source ? state.tasks.sessions[source.session]?.row.effective_profile : null),
    app.store,
  );
  const role = profileOf('session' in source ? effective : source.profile)?.name ?? null;
  if (role === null) return null;
  return (
    <span className="rounded bg-indigo-50 px-2 text-xs text-indigo-900" data-testid="session.role" data-role={role}>
      {(ROLES as readonly string[]).includes(role) ? t(`profiles.role.${role}`) : role}
    </span>
  );
}
