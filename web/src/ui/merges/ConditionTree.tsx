// Every condition of the hub's merge of a pull request as a tree of at most three levels (contracts/changes/
// HUB-MERGE-REQUESTS.md, "The tree of the merge conditions"; `core/merges/tree.ts`).
//
// - One answer first: how many points hold and which are missing, with a bar of one segment per point. A segment is a
//   shortcut for a pointer that opens its point; it is hidden from a screen reader, since the row below says the same.
// - One row per entry: the ring and the word of its state, its name and what was found. What is missing stands out, what
//   holds is quiet; the order never changes. A group that does not hold says the finding that holds it.
// - A row opens the next level, or at the lowest one what was asked, what was found, when it was read and where it can be
//   looked at. Levels are nested lists of disclosure buttons, not `role="tree"`, whose items may hold no link; the arrow
//   keys, Home and End move through them as in a tree.
// - The entry opened last stands in the address (`?merge=<keys>`), so a link leads to it.
// - A row whose state changed since the last answer is marked for a moment.
// - What the hub reads again now says so ("Being refreshed") with the time of what is shown, by the flag the hub stored
//   with it. The head then names every point that does not hold as open or being refreshed: which of the two each one is
//   stands in its rows, and no count of them is made here. What it means stands behind the (i) beside the time.
// - The time of the data shown, as the hub stored it, always stands below the answer, so an old state never reads as the
//   one of now. A pull request that is closed or merged says there that this is its last state: nothing reads it again.
// Nothing is judged or computed here beyond picking what is shown.
import { type KeyboardEvent, type ReactNode, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { reasonKey, reasonValues } from '../../core/merges/model';
import {
  changedPlaces,
  type ConditionTree as Tree,
  type Entry,
  type EntryState,
  isDone,
  pathOf,
  statesOf,
  withParents,
} from '../../core/merges/tree';
import { pullUrl } from '../../core/pulls/address';
import { Info } from '../calm/Info';
import { type RingKind, RingMark } from '../calm/ring';
import { TimeLabel } from '../calm/TimeLabel';
import { useQueryParam } from '../calm/useQuery';
import { useI18n } from '../i18n';
import '../../core/i18n/lazy/merge';

/** The key of the opened entry in the address. */
export const ENTRY_KEY = 'merge';
/** How long a changed row stays marked. */
export const MARK_MS = 2000;
/** The names of missing points the head says at most; the others are counted. */
const NAMED = 4;

const RING: Readonly<Record<EntryState, RingKind>> = {
  met: 'ok',
  open: 'bad',
  running: 'work',
  unknown: 'idle',
  not_needed: 'cancel',
};
/** The segments differ in height as well as in colour: what is missing is the taller one. */
const SEGMENT: Readonly<Record<EntryState, string>> = {
  met: 'h-1.5 bg-green-600',
  not_needed: 'h-1.5 bg-green-600',
  open: 'h-3 bg-red-600',
  running: 'h-3 bg-blue-700 motion-safe:animate-pulse',
  unknown: 'h-1.5 bg-gray-400',
};
const WORD: Readonly<Record<EntryState, string>> = {
  met: 'text-gray-600',
  not_needed: 'text-gray-600',
  open: 'font-medium text-red-800',
  running: 'font-medium text-blue-800',
  unknown: 'text-gray-700',
};
const FOCUS =
  'rounded focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-blue-700';
const LINK = 'inline-flex min-h-11 min-w-0 items-center text-blue-800 underline [overflow-wrap:anywhere]';

/** Where the tree is: the links of its entries lead there. */
export interface Place {
  readonly org: string;
  readonly wg: string;
  readonly repo: string;
  readonly number: number;
}

/** What every row reads. */
interface Shared {
  readonly place: Place;
  readonly opened: ReadonlySet<string>;
  readonly changed: ReadonlySet<string>;
  readonly onlyOpen: boolean;
  readonly toggle: (path: string) => void;
}

/** The words of an entry: its name and what was found. */
function useWords() {
  const { t } = useI18n();
  return useMemo(() => {
    const name = (entry: Entry): string => entry.name ?? t(`merge.tree.kind.${entry.kind}`, entry.found.values);
    const found = (entry: Entry): string => {
      const { code, values } = entry.found;
      if (code === 'attempt_failed' || code === 'attempt_waits') {
        const reason = values.reason ?? '';
        return t(`merge.tree.found.${code}`, { reason: t(reasonKey(reason), reasonValues(reason)) });
      }
      return t(`merge.tree.found.${code}`, values);
    };
    /** The first entry below a group that gives it its state, null at the lowest level. A group of checks alike
     *  (`from`) speaks for all of them, and one that is only unknown has no cause: both keep their count. */
    const cause = (entry: Entry): Entry | null =>
      entry.found.code === 'part' && entry.found.values.from === undefined && entry.state !== 'unknown'
        ? (entry.children.find((child) => child.state === entry.state) ?? null)
        : null;
    /** The finding of a row: a group that does not hold says why, with how many of its entries hold; one that holds says
     *  only its count, since its state stands beside it. */
    const short = (entry: Entry): string => {
      if (entry.found.code === 'part' && isDone(entry)) return t('merge.tree.count', entry.found.values);
      let last = cause(entry);
      for (let next = last; next !== null; next = cause(next)) last = next;
      const { done = '', total = '' } = entry.found.values;
      // two counts beside each other would say nothing: the group keeps its own
      return last === null || last.found.code === 'part'
        ? found(entry)
        : t('merge.tree.short', { found: found(last), done, total });
    };
    /** The word of the state. */
    const state = (entry: Entry): string =>
      t(entry.refreshing && entry.state === 'running' ? 'merge.tree.refreshing' : `merge.tree.state.${entry.state}`);
    return { name, found, short, state };
  }, [t]);
}

function Chevron({ open }: { readonly open: boolean }) {
  return (
    <svg
      viewBox="0 0 20 20"
      className={`col-start-4 row-start-1 h-4 w-4 text-gray-600 motion-safe:transition-transform sm:col-start-5 ${open ? 'rotate-90' : ''}`}
      aria-hidden="true"
      focusable="false"
    >
      <path
        d="M7 4l6 6-6 6"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** What stands below a row: it opens and closes with a short movement, and closed nothing of it can be reached. */
function Fold({ id, open, children }: { readonly id: string; readonly open: boolean; readonly children: ReactNode }) {
  return (
    <div
      id={id}
      className={`grid motion-safe:transition-[grid-template-rows,visibility] motion-safe:duration-150 ${
        open ? 'visible grid-rows-[1fr]' : 'invisible grid-rows-[0fr]'
      }`}
      aria-hidden={!open}
      data-fold={open ? 'open' : 'closed'}
    >
      <div className="min-h-0 min-w-0 overflow-hidden">
        {/* the fine line of the level, below the middle of the ring above */}
        <div className="ml-2 min-w-0 border-l border-gray-200 pl-3">{children}</div>
      </div>
    </div>
  );
}

/** Where an entry can be looked at. The pull request itself has no link here: this page leads to it already. */
function Where({ entry, place }: { readonly entry: Entry; readonly place: Place }) {
  const { t } = useI18n();
  const { link } = entry;
  if (link === null || link.kind === 'pull') return null;
  if (link.kind === 'settings')
    return (
      <Link
        className={LINK}
        to={`/o/${encodeURIComponent(place.org)}/w/${encodeURIComponent(place.wg)}/settings`}
        data-testid="merge.condition.link"
      >
        {t('merge.tree.link.settings')}
      </Link>
    );
  if (link.kind === 'review') {
    const show = () => {
      // the record stands on this page
      const record = document.querySelector<HTMLElement>(
        `[data-testid="records.section"][data-org="${place.org}"] [data-testid="records.review"][data-run="${link.run}"]`,
      );
      record?.scrollIntoView?.({ block: 'center' });
      record?.focus({ preventScroll: true });
    };
    return (
      <button type="button" className={`${LINK} text-left`} onClick={show} data-testid="merge.condition.link">
        {t('merge.tree.link.review', { run: String(link.run) })}
      </button>
    );
  }
  const href =
    link.kind === 'run' ? `https://github.com/${place.repo}/runs/${link.id}` : `${pullUrl(place)}/${link.kind}`;
  return (
    <a className={LINK} href={href} target="_blank" rel="noopener noreferrer" data-testid="merge.condition.link">
      {t(`merge.tree.link.${link.kind}`)}
    </a>
  );
}

const TERM = 'text-xs font-medium text-gray-600';

/** The single fact of a lowest entry. */
function Detail({ entry, place }: { readonly entry: Entry; readonly place: Place }) {
  const { t } = useI18n();
  const { found } = useWords();
  return (
    <div className="flex min-w-0 flex-col pb-3 pt-1 text-sm" data-testid="merge.condition.detail">
      <dl className="m-0 grid min-w-0 grid-cols-[auto_minmax(0,1fr)] items-baseline gap-x-4 gap-y-2">
        {entry.kind !== 'more' && (
          <>
            <dt className={TERM}>{t('merge.tree.detail.asked')}</dt>
            <dd className="m-0 min-w-0 text-gray-700" data-testid="merge.condition.asked">
              {t(`merge.tree.asked.${entry.kind}`)}
            </dd>
          </>
        )}
        <dt className={TERM}>{t('merge.tree.detail.found')}</dt>
        <dd className="m-0 min-w-0 text-gray-900 [overflow-wrap:anywhere]" data-testid="merge.condition.found">
          {found(entry)}
        </dd>
        {entry.readAt !== null && (
          <>
            <dt className={TERM}>{t('merge.tree.detail.read')}</dt>
            <dd className="m-0 flex min-w-0 items-center gap-x-1">
              <TimeLabel at={Date.parse(entry.readAt)} testId="merge.condition.read_at" />
              {entry.refreshing && (
                <Info topic={t('merge.tree.refreshing')} testId="merge.condition.refreshing">
                  {t('merge.tree.refreshing.note')}
                </Info>
              )}
            </dd>
          </>
        )}
      </dl>
      <Where entry={entry} place={place} />
    </div>
  );
}

/** One entry with what stands below it. */
function Row({ entry, path, shared }: { readonly entry: Entry; readonly path: string; readonly shared: Shared }) {
  const { name, short, state } = useWords();
  const below = useId();
  const open = shared.opened.has(path);
  const done = isDone(entry);
  const changed = shared.changed.has(path);
  return (
    <li
      className="min-w-0"
      data-testid="merge.condition"
      data-path={path}
      data-condition={entry.kind}
      data-state={entry.state}
      data-changed={changed || undefined}
      data-refreshing={entry.refreshing || undefined}
    >
      <button
        type="button"
        className={`grid min-h-11 w-full min-w-0 grid-cols-[1rem_minmax(0,1fr)_auto_1rem] items-center gap-x-3 py-2 text-left text-sm hover:bg-gray-50 motion-safe:transition-colors motion-safe:duration-150 sm:grid-cols-[1rem_minmax(0,1fr)_minmax(0,1.4fr)_5.5rem_1rem] ${changed ? 'bg-blue-50' : ''} ${FOCUS}`}
        aria-expanded={open}
        aria-controls={below}
        onClick={() => shared.toggle(path)}
        data-tree-row={path}
        data-testid="merge.condition.toggle"
      >
        <span className={entry.state === 'running' ? 'motion-safe:animate-pulse' : undefined}>
          <RingMark kind={RING[entry.state]} />
        </span>
        <span
          className={`min-w-0 [overflow-wrap:anywhere] ${done ? 'text-gray-700' : 'font-medium text-gray-900'}`}
          data-testid="merge.condition.name"
        >
          {name(entry)}
        </span>
        <span
          className={`col-span-2 col-start-2 row-start-2 min-w-0 text-xs [overflow-wrap:anywhere] sm:col-span-1 sm:col-start-3 sm:row-start-1 sm:text-right sm:text-sm ${done ? 'text-gray-600' : 'text-gray-900'}`}
          data-testid="merge.condition.short"
        >
          {short(entry)}
        </span>
        <span
          className={`col-start-3 row-start-1 text-right text-xs sm:col-start-4 sm:text-left ${WORD[entry.state]}`}
          data-testid="merge.met"
        >
          {state(entry)}
        </span>
        <Chevron open={open} />
      </button>
      <Fold id={below} open={open}>
        {entry.children.length > 0 ? (
          <Level entries={entry.children} above={path} label={name(entry)} shared={shared} />
        ) : (
          <Detail entry={entry} place={shared.place} />
        )}
      </Fold>
    </li>
  );
}

/** The entries of one level (at most ten). */
function Level({
  entries,
  above,
  label,
  shared,
}: {
  readonly entries: readonly Entry[];
  readonly above: string;
  readonly label: string;
  readonly shared: Shared;
}) {
  const shown = shared.onlyOpen ? entries.filter((entry) => !isDone(entry)) : entries;
  return (
    <ul className="m-0 min-w-0 list-none p-0" aria-label={label}>
      {shown.map((entry) => {
        const path = pathOf(above, entry);
        return <Row key={path} entry={entry} path={path} shared={shared} />;
      })}
    </ul>
  );
}

/** The rows that can be reached: none below a closed one. */
const rowsOf = (root: HTMLElement): HTMLButtonElement[] =>
  [...root.querySelectorAll<HTMLButtonElement>('button[data-tree-row]')].filter(
    (row) => row.closest('[data-fold="closed"]') === null,
  );

/** The places whose state changed with the newest answer, for a moment. */
function useChanged(tree: Tree): ReadonlySet<string> {
  const states = useMemo(() => statesOf(tree), [tree]);
  const [known, setKnown] = useState(states);
  const [changed, setChanged] = useState<ReadonlySet<string>>(() => new Set());
  if (known !== states) {
    setKnown(states);
    setChanged(changedPlaces(known, states));
  }
  useEffect(() => {
    if (changed.size === 0) return undefined;
    const timer = window.setTimeout(() => setChanged(new Set()), MARK_MS);
    return () => window.clearTimeout(timer);
  }, [changed]);
  return changed;
}

/** The tree of `tree` (module comment), with the card's quiet line of state `line` below its answer. */
export function ConditionTree({
  tree,
  place,
  line = null,
}: {
  readonly tree: Tree;
  readonly place: Place;
  readonly line?: ReactNode;
}) {
  const { t } = useI18n();
  const { name, state } = useWords();
  const root = useRef<HTMLDivElement>(null);
  const [address, setAddress] = useQueryParam(ENTRY_KEY);
  const [followed, setFollowed] = useState(address);
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set(withParents(address)));
  const [onlyOpen, setOnlyOpen] = useState(false);
  const changed = useChanged(tree);
  // an address that changed elsewhere (a link, "back") opens its entry; the others stay as they are
  if (followed !== address) {
    setFollowed(address);
    setOpened(new Set([...opened, ...withParents(address)]));
  }

  const rowAt = (path: string) => rowsOf(root.current!).find((row) => row.dataset.treeRow === path);
  // the entry a link leads to is brought into view once
  const [linked] = useState(address);
  useEffect(() => {
    if (linked === '') return;
    const row = [...root.current!.querySelectorAll<HTMLElement>('[data-tree-row]')].find(
      (item) => item.dataset.treeRow === linked,
    );
    row?.scrollIntoView?.({ block: 'center' });
  }, [linked]);

  const show = (path: string) => {
    setOpened(new Set([...opened, ...withParents(path)]));
    setFollowed(path);
    setAddress(path);
  };
  const hide = (path: string) => {
    // what was open below stays closed when the entry is opened again
    setOpened(new Set([...opened].filter((item) => item !== path && !item.startsWith(`${path}.`))));
    const above = path.split('.').slice(0, -1).join('.');
    setFollowed(above);
    setAddress(above === '' ? null : above);
  };
  const toggle = (path: string) => (opened.has(path) ? hide(path) : show(path));

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const row = (event.target as HTMLElement).closest<HTMLButtonElement>('button[data-tree-row]');
    if (row === null || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const rows = rowsOf(event.currentTarget);
    const at = rows.indexOf(row);
    const path = row.dataset.treeRow!;
    const open = opened.has(path);
    const above = path.split('.').slice(0, -1).join('.');
    let next: HTMLButtonElement | undefined;
    if (event.key === 'ArrowDown') next = rows[at + 1];
    else if (event.key === 'ArrowUp') next = rows[at - 1];
    else if (event.key === 'Home') next = rows[0];
    else if (event.key === 'End') next = rows[rows.length - 1];
    else if (event.key === 'ArrowRight') {
      if (!open) show(path);
      else if (rows[at + 1]?.dataset.treeRow!.startsWith(`${path}.`)) next = rows[at + 1];
    } else if (event.key === 'ArrowLeft') {
      if (open) hide(path);
      else if (above !== '') next = rowAt(above);
    } else return;
    event.preventDefault();
    next?.focus();
  };

  const missing = tree.points.filter((point) => !isDone(point)).map(name);
  const total = String(tree.points.length);
  const named = missing.slice(0, NAMED).join(', ');
  const names =
    missing.length > NAMED ? t('merge.tree.head.more', { names: named, count: String(missing.length - NAMED) }) : named;
  const shared: Shared = { place, opened, changed, onlyOpen, toggle };
  const unmet = tree.outdated ? 'merge.tree.head.refreshing' : 'merge.tree.head.missing';
  const current = tree.outdated ? 'merge.tree.outdated' : 'merge.tree.facts';
  const shownIs = tree.ended ? 'merge.tree.final' : current;
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="merge.conditions" data-judged={tree.judged}>
      <p
        className="m-0 min-w-0 text-base font-semibold text-gray-900 [overflow-wrap:anywhere]"
        role="status"
        data-testid="merge.conditions.head"
      >
        {missing.length === 0
          ? t('merge.tree.head.all', { total })
          : t(unmet, { done: String(tree.done), total, names })}
      </p>
      <div className="flex min-w-0 gap-1" aria-hidden="true" data-testid="merge.conditions.bar">
        {tree.points.map((point) => (
          <span
            key={point.key}
            className="flex min-h-6 min-w-0 flex-1 cursor-pointer items-center"
            title={`${name(point)}: ${state(point)}`}
            onClick={() => {
              show(point.key);
              rowAt(point.key)?.focus();
            }}
            data-testid="merge.conditions.segment"
            data-state={point.state}
          >
            <span
              className={`w-full rounded-full motion-safe:transition-colors motion-safe:duration-150 ${SEGMENT[point.state]}`}
            />
          </span>
        ))}
      </div>
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-4">
        <div className="flex min-w-0 flex-1 basis-60 flex-col gap-1 text-sm text-gray-600">
          {line}
          {!tree.read && (
            <p className="m-0" data-testid="merge.conditions.unjudged">
              {t('merge.tree.unjudged')}
            </p>
          )}
          {tree.factsAt !== null && (
            <p className="m-0" data-testid="merge.conditions.facts">
              {t(shownIs)} <TimeLabel at={Date.parse(tree.factsAt)} testId="merge.conditions.facts_at" />
            </p>
          )}
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={onlyOpen}
          className={`inline-flex min-h-11 shrink-0 items-center gap-2 text-sm text-gray-700 ${FOCUS}`}
          onClick={() => setOnlyOpen(!onlyOpen)}
          data-testid="merge.conditions.only_open"
        >
          {t('merge.tree.only_open')}
          <span
            className={`flex h-5 w-9 items-center rounded-full p-0.5 motion-safe:transition-colors motion-safe:duration-150 ${onlyOpen ? 'justify-end bg-blue-700' : 'justify-start bg-gray-400'}`}
            aria-hidden="true"
          >
            <span className="h-4 w-4 rounded-full bg-white" />
          </span>
        </button>
      </div>
      <div ref={root} onKeyDown={onKeyDown} className="min-w-0 border-t border-gray-200 pt-1">
        {onlyOpen && missing.length === 0 ? (
          <p className="m-0 py-2 text-sm text-gray-600" data-testid="merge.conditions.none_open">
            {t('merge.tree.none_open')}
          </p>
        ) : (
          <Level entries={tree.points} above="" label={t('merge.conditions')} shared={shared} />
        )}
      </div>
    </div>
  );
}
