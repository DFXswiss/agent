// The search and "Create" of the header (ADR-906 section 10, "Top bar"; work package WM-18), loaded on first use by the
// header item `shell/header/work.tsx` while the hub has work management on.
//
// **The search** (`core/work/search.ts`) is a combobox: what the person types is a key, a number or a title. A key is
// resolved through the hub (`useKeyLookup` of the task page, WM-08) and a number through the hub's query on the
// workgroups the reader reads; the task found is the one option, Enter or a click opens it. A title - and a key or a
// number that names no task the reader reads, said with the same words for both (invariant 2) - offers the title search
// of the task overview (06-web.md section 5.1a), the one place that searches titles: the header search jumps, the
// overview's search filters its list, and both stay (REVIEW.md, "Use what already exists"). The listbox follows the
// field; the arrow keys move between the options, Escape closes it, the field keeps the focus, and the state of a search
// is said by a polite live region once the typing rests. Below `sm` the header shows the search as an icon button that
// opens the same field in the one dialog (`Sheet`).
//
// **A query** of the query language (work package WM-11b; ADR-906 sections 6 and 10, "a search, which takes a key, a
// title or a query") is parsed and resolved here with the names of the organization, as the query field of the task
// overview does (`useQuery` of WM-11a, the same reads, each once): a query the resolver takes offers "Find the tasks of
// this query", which leads it to that query field with the text in the fragment (`#query=`, never sent to the hub); a
// refused query is said with the character or the field it concerns, the field is marked invalid, the refusal is
// announced, and it offers only the title search of the same text - it is never led to the overview. A text the parser
// takes without an operator or a keyword in capitals (`urgency is empty`) may as well be a title: its title search stays
// the first option, as before WM-11b, the query is the second one when the resolver takes it, and it is never said as
// refused. The names are read only while the text is a query the parser takes (`QueryResolver`): the field at rest, a
// title, a key and a number read none of them. The header search evaluates no query itself: the overview is the one
// place that applies one (its hub part with the reader's zone).
//
// **"Create"** opens the one capture form in the dialog (`CreateDialog.tsx`), preset from where the
// person is (`core/work/capture.ts`); the button keeps a capture whose answer was lost while the dialog is closed.
import { type KeyboardEvent, useCallback, useEffect, useId, useRef, useState } from 'react';
import { type CaptureDraft, type CaptureSettled, draftTask } from '../screens/tasks/CaptureForm';
import { useNavigate } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import type { TaskRow } from '../../core/store/slices/tasks';
import { sendErrorCode } from '../../core/tasks/send';
import { orgScope } from '../../core/work/names';
import {
  classifySearch,
  findByNumber,
  heldByNumber,
  optionsForm,
  overviewQueryPath,
  overviewSearchPath,
  SEARCH_MAX,
} from '../../core/work/search';
import { isProblem, type QueryProblem } from '../../core/query/search';
import { orgEntry } from '../../core/store/slices/orgs';
import { PROFILE_KINDS } from '../../core/tasks/directory';
import { loadFieldDefs } from '../../core/tasks/fields';
import { loadLabels } from '../../core/tasks/labels';
import { pullOnce } from '../../core/tasks/pull';
import { loadTopics } from '../../core/tasks/tickets';
import { loadResolutionNames, loadWorkNames } from '../../core/work/names';
import { LiveRegion } from '../a11y/LiveRegion';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { Sheet } from '../responsive/Sheet';
import { useKeyLookup } from '../screens/task/work/useKeyLookup';
import { useProblemText } from '../screens/tasks/QueryBar';
import { useOrgView } from '../screens/tasks/hooks';
import { useQuery } from '../screens/tasks/useQuery';
import { HEADER_ICON_BUTTON, ShellIcon } from '../shell/icons';
import { useAppEnv } from '../shell/context';
import { useWorkNames } from './hooks';
import { taskWords } from '../../core/work/label';
import '../../core/i18n/lazy/worknav';

import CreateDialog from './CreateDialog';

/** How long the typing rests before a number is looked up and a search's state is said. */
export const SEARCH_REST_MS = 250;

/** A number's lookup: the task found (null: none the reader reads), the failure, or `unavailable` for a reader
 *  without the organization's scope whose rows hold no such task. */
type Numbered = { readonly number: number } & (
  | { readonly status: 'found'; readonly task: string | null }
  | { readonly status: 'error'; readonly code: string }
  | { readonly status: 'unavailable' }
);

/** The task with the number `number` (null for no number): the store's row, else the hub's answer (two requests at
 *  most, `findByNumber`). The hub's count of the numbers is a route of the organization's members: a reader without
 *  the organization's scope - a support person of a released workgroup (invariant 16) - asks it nothing and finds a
 *  number only among the rows already read; else the lookup is `unavailable`, said calmly with the title search. */
function useNumberLookup(org: string, number: number | null): Numbered | null {
  const { app } = useAppEnv();
  const scope = useStore(orgScope(org), app.store);
  const [found, setFound] = useState<Numbered | null>(null);
  useEffect(() => {
    if (number === null || scope === 'unknown') return;
    const held = heldByNumber(app.store.getState(), org, number);
    let live = true;
    const timer = setTimeout(() => {
      if (held === null && scope === 'none') {
        setFound({ number, status: 'unavailable' });
        return;
      }
      (held !== null ? Promise.resolve(held.task_id) : findByNumber(app.tasks, org, number)).then(
        (task) => live && setFound({ number, status: 'found', task }),
        // a failed read is said as a failure, never as "no task"
        (failure: unknown) => live && setFound({ number, status: 'error', code: sendErrorCode(failure) }),
      );
    }, SEARCH_REST_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [app, org, number, scope]);
  return number !== null && found?.number === number ? found : null;
}

/** Whether the names a query is resolved with are read (`read`), still being read, could not be read (`failed`), or
 *  are read while the organization's log is not verified yet (`unverified`). */
type NamesRead = 'reading' | 'read' | 'failed' | 'unverified';

/**
 * Whether the sealed names of `org` that a query reads are read: the same reads as the query field of the task
 * overview starts (`useQuery`), each shared with it (`pullOnce`, `loadKindToStart`), and the verified log of the
 * organization, which names its people. A query resolved before then would be refused for a name not read yet. A log
 * the browser refused (`blocked`) is never verified: the names count as not read, so the search ends with the title
 * search instead of waiting for good. A log not verified yet once the reads ended (a failed read of the log is tried
 * again with a pause, `log-verify`) ends the wait as well (`unverified`), until the log is verified.
 */
function useNamesRead(org: string): NamesRead {
  const { app } = useAppEnv();
  const { state } = useOrgView(org);
  const blocked = useStore((store) => orgEntry(store.orgs, org).blocked !== null, app.store);
  const [read, setRead] = useState<{ readonly org: string; readonly result: NamesRead } | null>(null);
  useEffect(() => {
    let live = true;
    const reads = [loadTopics, loadLabels, loadFieldDefs, loadWorkNames, loadResolutionNames].map((load) =>
      load(app.tasks, org),
    );
    reads.push(pullOnce(app.tasks, org, org, { kinds: PROFILE_KINDS }));
    void Promise.allSettled(reads).then((results) => {
      if (live) setRead({ org, result: results.every((one) => one.status === 'fulfilled') ? 'read' : 'failed' });
    });
    return () => {
      live = false;
    };
  }, [app, org]);
  if (state === null && blocked) return 'failed';
  if (read === null || read.org !== org) return 'reading';
  return read.result === 'read' && state === null ? 'unverified' : read.result;
}

/** How far a query of the header search is resolved: for `text` of `org`, whether its names are read, whether the keys
 *  it writes are still being resolved, and the resolver's refusal. */
interface Resolution {
  readonly org: string;
  readonly text: string;
  readonly namesRead: NamesRead;
  readonly pending: boolean;
  readonly problem: QueryProblem | null;
}

/**
 * Resolves the query `text` with the names of `org` as the query field of the task overview does (`useQuery`), and
 * hands its state to `onResolved`. The search mounts it only while its text is a query the parser took, so the reads
 * of the names - the organization's profiles among them - start for a query and never for a field at rest, a title, a
 * key or a number; for a text the parser took without a mark they start as well, since only they tell whether the
 * query is offered beside its title search.
 */
function QueryResolver({
  org,
  text,
  onResolved,
}: {
  readonly org: string;
  readonly text: string;
  readonly onResolved: (resolution: Resolution) => void;
}) {
  const { app } = useAppEnv();
  const userId = useStore((state) => state.me.userId, app.store);
  const namesRead = useNamesRead(org);
  const query = useQuery(org, text, userId, namesRead === 'read');
  useEffect(() => {
    onResolved({ org, text, namesRead, pending: query.pending, problem: query.problem });
  }, [onResolved, org, text, namesRead, query.pending, query.problem]);
  return null;
}

/** One option of the listbox. */
interface SearchOption {
  readonly id: string;
  readonly label: string;
  readonly go: () => void;
}

/** The search field with its listbox (module comment); `onDone` after it led somewhere (the dialog closes). In the
 *  dialog the field takes the focus from the dialog (`Sheet`), which gives it back to its opener when it closes - a
 *  field focused by itself would be taken for the opener, and the focus would fall to the body after a jump. */
export function SearchBox({ org, onDone }: { readonly org: string; readonly onDone?: () => void }) {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const navigate = useNavigate();
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState('');
  const [expanded, setExpanded] = useState(false);
  const [active, setActive] = useState(0);
  const names = useWorkNames(org);
  const kind = classifySearch(text, names !== null);
  const lookup = useKeyLookup(org, kind.kind === 'key' ? text : '');
  const numbered = useNumberLookup(org, kind.kind === 'number' ? kind.number : null);
  const numberRow = useStore(
    (state): TaskRow | null =>
      numbered?.status === 'found' && numbered.task !== null ? (state.tasks.tasks[numbered.task] ?? null) : null,
    app.store,
  );
  // a query the parser took is resolved with the organization's names once they are read (module comment), by
  // `QueryResolver`, which is mounted only then; its state counts only for the text and the organization it resolved
  const parsedQuery = kind.kind === 'query' && !isProblem(kind.parsed);
  const [resolution, setResolution] = useState<Resolution | null>(null);
  const resolved =
    kind.kind === 'query' && resolution?.org === org && resolution.text === kind.text ? resolution : null;
  const namesRead: NamesRead = resolved?.namesRead ?? 'reading';
  const query = { pending: resolved?.pending ?? false, problem: resolved?.problem ?? null };
  // a text the parser took without an operator or a keyword in capitals may as well be a title (`marked` of
  // `classifySearch`): its title search stays the first option, the query is only offered beside it, and it is never
  // said as a refused query - a text the resolver refuses is simply a title
  const unmarked = kind.kind === 'query' && !kind.marked;
  const parseProblem = kind.kind === 'query' && isProblem(kind.parsed) ? kind.parsed : null;
  const queryProblem = parseProblem ?? (parsedQuery && !unmarked && namesRead === 'read' ? query.problem : null);
  const problemText = useProblemText(queryProblem);
  const queryWaits = parsedQuery && (namesRead === 'reading' || (namesRead === 'read' && query.pending));
  const queryReady = parsedQuery && namesRead === 'read' && !query.pending && query.problem === null;
  // names that could not be read, or a log not verified yet, end the wait of a marked query with its title search
  const queryUnread = parsedQuery && !unmarked && (namesRead === 'failed' || namesRead === 'unverified');
  const foundRow: TaskRow | null =
    kind.kind === 'key' && lookup.status === 'found' ? lookup.row : kind.kind === 'number' ? numberRow : null;
  const foundWords = useStore(
    (state) => (foundRow === null ? '' : taskWords(state, foundRow, t('worknav.search.untitled'))),
    app.store,
  );
  const finish = (to: string) => {
    setText('');
    setExpanded(false);
    setActive(0);
    navigate(to);
    onDone?.();
  };
  // an unmarked text offers its title search at once: its status counts that option while the query is resolved beside
  // it, so the status and the live region match the options shown
  const searching =
    (kind.kind === 'key' && lookup.status === 'resolving') ||
    (kind.kind === 'number' && numbered === null) ||
    (queryWaits && !unmarked);
  const missed =
    (kind.kind === 'key' && lookup.status === 'missed') ||
    (kind.kind === 'number' && numbered?.status === 'found' && numbered.task === null) ||
    (kind.kind === 'number' && numbered?.status === 'unavailable');
  const options: SearchOption[] = [];
  if (foundRow !== null) {
    options.push({
      id: `${id}-task`,
      label: t('worknav.search.open', { task: foundWords }),
      go: () => finish(`/o/${encodeURIComponent(foundRow.org_id)}/t/${encodeURIComponent(foundRow.task_id)}`),
    });
  }
  const typed = text.trim().slice(0, SEARCH_MAX);
  const queryOption: SearchOption = {
    id: `${id}-query`,
    label: t('worknav.search.query'),
    go: () => finish(overviewQueryPath(org, typed)),
  };
  // a marked query the resolver takes comes first: the person wrote a query
  if (queryReady && !unmarked) options.push(queryOption);
  // a text that is no query here may be a title: a refused query offers the title search of the same text, never the
  // query; an unmarked text keeps it first, so Enter searches the titles as for any title
  if (kind.kind === 'title' || missed || problemText !== null || queryUnread || unmarked) {
    options.push({
      id: `${id}-titles`,
      label: t('worknav.search.titles', { text: typed }),
      go: () => finish(overviewSearchPath(org, typed)),
    });
  }
  if (queryReady && unmarked) options.push(queryOption);
  // no option in words of its own, else the count in the plural form of the language
  const counted = t(`worknav.search.options.${optionsForm(options.length, locale)}`, {
    count: formatNumber(options.length, locale),
  });
  const status =
    kind.kind === 'empty'
      ? ''
      : searching
        ? t('worknav.search.searching')
        : problemText !== null
          ? // the refusal first, then what the person can do instead: the title search of the same text
            `${t('worknav.search.query-refused', { problem: problemText })} ${counted}`
          : queryUnread
            ? `${t(namesRead === 'unverified' ? 'worknav.search.query-unverified' : 'worknav.search.query-unread')} ${counted}`
            : kind.kind === 'key' && lookup.status === 'missed'
              ? t(`work.key.${lookup.reason}`, { key: lookup.key })
              : kind.kind === 'number' && numbered?.status === 'error'
                ? t('worknav.search.failed', { reason: error(numbered.code).title })
                : kind.kind === 'number' && numbered?.status === 'unavailable'
                  ? t('worknav.search.number-unavailable')
                  : kind.kind === 'number' && missed
                    ? t('worknav.search.no-number', { number: kind.number })
                    : foundRow !== null && kind.kind === 'key' && lookup.status === 'found' && lookup.former
                      ? t('worknav.search.former', { key: lookup.key })
                      : counted;
  const [said, setSaid] = useState('');
  useEffect(() => {
    if (searching) return;
    const timer = setTimeout(() => setSaid(status), SEARCH_REST_MS);
    return () => clearTimeout(timer);
  }, [status, searching]);
  const shownActive = Math.min(active, Math.max(options.length - 1, 0));
  const open = expanded && kind.kind !== 'empty';
  const onKey = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      setExpanded(true);
      if (options.length > 0) {
        const step = event.key === 'ArrowDown' ? 1 : options.length - 1;
        setActive((shownActive + step) % options.length);
      }
    } else if (event.key === 'Enter') {
      event.preventDefault();
      options[shownActive]?.go();
    } else if (event.key === 'Escape' && open) {
      // the listbox closes first; the dialog of a phone closes on the next Escape
      event.preventDefault();
      event.stopPropagation();
      setExpanded(false);
    }
  };
  return (
    <div className="relative min-w-0" data-testid="work.search">
      <label htmlFor={`${id}-field`} className="sr-only">
        {t('worknav.search.label')}
      </label>
      <input
        ref={input}
        id={`${id}-field`}
        type="search"
        role="combobox"
        className="min-h-11 w-full min-w-0 rounded border border-theme-border-strong bg-theme-surface px-2 text-sm text-theme-text sm:w-48 lg:w-full"
        value={text}
        maxLength={SEARCH_MAX}
        placeholder={t('worknav.search.placeholder')}
        autoComplete="off"
        spellCheck={false}
        aria-expanded={open}
        aria-controls={`${id}-list`}
        aria-autocomplete="list"
        aria-describedby={`${id}-status`}
        aria-invalid={problemText !== null}
        {...(open && options.length > 0 && { 'aria-activedescendant': options[shownActive]!.id })}
        onChange={(event) => {
          setText(event.target.value);
          setExpanded(true);
          setActive(0);
        }}
        onFocus={() => setExpanded(true)}
        onBlur={() => setExpanded(false)}
        onKeyDown={onKey}
        data-testid="work.search.field"
      />
      <div
        className={
          open
            ? 'z-30 mt-1 flex w-full min-w-0 flex-col gap-1 rounded border border-theme-border bg-theme-surface p-2 sm:absolute sm:right-0 sm:w-80'
            : 'hidden'
        }
        data-testid="work.search.popup"
      >
        <ul id={`${id}-list`} role="listbox" aria-label={t('worknav.search.results')} className="flex flex-col gap-1">
          {options.map((option, index) => (
            <li
              key={option.id}
              id={option.id}
              role="option"
              aria-selected={index === shownActive}
              className="flex min-h-11 cursor-pointer items-center rounded px-2 text-sm text-theme-text [overflow-wrap:anywhere] aria-selected:bg-theme-accent-surface aria-selected:text-theme-accent-text"
              // the field keeps the focus: a press on an option does not blur it before the option acts
              onMouseDown={(event) => event.preventDefault()}
              onClick={option.go}
              data-testid="work.search.option"
            >
              {option.label}
            </li>
          ))}
        </ul>
        <p id={`${id}-status`} className="text-xs text-theme-text-muted" data-testid="work.search.status">
          {status}
        </p>
      </div>
      <LiveRegion text={said} testId="work.search.live" />
      {kind.kind === 'query' && parsedQuery && <QueryResolver org={org} text={kind.text} onResolved={setResolution} />}
    </div>
  );
}

/** The header's search below `sm`: an icon button that opens the field in the dialog. */
function SearchButton({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={`${HEADER_ICON_BUTTON} sm:hidden`}
        aria-label={t('worknav.search.label')}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        data-testid="work.search.open"
      >
        <ShellIcon id="search" />
      </button>
      {open && (
        <Sheet
          title={t('worknav.search.label')}
          testId="work.search.dialog"
          onClose={() => setOpen(false)}
          dismiss={t('worknav.close')}
        >
          <SearchBox org={org} onDone={() => setOpen(false)} />
        </Sheet>
      )}
    </>
  );
}

/** What "Create" keeps per organization: the draft of the last capture and how it ended when its own step let it go. */
export type KeptCaptures = Readonly<
  Record<string, { readonly draft: CaptureDraft | null; readonly settled: CaptureSettled | null }>
>;

/** The organization's kept capture after a hand-over (`CaptureForm.tsx`, `onKeep`): a step of a request (`from`, its
 *  task ID) is taken only while the organization's draft is still of that request, so a submit still running never
 *  writes into a draft that a newer form or "Start a new task" owns; a hand-over without `from` (a request that goes,
 *  the mounted form's state, the dialog's own choice) always replaces it. */
export function keepCapture(
  all: KeptCaptures,
  org: string,
  draft: CaptureDraft | null,
  settled?: CaptureSettled,
  from?: string,
): KeptCaptures {
  const now = all[org]?.draft ?? null;
  if (from !== undefined && (now === null || draftTask(now) !== from)) return all;
  return { ...all, [org]: { draft, settled: settled ?? null } };
}

/** "Create": the prominent button of the header, which opens the dialog with the capture form. */
function CreateButton({ org }: { readonly org: string }) {
  const { t } = useI18n();
  // whether the dialog is open: going to another organization closes it, and coming back opens nothing by itself
  const [open, setOpen] = useState(false);
  const [openedIn, setOpenedIn] = useState(org);
  if (openedIn !== org) {
    setOpenedIn(org);
    setOpen(false);
  }
  // the captures whose answer was lost, by organization, kept here while the dialog is closed (`CreateDialog.tsx`): the
  // capture of one organization is never offered in another, and a visit to another one drops none. The form hands a
  // request over when it goes, so a dialog closed by another organization while the request is on its way leaves it
  // here; its outcome reaches this place later (`onKeep` of `CaptureForm.tsx`). A sign-out ends the header and with it
  // every kept capture: an outcome that arrives after that changes nothing. A step of a request (`from`) is taken only
  // while the organization's draft is still of that request: a submit still running never writes into a draft that a
  // newer form or "Start a new task" owns. With each draft, how the last capture ended when its own step let it go: an
  // open dialog that waited for it says so.
  const [kept, setKept] = useState<KeptCaptures>({});
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const keep = useCallback(
    (draft: CaptureDraft | null, settled?: CaptureSettled, from?: string) => {
      if (alive.current) setKept((all) => keepCapture(all, org, draft, settled, from));
    },
    [org],
  );
  return (
    <>
      <button
        type="button"
        className="flex min-h-11 min-w-11 shrink-0 items-center justify-center gap-2 rounded bg-blue-700 px-2 text-sm font-semibold text-white hover:bg-blue-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-theme-focus sm:px-4"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        data-testid="work.create"
      >
        {/* hovered darker, never lighter: the white label keeps at least 4.5:1 (blue-700 has 4.55:1, an opacity of 90 %
            fell below it while the pointer stayed on the button) */}
        <ShellIcon id="plus" className="h-4 w-4" />
        {/* the name of the button at every width; visible from `sm`, below it the icon alone */}
        <span className="max-sm:sr-only">{t('worknav.create')}</span>
      </button>
      {open && (
        <CreateDialog
          org={org}
          onClose={() => setOpen(false)}
          draft={kept[org]?.draft ?? null}
          settled={kept[org]?.settled ?? null}
          onKeep={keep}
        />
      )}
    </>
  );
}

export default function HeaderWork({ org }: { readonly org: string }) {
  return (
    // from `lg` the search is 256 px wide and gives up width down to 160 px where the bar needs it for the control of
    // the open page (ADR-4707); everything else here has a fixed width, so the box never gets narrower than its
    // controls
    <div className="flex min-w-min items-center gap-2 max-lg:shrink-0" data-testid="work.header">
      <div className="max-sm:hidden lg:grid lg:grid-cols-[minmax(10rem,16rem)]">
        <SearchBox org={org} />
      </div>
      <SearchButton org={org} />
      <CreateButton org={org} />
    </div>
  );
}
