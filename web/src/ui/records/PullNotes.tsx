// The notes of tasks about a pull request on its page (ADR-2925, docs/platform/pull-request-records.md, "The notes of
// tasks"), one card per organization that links or names it: what a task found about the pull request - its own or
// another task's -, which it writes to the hub instead of a comment on GitHub.
//
// Each note shows its class, the head it refers to, its author's task, when it was written and its text; a long text
// shows its beginning and folds the whole. The newest ten first (calm pages, C3), ten more on request up to the oldest.
// The clear facts come from the Agent API (`core/records/notes.ts`), the texts from the events of the authors'
// workgroups, opened in the browser; a note of a workgroup the reader does not read says that its text cannot be
// opened. A pull request without a note, and one the hub keeps no row of, has no card.
//
// Calm like the records above it: while the page is visible it reads the newest page again every `FRESH_MS` and offers a
// newer note in one line, without moving the page; where nothing is shown yet, a first note appears by itself.
import '../../core/i18n/lazy/records';
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import type { PullRef } from '../../core/pulls/address';
import type { DeepLinkFound } from '../../core/pulls/deeplink';
import { HubError } from '../../core/net/signedFetch';
import type { NoteClass, PullNote } from '../../core/records/model';
import { type NotePage, readNotes } from '../../core/records/notes';
import { readNoteTexts } from '../../core/records/sealed';
import { requestErrorCode } from '../../core/requests/client';
import { CARD_SECTION, CARD_TITLE } from '../calm/Card';
import { Disclosure } from '../calm/Disclosure';
import { Info, InfoRow } from '../calm/Info';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { BUTTON as KIT_BUTTON } from '../screens/members/ActionDialog';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
const SHORT = 12;
/** The most characters of a text shown without its fold. */
export const LEAD = 280;
/** How often a visible page looks for a newer note. */
export const NOTES_FRESH_MS = 30_000;

const TONE: Readonly<Record<NoteClass, 'bad' | 'warn' | 'neutral'>> = {
  merge_blocker: 'bad',
  task_todo: 'warn',
  hint: 'neutral',
  measurement: 'neutral',
};

/** The cards of the organizations that link or name the pull request (module comment). */
export function PullNotes({ pull, found }: { readonly pull: PullRef; readonly found: DeepLinkFound }) {
  const { hits, tasks } = found;
  const orgs = useMemo(() => [...new Set([...hits, ...tasks].map((item) => item.org))], [hits, tasks]);
  return (
    <>
      {orgs.map((org) => (
        <OrgNotes key={org} org={org} pull={pull} several={orgs.length > 1} />
      ))}
    </>
  );
}

interface Shown {
  /** Every note read so far, newest first. */
  readonly notes: readonly PullNote[];
  readonly next: string | null;
  /** How many of them the card shows. */
  readonly count: number;
}

const EMPTY: Shown = { notes: [], next: null, count: 0 };
const first = (page: NotePage): Shown => ({ ...page, count: OVERVIEW_LIMIT });

/** A first page; a pull request the hub keeps no row of (or a hub before the route) has no notes. */
const orNone = (caught: unknown): NotePage => {
  if (caught instanceof HubError && caught.code === 'not_found') return EMPTY;
  throw caught;
};

function OrgNotes({ org, pull, several }: { readonly org: string; readonly pull: PullRef; readonly several: boolean }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const heading = useId();
  const directory = useDirectory(org, true);
  const [shown, setShown] = useState<Shown>(EMPTY);
  const [texts, setTexts] = useState<ReadonlyMap<string, string | null>>(new Map());
  const [fresh, setFresh] = useState<NotePage | null>(null);
  const [code, setCode] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);

  const newest = useCallback(() => readNotes(app.tasks, org, pull, null).catch(orNone), [app, org, pull]);
  useEffect(() => {
    let live = true;
    newest().then(
      (page) => {
        if (!live) return;
        setShown(first(page));
        setCode(null);
      },
      (caught: unknown) => live && setCode(requestErrorCode(caught)),
    );
    return () => {
      live = false;
    };
  }, [newest, attempt]);

  const top = shown.notes[0]?.id ?? null;
  useEffect(() => {
    let live = true;
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'hidden') return;
      newest().then(
        (page) => {
          const id = page.notes[0]?.id ?? null;
          if (!live || id === null || id === top) return;
          if (top === null) setShown(first(page));
          else setFresh(page);
        },
        // a failed look keeps the page as it is
        () => undefined,
      );
    }, NOTES_FRESH_MS);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [newest, top]);

  const rows = useMemo(() => shown.notes.slice(0, shown.count), [shown]);
  useEffect(() => {
    // a text is looked for once per read of the page (`null`: not readable here)
    const wanted = rows.filter((note) => !texts.has(note.id));
    if (wanted.length === 0) return undefined;
    let live = true;
    void readNoteTexts(app.tasks, org, pull.repo, wanted).then((found) => {
      if (live)
        setTexts((known) => new Map([...known, ...wanted.map((note) => [note.id, found.get(note.id) ?? null] as const)]));
    });
    return () => {
      live = false;
    };
  }, [app, org, pull, rows, texts]);

  const more = async () => {
    const count = shown.count + OVERVIEW_LIMIT;
    if (shown.next === null || shown.notes.length >= count) {
      setShown({ ...shown, count });
      return;
    }
    setBusy(true);
    try {
      const page = await readNotes(app.tasks, org, pull, shown.next);
      setShown({ notes: [...shown.notes, ...page.notes], next: page.next, count });
      setCode(null);
    } catch (caught) {
      setCode(requestErrorCode(caught));
    }
    setBusy(false);
  };
  const apply = () => {
    setShown(first(fresh!));
    setFresh(null);
  };

  if (rows.length === 0 && code === null) return null;
  return (
    <section className={CARD_SECTION} aria-labelledby={heading} data-testid="notes.section" data-org={org}>
      <InfoRow
        info={
          <Info topic={t('records.notes.title')} testId="notes.info">
            {t('records.notes.intro')}
          </Info>
        }
      >
        <h2 id={heading} className={`${CARD_TITLE} flex min-w-0 flex-wrap items-baseline gap-x-2`}>
          {t('records.notes.title')}
          {several && (
            <span className="min-w-0 text-xs font-normal tracking-normal text-gray-500" data-testid="notes.org">
              {directory.orgName ?? t('pulls.deeplink.org.unnamed')}
            </span>
          )}
        </h2>
      </InfoRow>
      {fresh !== null && (
        <p
          role="status"
          className="m-0 flex flex-wrap items-center gap-2 text-sm text-gray-800"
          data-testid="notes.fresh"
        >
          {t('records.notes.fresh')}
          <button type="button" className={BUTTON} onClick={apply} data-testid="notes.fresh.show">
            {t('records.fresh.show')}
          </button>
        </p>
      )}
      {rows.length > 0 && (
        <ul
          aria-labelledby={heading}
          className="m-0 flex min-w-0 list-none flex-col gap-3 p-0"
          data-calm-list=""
          data-testid="notes.list"
        >
          {rows.map((note) => (
            <Note key={note.id} org={org} note={note} text={texts.get(note.id)} />
          ))}
        </ul>
      )}
      {code !== null && (
        <div role="alert" className="flex flex-col gap-2" data-testid="notes.failed" data-code={code}>
          <p className="m-0 text-sm text-red-800">{t('records.notes.failed')}</p>
          {rows.length === 0 && (
            <button
              type="button"
              className={BUTTON}
              onClick={() => setAttempt((value) => value + 1)}
              data-testid="notes.retry"
            >
              {t('records.retry')}
            </button>
          )}
        </div>
      )}
      {(shown.next !== null || shown.notes.length > rows.length) && (
        <button type="button" className={BUTTON} disabled={busy} onClick={() => void more()} data-testid="notes.more">
          {t('records.load_more')}
        </button>
      )}
    </section>
  );
}

/** The beginning of a text: its first line, at most `LEAD` characters. */
function leadOf(text: string): string {
  const line = text.trim().split('\n', 1)[0]!;
  const characters = [...line];
  return characters.length <= LEAD ? line : `${characters.slice(0, LEAD).join('')} …`;
}

/** One note (module comment); `text` undefined while it is read, null when it cannot be opened here. */
function Note({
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
    <li
      className="flex min-w-0 flex-col gap-1 border-t border-gray-200 pt-3"
      data-calm-item=""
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
    </li>
  );
}
