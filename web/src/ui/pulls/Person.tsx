// The age and the responsible person of a linked pull request on its row (contracts/changes/PR-AGE-RESPONSIBLE.md, the
// owner's order of 2026-12-14):
//
// - `AgeLine`: when GitHub opened the pull request (`opened_at`, contracts/changes/PULLS-LINK-STATES.md), the time the
//   lists are ordered and filtered by; while the hub does not know it, since when the link exists ("Opened 3 hr ago" for
//   a pull request a session opened, "Linked …" for one a person linked, "Opened or linked …" where the hub's answer does
//   not tell which of the two it is). The age filter says "Older than 24 h", so the row repeats it nowhere.
// - `PersonLine`: the name of the responsible person (`core/pulls/person.ts`). A row that carries the hub's person (`personId`, while
//   the hub has the feature `pulls_stale_by_person` on, PR-STALE-BY-PERSON) shows that person and reads nothing for it.
//   Without it: the person set for the link, else the task's, "being read" while it is not known yet, "nobody" when it
//   can never be known; it reads the task row and opener it needs.
// - `PersonChange` (in "Details", for users who may write in the workgroup, the right a task's person is changed with):
//   the person of the link by hand, or "As the task" to follow the task's person again.
import { useEffect, useId, useMemo, useState } from 'react';
import { setAssignee } from '../../core/pulls/links';
import { linkPerson, readPeople } from '../../core/pulls/person';
import type { PullLink } from '../../core/pulls/state';
import { sendErrorCode } from '../../core/tasks/send';
import type { StoreState } from '../../core/store/store';
import { TimeLabel } from '../calm/TimeLabel';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { PickerSelect } from '../lists/PickerSelect';
import { personName } from '../names/names';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { usePeople } from '../screens/tasks/tickets';
import { useAppEnv } from '../shell/context';

/** What the time of a row is, as far as the hub's answer says it: GitHub's opening for a link a session made (it opened
 *  the pull request) or where the two times differ; the linking where the hub answers no `opened_at`. Of a person's link
 *  whose two times are equal nobody can tell: the hub answers the link's own time where it holds no opening, and in a
 *  list by state it answers the opening as both. The row then says "Opened or linked", never one of the two as a fact. */
function ageKind(link: PullLink): 'opened' | 'linked' | 'either' {
  if (link.sessionId !== null) return 'opened';
  if ((link.openedAt ?? null) === null) return 'linked';
  return link.openedAt === link.createdAt ? 'either' : 'opened';
}

/** When GitHub opened the pull request, else since when the link exists (`ageKind`). */
export function AgeLine({ link }: { readonly link: PullLink }) {
  const { t } = useI18n();
  const at = link.openedAt ?? link.createdAt;
  const kind = ageKind(link);
  return (
    <span
      className="inline-flex min-w-0 max-w-full flex-wrap items-center gap-x-2"
      data-testid="pulls.age"
      data-at={at}
      data-kind={kind}
    >
      <span>{t(`pulls.age.${kind}`)}</span>
      <TimeLabel at={Date.parse(at)} testId="pulls.age.time" />
    </span>
  );
}

/** The person of a link as a stable text: a person's ID, `pending` or `unresolvable`. */
function usePersonOf(link: PullLink): string {
  const { app } = useAppEnv();
  const select = useMemo(
    () =>
      (state: StoreState): string => {
        const found = linkPerson(state, link);
        return found.kind === 'person' ? found.person : found.kind;
      },
    [link],
  );
  const found = useStore(select, app.store);
  useEffect(() => {
    if (found === 'pending') void readPeople(app.tasks, [link]);
  }, [app, link, found]);
  return found;
}

/** The responsible person by name (module comment), in a column that names what it holds. */
export function PersonLine({ org, link }: { readonly org: string; readonly link: PullLink }) {
  const { t } = useI18n();
  const found = usePersonOf(link);
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const text =
    found === 'pending'
      ? t('pulls.person.pending')
      : found === 'unresolvable'
        ? t('pulls.person.nobody')
        : personName(t, directory, found);
  return (
    <span
      className="min-w-0 break-words"
      data-testid="pulls.person"
      data-person={found}
      data-own={link.assigneeId === undefined ? 'no' : 'yes'}
    >
      {text}
    </span>
  );
}

type Saving = { kind: 'idle' } | { kind: 'busy' } | { kind: 'saved' } | { kind: 'error'; code: string };

/** The person of the link by hand, or as the task (module comment). */
export function PersonChange({ org, link }: { readonly org: string; readonly link: PullLink }) {
  const { t, error } = useI18n();
  const { app } = useAppEnv();
  const people = usePeople(org);
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const id = useId();
  const [saving, setSaving] = useState<Saving>({ kind: 'idle' });
  const value = link.assigneeId ?? '';
  // a person set by hand who is no member any more stays the current value, named as the row names them (an ID is
  // never shown, C9)
  const options =
    value === '' || people.some((person) => person.id === value)
      ? people
      : [...people, { id: value, name: personName(t, directory, value) }];
  const change = async (next: string) => {
    setSaving({ kind: 'busy' });
    try {
      await setAssignee(app.tasks, org, link, next === '' ? null : next);
      setSaving({ kind: 'saved' });
    } catch (failure) {
      setSaving({ kind: 'error', code: sendErrorCode(failure) });
    }
  };
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="pulls.person.change">
      <label htmlFor={id} className="text-gray-700">
        {t('pulls.person.change')}
      </label>
      <PickerSelect
        id={id}
        className="min-h-11 min-w-0 max-w-full self-start rounded border border-gray-300 bg-white px-2"
        options={[
          { value: '', label: t('pulls.person.task') },
          ...options.map((person) => ({ value: person.id, label: person.name })),
        ]}
        value={value}
        disabled={saving.kind === 'busy'}
        onChange={(next) => void change(next)}
        testId="pulls.person.select"
      />
      {saving.kind === 'saved' && (
        <p role="status" className="text-green-800" data-testid="pulls.person.saved">
          {t('pulls.person.saved')}
        </p>
      )}
      {saving.kind === 'error' && (
        <p role="alert" className="text-red-800" data-testid="pulls.person.error" data-code={saving.code}>
          {error(saving.code).title}
        </p>
      )}
    </div>
  );
}
