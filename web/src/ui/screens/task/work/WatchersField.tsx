// The watchers of a task in the detail column (ADR-906 sections 9 and 10; work package WM-17).
//
// - **Watch / Stop watching**: a button whose label names what it does by the hub's `watching` of the per-reader object,
//   never the click; a label that changes carries no `aria-pressed`, as the base's "Pin" / "Unpin" does (a pressed
//   state beside it would say the opposite of the label). While the hub has not answered the button keeps its state with the pending mark; then the reader is
//   read again and shows the hub's answer; a refusal is said in words and the button keeps the focus. Only a member who
//   reads the task's workgroup watches (a support person reads without being a member: no button, invariant 16).
// - **Who watches**: the hub's count (`total`) and the first `WATCHERS_SHOWN` people of its list, each named by the
//   verified directory; "Show all {n} watchers" leads to the full list (`WatchersScreen.tsx`, calm pages C3/C4). A
//   failed read is said as a failure with "Read again", never as "nobody".
// - **Add a watcher** (a writer): the button "Add a watcher" opens, on request, the shared searchable picker of a person
//   (`PersonPicker` of the merge views on `lists/Picker.tsx`: at most ten rows shown, a search beyond) among the people
//   who read the task's workgroup (`nameable`) - the landing view lists nobody to choose (calm pages C3/C6). The person
//   is added with its own button, so the arrow keys never write; the hub judges again. Escape and "Cancel" close the
//   picker with the focus back on its opener; after an addition the picker closes, the opener takes the focus and the
//   addition is announced; a refusal keeps the picker open with the focus in it.
import { type KeyboardEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { staleReaders } from '../../../../core/store/slices/readers';
import { sendErrorCode } from '../../../../core/tasks/send';
import { pageRefusal } from '../../../../core/work/transitions';
import {
  addWatcher,
  byName,
  loadWatchers,
  nameable,
  setWatching,
  type WatcherPage,
  WATCHERS_SHOWN,
} from '../../../../core/work/watchers';
import { useFocusAfter } from '../../../a11y/focusAfter';
import { LiveRegion } from '../../../a11y/LiveRegion';
import { useI18n } from '../../../i18n';
import { PersonPicker } from '../../../merges/parts';
import { personName } from '../../../names/names';
import { useAppEnv } from '../../../shell/context';
import { Avatar } from '../../../work/Avatar';
import { PendingMark, RefusalBox } from '../../../work/DragDrop';
import { useReader } from '../../../work/hooks';
import { useOrgView } from '../../tasks/hooks';
import type { DetailSectionProps } from './DetailColumn';
import { DetailItem, refusedText, useSaid, useTaskWords } from './parts';
import '../../../../core/i18n/lazy/watching';

/** The refusals of a watch and of an added watcher in their own words: the hub's bound of open watches of a task
 *  (`quota_exceeded`, `agent_hub/watchers/store.py`). */
const WATCHERS_OWN = { quota: 'watching.refused.quota' } as const;

type Read = { readonly status: 'loading' } | { readonly status: 'error'; readonly code: string } | WatcherPage;

/** The first page of the watchers, read again when `round` changes (after an own change of the list). */
export function useWatcherList(task: string, round: number, limit: number) {
  const { app } = useAppEnv();
  const [read, setRead] = useState<Read>({ status: 'loading' });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    loadWatchers(app.tasks, task, null, limit).then(
      (page) => live && setRead(page),
      (failure: unknown) => live && setRead({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, task, round, attempt, limit]);
  const again = useCallback(() => {
    setRead({ status: 'loading' });
    setAttempt((was) => was + 1);
  }, []);
  return { read, again };
}

export function WatchersSection({ row, writer, directory }: DetailSectionProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reader = useReader(row.task_id);
  const { state, userId } = useOrgView(row.org_id);
  const task = useTaskWords(row);
  // a member who reads the workgroup watches; a support person reads without being a member
  const member = state !== null && userId !== null && state.member(userId) !== null;
  const reads = member && state!.wgAccess(userId!, row.wg_id) !== null;
  const [round, setRound] = useState(0);
  const { read, again } = useWatcherList(row.task_id, round, WATCHERS_SHOWN);
  const [pending, setPending] = useState(false);
  const [refused, setRefused] = useState<{ readonly reason: string; readonly text: string } | null>(null);
  const [said, say] = useSaid();
  const button = useRef<HTMLButtonElement>(null);
  const section = useRef<HTMLDivElement>(null);
  // the hub's last known state: whenever the reader is stale - a `task` frame of anybody's change, the person's own
  // change - the button keeps it, its place and the focus, marked pending, until the reader is read again (a stale
  // reader is loading, never shown as the value read before)
  const [known, setKnown] = useState<boolean | undefined>(undefined);
  const fresh = reader.status === 'ready' ? reader.reader.watching : undefined;
  if (fresh !== undefined && fresh !== known) setKnown(fresh);
  const watching = fresh ?? known;
  const reading = fresh === undefined && known !== undefined;
  const busy = pending || reading;

  const toggle = async () => {
    if (busy || watching === undefined) return;
    const on = !watching;
    setRefused(null);
    setPending(true);
    say(t('watching.pending'));
    try {
      await setWatching(app.tasks, row.task_id, on);
      // the button shows the hub's answer, and the reader is read again: stale first, so no render takes the reader of
      // before for the hub's state
      staleReaders(app.store, [row.task_id]);
      setKnown(on);
      setRound((was) => was + 1);
      say(t(on ? 'watching.watched' : 'watching.unwatched', { task }));
    } catch (failure) {
      // the hub's bound of open watches is said as such, never in the children's words
      const text = refusedText(t, pageRefusal(failure), task, '', 'field', WATCHERS_OWN);
      setRefused({ reason: pageRefusal(failure).reason, text });
      say(text);
    } finally {
      setPending(false);
      button.current?.focus();
    }
  };

  return (
    <DetailItem label={t('watching.label')} testId="task.watchers" wide focusRef={section}>
      <div className="flex min-w-0 flex-col gap-2">
        {reads && watching !== undefined && (
          <span className="flex flex-wrap items-center gap-2">
            <button
              ref={button}
              type="button"
              aria-disabled={busy || undefined}
              className="inline-flex min-h-11 items-center rounded-lg border border-theme-border px-4 text-sm font-medium text-theme-text hover:bg-theme-surface-muted focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-8"
              onClick={() => void toggle()}
              data-testid="task.watchers.toggle"
              data-watching={String(watching)}
            >
              {t(watching ? 'watching.unwatch' : 'watching.watch')}
            </button>
            {busy && <PendingMark testId="task.watchers.pending" />}
          </span>
        )}
        <WatcherSummary
          read={read}
          again={() => {
            // "Read again" goes while the list is read again, and may be the section's only control (no Watch button
            // for a support person or while the reader is not read): the section itself keeps the focus
            section.current!.focus();
            again();
          }}
          row={row}
          directory={directory}
        />
        {writer && reads && (
          <AddWatcher
            row={row}
            candidates={nameable(state, row.wg_id, userId)}
            directory={directory}
            onAdded={() => setRound((was) => was + 1)}
          />
        )}
        {refused !== null && (
          <RefusalBox
            text={refused.text}
            reason={refused.reason}
            onDismiss={() => {
              setRefused(null);
              button.current?.focus();
            }}
            testId="task.watchers.refused"
          />
        )}
        <LiveRegion text={said.text} round={said.round} testId="task.watchers.live" />
      </div>
    </DetailItem>
  );
}

/** The hub's count and the first people of its list (module comment). */
function WatcherSummary({
  read,
  again,
  row,
  directory,
}: {
  readonly read: Read;
  readonly again: () => void;
  readonly row: DetailSectionProps['row'];
  readonly directory: DetailSectionProps['directory'];
}) {
  const { t, error } = useI18n();
  if ('status' in read && read.status === 'loading') {
    // the place of the line is kept while the hub answers (calm pages: nothing jumps)
    return (
      <span className="min-h-6 text-sm text-theme-text-muted" data-testid="task.watchers.loading">
        {t('watching.loading')}
      </span>
    );
  }
  if ('status' in read) {
    return (
      <span
        className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text"
        data-testid="task.watchers.failed"
        data-code={read.code}
      >
        {t('watching.failed', { reason: error(read.code).title })}
        <button
          type="button"
          className="min-h-11 rounded border border-theme-border px-2 text-theme-text md:min-h-8"
          onClick={again}
          data-testid="task.watchers.retry"
        >
          {t('watching.retry')}
        </button>
      </span>
    );
  }
  return (
    <span className="flex min-w-0 flex-col gap-1" data-testid="task.watchers.list" data-total={read.total}>
      <span className="text-sm text-theme-text" data-testid="task.watchers.count">
        {read.total === 0 ? t('watching.none') : t('watching.count', { count: read.total })}
      </span>
      {read.watchers.length > 0 && (
        <ul className="flex flex-wrap items-center gap-2" aria-label={t('watching.label')}>
          {read.watchers.map((watcher) => {
            const name = personName(t, directory, watcher.user_id);
            return (
              <li
                key={watcher.user_id}
                className="inline-flex items-center gap-1 text-sm"
                data-testid="task.watchers.person"
              >
                <Avatar userId={watcher.user_id} name={name} testId="task.watchers.avatar" />
                <span className="[overflow-wrap:anywhere]">{name}</span>
              </li>
            );
          })}
        </ul>
      )}
      {read.total > read.watchers.length && (
        <Link
          to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}/watchers`}
          className="min-h-11 text-sm text-theme-accent-text underline md:min-h-0"
          data-testid="task.watchers.all"
        >
          {t('watching.all', { count: read.total })}
        </Link>
      )}
    </span>
  );
}

/** A writer adds a person who reads the workgroup (module comment). */
function AddWatcher({
  row,
  candidates,
  directory,
  onAdded,
}: {
  readonly row: DetailSectionProps['row'];
  readonly candidates: readonly string[];
  readonly directory: DetailSectionProps['directory'];
  readonly onAdded: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const picker = useRef<HTMLSpanElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const focusAfter = useFocusAfter();
  const named = useMemo(() => byName(candidates, (user) => personName(t, directory, user)), [candidates, directory, t]);
  const ordered = useMemo(() => named.map((item) => item.user), [named]);
  // the picker is opened on request (calm pages C3/C6): the landing view lists nobody to choose
  const [open, setOpen] = useState(false);
  const [chosen, setChosen] = useState('');
  const [pending, setPending] = useState(false);
  const [refused, setRefused] = useState<{ readonly reason: string; readonly text: string } | null>(null);
  const [said, say] = useSaid();
  // the chosen person may stop reading the workgroup while the picker is open: the choice goes ("Add" is disabled again)
  // and the picker says calmly that the person can no longer be added
  const [gone, setGone] = useState<string | null>(null);
  /** The picker keeps the focus: the chosen person, else its first control (the search, or the first person - the
   *  picker always shows one, `named` is not empty). */
  const pickerFocus = () =>
    picker.current!.querySelector<HTMLElement>('input[type="radio"]:checked') ??
    picker.current!.querySelector<HTMLElement>('input')!;
  const focusPicker = () => pickerFocus().focus();
  // whether the focus is in the picker, and each drop of a choice that held it (a round): the choice goes with the
  // person, and the picker's first control takes the focus once it is gone, never the body
  const [focusIn, setFocusIn] = useState(false);
  const [dropped, setDropped] = useState(0);
  if (chosen !== '' && !candidates.includes(chosen)) {
    setGone(personName(t, directory, chosen));
    setChosen('');
    if (focusIn) setDropped((was) => was + 1);
  }
  useEffect(() => {
    if (dropped === 0) return;
    picker.current?.querySelector<HTMLElement>('input')?.focus();
  }, [dropped]);
  const choose = (person: string) => {
    setGone(null);
    setChosen(person);
  };
  /** Closes the picker; its opener takes the focus once the picker is gone, never the body. */
  const close = () => {
    setOpen(false);
    setChosen('');
    setGone(null);
    setRefused(null);
    setFocusIn(false);
    focusAfter(() => opener.current);
  };
  if (named.length === 0) return null;
  const add = async () => {
    // "Add" is disabled until a person is chosen, and one of the offered people is
    if (pending) return;
    const person = named.find((item) => item.user === chosen)!.name;
    setRefused(null);
    setPending(true);
    say(t('watching.add.pending', { person }));
    try {
      await addWatcher(app.tasks, row.task_id, chosen);
      say(t('watching.add.accepted', { person, task }));
      setPending(false);
      onAdded();
      // the person is added: the picker closes and its opener, which stays, takes the focus
      close();
    } catch (failure) {
      const found = pageRefusal(failure);
      const text = t('watching.add.refused', {
        person,
        reason: refusedText(t, found, task, person, 'field', WATCHERS_OWN),
      });
      setRefused({ reason: found.reason, text });
      say(text);
      setPending(false);
      focusPicker();
    }
  };
  return (
    <span className="flex flex-col gap-1" data-testid="task.watchers.add">
      {!open ? (
        <span>
          <button
            ref={opener}
            type="button"
            className="inline-flex min-h-11 items-center rounded-lg border border-theme-border px-4 text-sm font-medium text-theme-text hover:bg-theme-surface-muted focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-8"
            aria-expanded={false}
            onClick={() => {
              setOpen(true);
              // the picker's first control takes the focus once it is there
              focusAfter(pickerFocus);
            }}
            data-testid="task.watchers.add.open"
          >
            {t('watching.add.label')}
          </button>
        </span>
      ) : (
        <span
          className="flex flex-col gap-1 rounded border border-theme-border p-2"
          role="group"
          aria-label={t('watching.add.label')}
          onKeyDown={(event: KeyboardEvent) => {
            if (event.key === 'Escape' && !pending) {
              event.stopPropagation();
              close();
            }
          }}
          data-testid="task.watchers.add.panel"
        >
          {/* the shared searchable picker of a person (`Picker`, bounded: ADR-086 section 1), sorted by name */}
          <span
            ref={picker}
            className="flex min-w-0 flex-col"
            onFocus={() => setFocusIn(true)}
            onBlur={(event) => {
              if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setFocusIn(false);
            }}
          >
            <PersonPicker
              org={row.org_id}
              candidates={ordered}
              value={chosen}
              onChange={choose}
              legend={t('watching.add.label')}
              search={t('watching.add.search')}
              testId="task.watchers.add.person"
            />
          </span>
          {gone !== null && (
            <p className="text-sm text-theme-text-muted" role="status" data-testid="task.watchers.add.gone">
              {t('watching.add.gone', { person: gone })}
            </p>
          )}
          <span className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="min-h-11 rounded-lg border border-theme-border px-4 text-sm font-medium text-theme-text disabled:opacity-50 md:min-h-8"
              disabled={chosen === ''}
              aria-disabled={pending || undefined}
              onClick={() => void add()}
              data-testid="task.watchers.add.submit"
            >
              {t('watching.add.submit')}
            </button>
            <button
              type="button"
              className="min-h-11 rounded-lg border border-theme-border px-4 text-sm font-medium text-theme-text disabled:opacity-50 md:min-h-8"
              disabled={pending}
              onClick={close}
              data-testid="task.watchers.add.cancel"
            >
              {t('watching.cancel')}
            </button>
            {pending && <PendingMark testId="task.watchers.add.pending" />}
          </span>
          {refused !== null && (
            <RefusalBox
              text={refused.text}
              reason={refused.reason}
              onDismiss={() => {
                setRefused(null);
                focusPicker();
              }}
              testId="task.watchers.add.refused"
            />
          )}
        </span>
      )}
      <LiveRegion text={said.text} round={said.round} testId="task.watchers.add.live" />
    </span>
  );
}
