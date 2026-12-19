// The signed-in person as the shell shows them (the design's profile row and account menu): the own name in the active
// organization (the newest verified own `member.profile`, as `selectOwnName`), its initials in a 32 px circle, and the
// name of the active organization.
import { orgEntry } from '../../core/store/slices/orgs';
import { useStore } from '../hooks/useStore';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from './context';

/** The initials of a name: the first letter of its first two words, upper case ('' without a name). */
export function initials(name: string): string {
  return name
    .trim()
    .split(/\s+/)
    .filter((word) => word !== '')
    .slice(0, 2)
    .map((word) => [...word][0]!.toUpperCase())
    .join('');
}

export interface ShellPerson {
  readonly org: string | null;
  readonly userId: string | null;
  /** The own name, '' until it is read. */
  readonly name: string;
  /** The name of the active organization, null until it is read. */
  readonly orgName: string | null;
}

export function usePerson(): ShellPerson {
  const { app } = useAppEnv();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const userId = useStore((state) => state.me.userId, app.store);
  const verified = useStore((state) => org !== null && orgEntry(state.orgs, org).log !== null, app.store);
  const directory = useDirectory(org ?? '', verified);
  const name = org === null || userId === null ? '' : (directory.ownNames.get(userId) ?? '');
  return { org, userId, name, orgName: org === null ? null : (directory.orgName ?? null) };
}

/** The initials in the design's 32 px circle (decorative: the name stands beside it). */
export function Avatar({ name, testId }: { readonly name: string; readonly testId: string }) {
  return (
    <span
      className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-gray-100 text-xs font-semibold text-gray-900"
      aria-hidden="true"
      data-testid={testId}
    >
      {initials(name)}
    </span>
  );
}
