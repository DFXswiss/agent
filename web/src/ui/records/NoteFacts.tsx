// One note of a task about a pull request and the texts of a list of them (ADR-2925), shared by the notes card of the pull
// request's page (`PullNotes.tsx`) and its list page (`PullNotesAll.tsx`).
import '../../core/i18n/lazy/records';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import type { PullRef } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import type { NoteClass, PullNote } from '../../core/records/model';
import { readNoteTexts } from '../../core/records/sealed';
import { Disclosure } from '../calm/Disclosure';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';

const SHORT = 12;
/** The most characters of a text shown without its fold. */
export const LEAD = 280;

const TONE: Readonly<Record<NoteClass, 'bad' | 'warn' | 'neutral'>> = {
  merge_blocker: 'bad',
  task_todo: 'warn',
  hint: 'neutral',
  measurement: 'neutral',
};

/** The list page of every note about the pull request in the organization. */
export const notesPath = (pull: PullRef, org: string): string =>
  `${deepLinkPath(pull)}/notes/${encodeURIComponent(org)}`;

/** The opened texts of `notes` by note, each looked for once (null: not readable here); absent while it is read. */
export function useNoteTexts(
  org: string,
  repo: string,
  notes: readonly PullNote[],
): ReadonlyMap<string, string | null> {
  const { app } = useAppEnv();
  const [texts, setTexts] = useState<ReadonlyMap<string, string | null>>(new Map());
  // the notes asked for: a further page neither drops an answer still on its way nor asks for it again
  const asked = useRef(new Set<string>());
  useEffect(() => {
    const wanted = notes.filter((note) => !asked.current.has(note.id));
    if (wanted.length === 0) return;
    for (const note of wanted) asked.current.add(note.id);
    void readNoteTexts(app.tasks, org, repo, wanted).then((found) =>
      setTexts((known) => new Map([...known, ...wanted.map((note) => [note.id, found.get(note.id) ?? null] as const)])),
    );
  }, [app, org, repo, notes]);
  return texts;
}

/** The beginning of a text: its first line, at most `LEAD` characters. */
function leadOf(text: string): string {
  const line = text.trim().split('\n', 1)[0]!;
  const characters = [...line];
  return characters.length <= LEAD ? line : `${characters.slice(0, LEAD).join('')} …`;
}

/** One note: class, head, author's task, time and text; `text` undefined while it is read, null when it cannot be opened here. */
export function NoteFacts({
  org,
  note,
  text,
}: {
  readonly org: string;
  readonly note: PullNote;
  readonly text: string | null | undefined;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const number = useStore((state) => state.tasks.tasks[note.task_id]?.number ?? null, app.store);
  const lead = typeof text === 'string' ? leadOf(text) : null;
  return (
    <div
      className="flex min-w-0 flex-col gap-1"
      data-testid="notes.note"
      data-note={note.id}
      data-class={note.class}
      data-head={note.head_sha}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-sm text-gray-700">
        <StateLabel label={t(`records.class.${note.class}`)} tone={TONE[note.class]} wrap testId="notes.class" />
        <span>
          {t('records.record.col.head')}{' '}
          <code className="font-mono text-xs" data-testid="notes.head">
            {note.head_sha.slice(0, SHORT)}
          </code>
        </span>
        <Link
          className="inline-flex min-h-11 min-w-0 items-center text-blue-800 underline [overflow-wrap:anywhere]"
          to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(note.task_id)}`}
          data-testid="notes.task"
        >
          {number === null ? t('records.task.unnumbered') : t('records.task.number', { number: String(number) })}
        </Link>
        <TimeLabel at={Date.parse(note.at)} testId="notes.at" />
      </div>
      {text === undefined && (
        <p role="status" className="m-0 text-sm text-gray-600" data-testid="notes.loading">
          {t('records.notes.loading')}
        </p>
      )}
      {text === null && (
        <p className="m-0 text-xs text-gray-500" data-testid="notes.sealed">
          {t('records.notes.sealed')}
        </p>
      )}
      {lead !== null && (
        <p className="m-0 text-sm text-gray-900 [overflow-wrap:anywhere]" data-testid="notes.text">
          {lead}
        </p>
      )}
      {typeof text === 'string' && lead !== text.trim() && (
        <Disclosure summary={t('records.notes.whole')} testId="notes.whole">
          <p className="m-0 whitespace-pre-wrap text-sm [overflow-wrap:anywhere]" data-testid="notes.whole.text">
            {text}
          </p>
        </Disclosure>
      )}
    </div>
  );
}
