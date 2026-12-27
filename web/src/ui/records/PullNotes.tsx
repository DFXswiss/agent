// The notes of tasks about a pull request on its page (ADR-2925, docs/platform/pull-request-records.md, "The notes of
// tasks"), one card per organization of the user that holds one: what a task found about the pull request - its own or
// another task's -, which it writes to the hub instead of a comment on GitHub. Every organization of the user is asked,
// also one without a task of the pull request; only one that links or names it says that its read failed.
//
// Each note shows its class, the head it refers to, its author's task, when it was written and its text; a long text
// shows its beginning and folds the whole (`NoteFacts.tsx`). The card reads and shows the newest five (calm pages, C2); with
// more, one link with the hub's total leads to the list page of all (`PullNotesAll.tsx`).
// The clear facts come from the Agent API (`core/records/notes.ts`), the texts from the events of the authors'
// workgroups, opened in the browser; a note of a workgroup the reader does not read says that its text cannot be
// opened. A pull request without a note, and one the hub keeps no row of, has no card.
//
// Calm like the records above it: while the page is visible it reads the newest page again every `FRESH_MS` and offers a
// newer note in one line, without moving the page; where nothing is shown yet, a first note appears by itself.
import '../../core/i18n/lazy/records';
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { meOrgs } from '../../core/account/session';
import type { PullRef } from '../../core/pulls/address';
import type { DeepLinkFound } from '../../core/pulls/deeplink';
import { formatNumber } from '../../core/i18n';
import { HubError } from '../../core/net/signedFetch';
import { type NotePage, NOTES_COUNTED, readNotes } from '../../core/records/notes';
import { requestErrorCode } from '../../core/requests/client';
import { CARD_SECTION, CARD_TITLE } from '../calm/Card';
import { Info, InfoRow } from '../calm/Info';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { BUTTON as KIT_BUTTON } from '../screens/members/ActionDialog';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { NoteFacts, notesPath, useNoteTexts } from './NoteFacts';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
/** The notes the card reads and shows. */
export const NOTES_SHOWN = 5;
/** How often a visible page looks for a newer note. */
export const NOTES_FRESH_MS = 30_000;

/** The cards of the user's organizations, those that link or name the pull request first (module comment). */
export function PullNotes({ pull, found }: { readonly pull: PullRef; readonly found: DeepLinkFound }) {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  const { hits, tasks } = found;
  const named = useMemo(() => new Set([...hits, ...tasks].map((item) => item.org)), [hits, tasks]);
  const orgs = useMemo(() => [...new Set([...named, ...meOrgs(profile).map((me) => me.org_id)])], [named, profile]);
  return (
    <>
      {orgs.map((org) => (
        <OrgNotes key={org} org={org} pull={pull} named={named.has(org)} several={orgs.length > 1} />
      ))}
    </>
  );
}

const EMPTY: NotePage = { notes: [], next: null, total: 0 };

/** The newest page; a pull request the hub keeps no row of (or a hub before the route) has no notes. */
const orNone = (caught: unknown): NotePage => {
  if (caught instanceof HubError && caught.code === 'not_found') return EMPTY;
  throw caught;
};

interface OrgNotesProps {
  readonly org: string;
  readonly pull: PullRef;
  /** The organization links or names the pull request: only then a failed read says so. */
  readonly named: boolean;
  readonly several: boolean;
}

function OrgNotes({ org, pull, named, several }: OrgNotesProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const heading = useId();
  const directory = useDirectory(org, true);
  const [shown, setShown] = useState<NotePage>(EMPTY);
  const [fresh, setFresh] = useState<NotePage | null>(null);
  const [code, setCode] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  const newest = useCallback(() => readNotes(app.tasks, org, pull, NOTES_SHOWN).catch(orNone), [app, org, pull]);
  useEffect(() => {
    let live = true;
    newest().then(
      (page) => {
        if (!live) return;
        setShown(page);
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
          if (!live) return;
          setCode(null); // a failed first read is over
          if (id === null || id === top) return;
          if (top === null) setShown(page);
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

  const rows = shown.notes;
  const texts = useNoteTexts(org, pull.repo, rows);
  const apply = () => {
    setShown(fresh!);
    setFresh(null);
  };

  if (rows.length === 0 && (code === null || !named)) return null;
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
            <li key={note.id} className="min-w-0 border-t border-gray-200 pt-3" data-calm-item="">
              <NoteFacts org={org} note={note} text={texts.get(note.id)} />
            </li>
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
      {shown.next !== null && (
        <Link
          className="inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline"
          to={notesPath(pull, org)}
          data-testid="notes.show-all"
          data-total={shown.total ?? ''}
        >
          {shown.total === null
            ? t('records.notes.show-all.more', { count: formatNumber(NOTES_COUNTED, locale) })
            : t('records.notes.show-all', { count: formatNumber(shown.total, locale) })}
        </Link>
      )}
    </section>
  );
}
