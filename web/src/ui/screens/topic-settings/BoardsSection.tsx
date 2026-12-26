// The boards of a topic in its settings (ADR-906 sections 3, 4 and 10; work package WM-19d): the section "Boards" of the
// view `settings` of a topic, `/o/:org/topics/:topic/settings`, below its types. It lists the topic's live boards as the
// hub answers them - the computed default board while the topic has no board of its own - and lets an admin of the
// organization add a board, change its name, its mode, its swimlanes and the unit it counts in, its columns with the
// statuses they show and their limits, and its quick filters. A member reads.
//
// The section reads at every visit of the page, apart from the page's own read (`useConfigPage` with the kind of the
// boards' sealed profile and `readTopicBoards`), so a failure of it is said in the section and the rest of the page
// stays. A new board is named first and then stored, so its row is never there without its name; every other write is
// the hub's row first, then the sealed profile (`core/work/boards.ts`); each is followed by a read of the section. A
// change sends the version the section read; a board that changed or was archived meanwhile is refused by the hub
// (`version_conflict`, `conflict` `archived`): the dialog says so, saves nothing and reads the board again on request.
// A change repeated after its first `PUT` got no answer names the version read before as well; the hub's refusal then
// cannot tell the dialog's own first change from another writer's, so the dialog says that the earlier save may have
// arrived (`UNSURE`), never that nothing was saved; so is a save that sends nothing while an earlier change of the
// dialog got no answer. When the settings of a stored board are saved and its name is not, the dialog says so and keeps
// the name to save again, at the version the hub answered, and reads the section again when it closes, as it does when
// it closes after a `PUT` whose answer was lost; a new board
// saved again after a lost answer with other settings than the hub may hold is said as such (`ADDED_UNSURE`), never as
// added. A name, column names and quick filters are written over the newest profile read at the save, and only when the
// dialog changed them: a name or filters it already holds are not sealed again, and only the names and filters changed
// in the dialog replace the newest ones, so another writer's since the dialog opened stay; the name counts as changed
// only against the name the dialog opened with, and the notice names the board as the hub holds it, never with a typed
// name the save did not seal. "Name and mode" and the
// quick filters close without a notice when there is nothing to write; the columns' dialog sends its `PUT` with every
// save.
//
// Not offered here, and said where it matters: the archive and restore of a board and the change of a Scrum board to
// Kanban (hub-call inventory `V31`, `V40`), which stay with the agent tool (`board archive`, `board unarchive`,
// `board save --mode`).
import { type ReactNode, useMemo, useRef, useState } from 'react';
import { uuid7 } from '../../../core/encoding/ids';
import { HubError } from '../../../core/net/signedFetch';
import { isRecord } from '../../../core/registry';
import { SendError } from '../../../core/tasks/send';
import { isCategory } from '../../../core/work/codes';
import {
  type Board,
  boardProfile,
  type BoardSettings,
  changedColumnNames,
  changedFilters,
  checkedBoardName,
  checkedFilter,
  columnsBody,
  columnsDraft,
  type HeldProfile,
  LIVE_BOARDS,
  LIVE_COLUMNS,
  liveKeys,
  MODES,
  newBoardBody,
  putBoard,
  type QuickFilter,
  QUICK_FILTERS_MAX,
  QUERY_MAX,
  readTopicBoards,
  sameFilters,
  settingsBody,
  SWIMLANES,
  templateKeys,
  type TopicBoards,
  UNITS,
  withColumnAdded,
  withColumnArchived,
  withColumnMoved,
  withPlacement,
  writeBoardProfile,
} from '../../../core/work/boards';
import { BOARD_KIND, selectWorkNames } from '../../../core/work/names';
import { Info, InfoField, InfoRow } from '../../calm/Info';
import { Overview, OverviewList } from '../../calm/Overview';
import { ReadState } from '../../calm/ReadState';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { DIALOG_BUTTON, DialogActions, Sheet } from '../../responsive/Sheet';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { PRIMARY } from '../task/look';
import { readView, useConfigPage } from '../work-config/hooks';
import { INPUT, NAME_LOCKED, type Notice, NoticeLine, SECTION, SECTION_TITLE, writeCode } from '../work-config/parts';
import '../../../core/i18n/lazy/tickets';
import '../../../core/i18n/lazy/topicconfig';

/** The hub refuses a change of a board that changed since the section read it. */
const CONFLICT = 'version_conflict';
/** The hub refuses a change of a board archived since the section read it (`409 conflict`, `archived`). */
const ARCHIVED = 'board_archived';

/** A change of a stored board repeated after an earlier `PUT` of the same dialog got no answer, refused by the hub for
 *  its version: the earlier one may have arrived, or another writer changed the board; the dialog cannot tell which. */
const UNSURE = 'version_conflict_unsure';

/** A new board saved again after a lost answer with other settings than the unanswered `PUT`s sent: the hub holds the
 *  board with the settings of one of them, which version 0 can no longer change, so the dialog says so. */
const ADDED_UNSURE = 'board_added_unsure';

/** The words of settings stored while their board's name was not: the dialog stays with the name to save again. */
const NAME_FAILED = 'topicconfig.boards.name-failed';

const sameSettings = (a: BoardSettings, b: BoardSettings): boolean =>
  a.mode === b.mode && a.swimlane === b.swimlane && a.unit === b.unit;

/** The code of a failed save: a board archived meanwhile by its own code, else as WM-19a's pages say it. */
function saveCode(error: unknown): string {
  if (error instanceof HubError && error.code === 'conflict' && isRecord(error.detail)) {
    if (error.detail.reason === 'archived') return ARCHIVED;
  }
  return writeCode(error);
}

/** The words of a save refused because the board is no longer as the dialog read it; each comes with "Reload". */
const MEANWHILE: ReadonlyMap<string, string> = new Map([
  [CONFLICT, 'topicconfig.boards.conflict'],
  [UNSURE, 'topicconfig.boards.conflict-unsure'],
  [ARCHIVED, 'topicconfig.boards.archived-meanwhile'],
  [ADDED_UNSURE, 'topicconfig.boards.added-unsure'],
]);

/** Whether a failed request may have arrived: no refusal of the hub (a 4xx) came back for it. */
const mayHaveArrived = (error: unknown): boolean =>
  !(error instanceof HubError && error.status >= 400 && error.status < 500);

/** Sends the `PUT` of a stored board's change for a dialog; `sent` remembers an earlier one of the dialog without an
 *  answer, so a version refusal of the repeat is said as unsure (`UNSURE`), never as "nothing was saved". */
async function putChange<T>(sent: { current: boolean }, put: () => Promise<T>): Promise<T> {
  const repeat = sent.current;
  try {
    return await put();
  } catch (error) {
    if (mayHaveArrived(error)) sent.current = true;
    if (repeat && writeCode(error) === CONFLICT) throw new SendError(UNSURE);
    throw error;
  }
}

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** A board as its row shows it, with what its menu opens. */
interface BoardItem {
  readonly board: Board;
  readonly label: string;
  readonly named: boolean;
  readonly words: string;
  readonly actions: readonly RowMenuItem[] | null;
}

/** The words of a board's name: its profile's name, the client's name of the computed default board, or the section's
 *  words for a name that is missing or cannot be opened here. */
function boardLabel(board: Board, held: HeldProfile, t: Translate): { label: string; named: boolean } {
  if (board.computed) return { label: t('topicconfig.boards.default'), named: true };
  if (held.kind === 'set') return { label: held.profile.name, named: true };
  return {
    label: t(held.kind === 'locked' ? 'topicconfig.boards.locked' : 'topicconfig.boards.unnamed'),
    named: false,
  };
}

/** The name of a status as a board shows it: a category by the client's words, any other status by its workflow's
 *  sealed name. */
function statusLabel(key: string, names: ReadonlyMap<string, string>, t: Translate): string {
  if (isCategory(key)) return t(`tickets.status.${key}`);
  return names.get(key) ?? t('topicconfig.boards.status-unnamed');
}

function BoardRow({ item }: RowProps<BoardItem>) {
  return (
    <div className="flex min-w-0 items-center gap-3" data-testid="topicconfig.board" data-board={item.board.id}>
      <span className="flex min-w-0 flex-1 flex-col">
        <span
          className={`[overflow-wrap:anywhere] ${item.named ? 'text-theme-text' : 'italic text-theme-text-muted'}`}
          data-testid="topicconfig.board.name"
        >
          {item.label}
        </span>
        <span className="text-xs text-theme-text-muted" data-testid="topicconfig.board.words">
          {item.words}
        </span>
      </span>
      {item.actions !== null && (
        <RowMenu name={item.label} items={item.actions} testId="topicconfig.board.menu" flipUp />
      )}
    </div>
  );
}

type Dialog = { readonly kind: 'new' } | { readonly kind: 'settings' | 'columns' | 'filters'; readonly board: Board };

/** The section "Boards" of a topic's settings (module comment). */
export function BoardsSection({ org, topic }: { readonly org: string; readonly topic: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const page = useConfigPage<TopicBoards>(org, BOARD_KIND, (session) => readTopicBoards(session.tasks, org, topic));
  const scope = useStore((state) => state.events[org], app.store);
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const value = page.read.value;
  const held = page.read.status === 'loading';
  const say = (tone: Notice['tone'], text: string) =>
    setNotice((before) => ({ tone, text, seq: (before?.seq ?? 0) + 1 }));
  const items = useMemo((): BoardItem[] => {
    if (value === null) return [];
    return value.boards.map((board) => {
      const { label, named } = boardLabel(board, boardProfile(scope, board.id), t);
      const words = t('topicconfig.boards.words', {
        mode: t(`topicconfig.boards.mode.${board.mode}`),
        unit: t(`topicconfig.boards.unit.${board.estimateUnit}`),
        swimlane: t(`topicconfig.boards.swimlane.${board.swimlane}`),
      });
      const open = (kind: 'settings' | 'columns' | 'filters') => () => setDialog({ kind, board });
      const actions: RowMenuItem[] = [
        {
          id: 'settings',
          label: t('topicconfig.boards.edit'),
          disabled: held,
          onSelect: open('settings'),
          testId: 'topicconfig.board.edit',
        },
        {
          id: 'columns',
          label: t('topicconfig.boards.columns'),
          disabled: held,
          onSelect: open('columns'),
          testId: 'topicconfig.board.columns',
        },
        {
          id: 'filters',
          label: t('topicconfig.boards.filters'),
          disabled: held,
          onSelect: open('filters'),
          testId: 'topicconfig.board.filters',
        },
      ];
      // the computed default board is stored nowhere: a board of its own replaces it
      return { board, label, named, words, actions: page.admin && !board.computed ? actions : null };
    });
  }, [value, scope, t, held, page.admin]);
  const closed = () => setDialog(null);
  const saved = (tone: Notice['tone'], text: string) => {
    setDialog(null);
    say(tone, text);
    page.reload();
  };
  const conflict = () => {
    setDialog(null);
    page.reload();
  };
  let dialogElement = null;
  if (dialog !== null && value !== null) {
    const shared = { org, onClose: closed, onSaved: saved, onConflict: conflict };
    if (dialog.kind === 'new') {
      dialogElement = <SettingsDialog {...shared} topic={topic} board={null} keys={templateKeys(value)} />;
    } else if (dialog.kind === 'settings') {
      dialogElement = <SettingsDialog {...shared} topic={topic} board={dialog.board} keys={[]} />;
    } else if (dialog.kind === 'columns') {
      dialogElement = <ColumnsDialog {...shared} board={dialog.board} />;
    } else {
      dialogElement = <FiltersDialog {...shared} board={dialog.board} />;
    }
  }
  const computedOnly = value !== null && value.boards.length > 0 && value.boards[0]!.computed;
  const heading = (
    <h2 id="topicconfig-boards" className={SECTION_TITLE}>
      {t('topicconfig.boards.title')}
    </h2>
  );
  return (
    <section className={SECTION} aria-labelledby="topicconfig-boards" data-testid="topicconfig.boards">
      {value !== null && (computedOnly || page.admin) ? (
        <InfoRow
          info={
            <Info topic={t('topicconfig.boards.title')} testId="topicconfig.boards.info">
              {computedOnly && t('topicconfig.boards.computed.info')}
              {page.admin && t('topicconfig.boards.elsewhere')}
            </Info>
          }
        >
          {heading}
        </InfoRow>
      ) : (
        heading
      )}
      {value === null ? (
        <ReadState
          read={readView(page)}
          failed="topicconfig.boards.failed"
          loading="topicconfig.boards.loading"
          testId="topicconfig.boards.read"
        />
      ) : (
        <>
          {page.read.status === 'error' && (
            <p className="text-sm text-theme-danger-text" role="alert" data-testid="topicconfig.boards.stale">
              {t('topicconfig.boards.stale')}{' '}
              <button type="button" className="underline" onClick={page.reload} data-testid="topicconfig.boards.reload">
                {t('topicconfig.boards.reload')}
              </button>
            </p>
          )}
          <NoticeLine notice={notice} testId="topicconfig.boards.notice" settled={!held} />
          <p className="text-sm text-theme-text-body" data-testid="topicconfig.boards.intro">
            {computedOnly
              ? t('topicconfig.boards.computed')
              : t('topicconfig.boards.count', { live: value.live, archived: value.archived })}
          </p>
          <Overview testId="topicconfig.boards.overview">
            <OverviewList<BoardItem>
              items={items}
              getKey={(item) => item.board.id}
              Row={BoardRow}
              label={t('topicconfig.boards.title')}
              testId="topicconfig.boards.list"
            />
          </Overview>
          {page.admin && value.live < LIVE_BOARDS && (
            <button
              type="button"
              className={`${DIALOG_BUTTON} self-start`}
              disabled={held}
              onClick={() => setDialog({ kind: 'new' })}
              data-testid="topicconfig.boards.add"
            >
              {t('topicconfig.boards.add')}
            </button>
          )}
        </>
      )}
      {dialogElement}
    </section>
  );
}

interface DialogProps {
  readonly org: string;
  readonly onClose: () => void;
  readonly onSaved: (tone: Notice['tone'], text: string) => void;
  /** Closes the dialog and reads the section again: after the hub refused a board that changed meanwhile, or after a
   *  dialog stored a change it did not close with a notice. */
  readonly onConflict: () => void;
}

/** The failure of a dialog's save: a board that changed meanwhile with its way to read it again, else the reason. */
function Failure({
  code,
  failed,
  onConflict,
  testId,
}: {
  readonly code: string;
  readonly failed: string;
  readonly onConflict: () => void;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const reason = useReason();
  const meanwhile = MEANWHILE.get(code);
  // a name refused as not readable here after the settings were stored says both (`NAME_FAILED`)
  const notReadable = t('topicconfig.boards.name-locked');
  const locked = failed === NAME_FAILED ? t(failed, { reason: notReadable }) : notReadable;
  if (meanwhile !== undefined) {
    return (
      <div className="flex min-w-0 flex-col gap-2" role="alert" data-testid={testId} data-code={code}>
        <p className="text-sm text-theme-danger-text">{t(meanwhile)}</p>
        <button
          type="button"
          className={`${DIALOG_BUTTON} self-start`}
          onClick={onConflict}
          data-testid={`${testId}.reload`}
        >
          {t('topicconfig.boards.reload')}
        </button>
      </div>
    );
  }
  return (
    <p className="text-sm text-theme-danger-text" role="alert" data-testid={testId} data-code={code}>
      {code !== NAME_LOCKED ? t(failed, { reason: reason(code) }) : locked}
    </p>
  );
}

/** A choice of a closed list as a native select, with the (i) that explains it (`info`). */
function Choice<T extends string>({
  id,
  label,
  values,
  value,
  words,
  disabled,
  locked,
  onChange,
  info,
  testId,
}: {
  readonly id: string;
  readonly label: string;
  readonly values: readonly T[];
  readonly value: T;
  readonly words: (value: T) => string;
  readonly disabled: (value: T) => boolean;
  /** No change while a save runs. */
  readonly locked: boolean;
  readonly onChange: (value: T) => void;
  readonly info?: ReactNode;
  readonly testId: string;
}) {
  const field = (
    <div className="flex min-w-0 flex-col gap-1">
      <label htmlFor={id} className="text-sm font-medium text-theme-text">
        {label}
      </label>
      <select
        id={id}
        className={INPUT}
        value={value}
        disabled={locked}
        onChange={(event) => onChange(event.target.value as T)}
        data-testid={testId}
      >
        {values.map((item) => (
          <option key={item} value={item} disabled={disabled(item)}>
            {words(item)}
          </option>
        ))}
      </select>
    </div>
  );
  return info === undefined ? field : <InfoField info={info}>{field}</InfoField>;
}

/** The dialog of a new board, or of a board's name, mode, swimlanes and unit. */
function SettingsDialog({
  org,
  topic,
  board,
  keys,
  onClose,
  onSaved,
  onConflict,
}: DialogProps & { readonly topic: string; readonly board: Board | null; readonly keys: readonly string[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const scope = useStore((state) => state.events[org], app.store);
  // the profile as the dialog opened it: the name field starts from it, and the name is written only when the field
  // differs from it, so another writer's name since the dialog opened stays (as the columns' dialog keeps its profile)
  const [held] = useState<HeldProfile>(() => (board === null ? { kind: 'none' } : boardProfile(scope, board.id)));
  const [name, setName] = useState(held.kind === 'set' ? held.profile.name : '');
  const [mode, setMode] = useState(board?.mode ?? 'kanban');
  const [swimlane, setSwimlane] = useState(board?.swimlane ?? 'none');
  const [unit, setUnit] = useState(board?.estimateUnit ?? 'tasks');
  // a new board takes its ID once, so a repeated save after a lost answer is the same board; its name, once sealed in
  // this dialog, is not sealed again by a repeat (`named`), and a name whose answer was lost is not sealed twice either
  // (`writeName` reads the newest profile first and seals nothing when it already holds the name)
  const [id] = useState(() => board?.id ?? uuid7());
  const named = useRef('');
  // the settings of each `PUT` of a new board that got no answer: the hub may hold any of them
  const unanswered = useRef<BoardSettings[]>([]);
  // a stored board as the hub last answered it in this dialog: a later change is sent at its version
  const stored = useRef(board);
  // a change of a stored board whose `PUT` got no answer (`putChange`): the hub may hold other settings than shown
  const lost = useRef(false);
  const [problem, setProblem] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<{ readonly code: string; readonly key: string } | null>(null);
  const prefix = `topicconfig.board-${id}`;
  const fail = (code: string, key = 'topicconfig.boards.failed-save') => {
    setFailure({ code, key });
    setBusy(false);
  };
  // settings stored in this dialog without its closing notice (the name failed), or a `PUT` whose answer was lost and
  // that the hub may hold: closing reads the section again, so the list and the next dialog hold the board and its
  // version as the hub has them (as the backlog's dialogs read again when they close after a lost answer)
  const close = () =>
    stored.current === board && !lost.current && unanswered.current.length === 0 ? onClose() : onConflict();
  const save = async () => {
    const typed = checkedBoardName(name);
    // a new board is named; a stored one keeps its name when the field stays empty
    if (typed === null && (board === null || name.trim() !== '')) {
      setProblem(true);
      return;
    }
    setProblem(false);
    setBusy(true);
    setFailure(null);
    const settings: BoardSettings = { mode, swimlane, unit };
    const before = held.kind === 'set' ? held.profile.name : null;
    // whether the name is now as typed through this save: sealed, or found already sealed by an earlier write of it
    const writeName = async (): Promise<boolean> => {
      if (typed === null || typed === before || typed === named.current || held.kind === 'locked') return false;
      await writeBoardProfile(app.tasks, org, id, (newest) =>
        newest?.name === typed
          ? null
          : { name: typed, columns: newest?.columns ?? new Map(), quickFilters: newest?.quickFilters ?? [] },
      );
      named.current = typed;
      return true;
    };
    // the notice names the board as the hub holds it: the typed name only when it is sealed (this save or an earlier one
    // of the dialog wrote it, or found it written), else the newest name read now; a board without a readable name
    // (none yet, or locked) is named by no stand-in text
    const done = (added: boolean) => {
      const newest = boardProfile(app.store.getState().events[org], id);
      const label =
        typed !== null && typed === named.current ? typed : newest.kind === 'set' ? newest.profile.name : null;
      if (label === null) onSaved('done', t('topicconfig.boards.saved-plain'));
      else onSaved('done', t(added ? 'topicconfig.boards.added' : 'topicconfig.boards.saved', { name: label }));
    };
    try {
      if (board === null) {
        // the name first: the hub's row of a new board is never there without its sealed name (06-web.md §12.1f)
        await writeName();
        try {
          await putBoard(app.tasks, org, id, newBoardBody(topic, settings, keys));
        } catch (error) {
          const earlier = unanswered.current;
          if (mayHaveArrived(error)) unanswered.current = [...earlier, settings];
          // a repeat after a lost answer: the hub holds this dialog's board under its own ID already (version 0 no
          // longer fits it; no other writer knows the ID), with the settings of one of the unanswered `PUT`s
          if (earlier.length === 0 || writeCode(error) !== CONFLICT) throw error;
          if (!earlier.every((item) => sameSettings(item, settings))) throw new SendError(ADDED_UNSURE);
        }
        done(true);
        return;
      }
      const current = stored.current ?? board;
      const changed = current.mode !== mode || current.swimlane !== swimlane || current.estimateUnit !== unit;
      if (changed) {
        stored.current = await putChange(lost, () => putBoard(app.tasks, org, id, settingsBody(current, settings)));
        lost.current = false;
      } else if (lost.current) {
        // an earlier change got no answer and may have arrived: the hub may hold other settings than the dialog
        // shows, so nothing is said as saved
        throw new SendError(UNSURE);
      }
      let nameSaved = false;
      try {
        nameSaved = await writeName();
      } catch (error) {
        // settings stored in this dialog stay saved: the failure of the name says so, and the dialog keeps the name
        // to save again, at the version the hub answered
        if (stored.current === board) throw error;
        fail(writeCode(error), NAME_FAILED);
        return;
      }
      // nothing written (nothing changed, or a name this browser cannot read and no other change): the dialog closes
      if (!changed && !nameSaved && stored.current === board) {
        onClose();
        return;
      }
      done(false);
    } catch (error) {
      fail(saveCode(error));
    }
  };
  const nameField = (
    <div className="flex min-w-0 flex-col gap-1">
      <label htmlFor={`${prefix}-name`} className="text-sm font-medium text-theme-text">
        {t('topicconfig.boards.name')}
      </label>
      <input
        id={`${prefix}-name`}
        className={INPUT}
        value={name}
        maxLength={60}
        disabled={busy || held.kind === 'locked'}
        aria-invalid={problem ? true : undefined}
        aria-describedby={problem || held.kind === 'locked' ? `${prefix}-name-rule` : undefined}
        onChange={(event) => setName(event.target.value)}
        data-testid="topicconfig.board.name-field"
      />
    </div>
  );
  return (
    <Sheet
      title={t(board === null ? 'topicconfig.boards.new' : 'topicconfig.boards.edit')}
      testId="topicconfig.board.dialog"
      busy={busy}
      onClose={close}
    >
      <form
        className="flex min-w-0 flex-col gap-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy) void save();
        }}
        data-testid="topicconfig.board.form"
      >
        <div className="flex min-w-0 flex-col gap-1">
          {board === null ? (
            <InfoField
              info={
                <Info topic={t('topicconfig.boards.new')} testId="topicconfig.board.start">
                  {t('topicconfig.boards.start', { columns: LIVE_COLUMNS })}
                </Info>
              }
            >
              {nameField}
            </InfoField>
          ) : (
            nameField
          )}
          {(problem || held.kind === 'locked') && (
            <p
              id={`${prefix}-name-rule`}
              className={`text-xs ${problem ? 'text-theme-danger-text' : 'text-theme-text-muted'}`}
              data-testid="topicconfig.board.name-rule"
            >
              {t(held.kind === 'locked' ? 'topicconfig.boards.name-locked' : 'topicconfig.boards.name-rule')}
            </p>
          )}
        </div>
        <Choice
          id={`${prefix}-mode`}
          label={t('topicconfig.boards.mode')}
          values={MODES}
          value={mode}
          words={(item) => t(`topicconfig.boards.mode.${item}`)}
          // a Scrum board becomes Kanban only through the agent tool: the change settles its sprints (`V40`)
          disabled={(item) => board?.mode === 'scrum' && item === 'kanban'}
          locked={busy}
          onChange={setMode}
          info={
            board?.mode === 'scrum' ? (
              <Info topic={t('topicconfig.boards.mode')} testId="topicconfig.board.scrum">
                {t('topicconfig.boards.scrum-stays')}
              </Info>
            ) : undefined
          }
          testId="topicconfig.board.mode"
        />
        <Choice
          id={`${prefix}-swimlane`}
          label={t('topicconfig.boards.swimlane')}
          values={SWIMLANES}
          value={swimlane}
          words={(item) => t(`topicconfig.boards.swimlane.${item}`)}
          disabled={() => false}
          locked={busy}
          onChange={setSwimlane}
          testId="topicconfig.board.swimlane"
        />
        <Choice
          id={`${prefix}-unit`}
          label={t('topicconfig.boards.unit')}
          values={UNITS}
          value={unit}
          words={(item) => t(`topicconfig.boards.unit.${item}`)}
          disabled={() => false}
          locked={busy}
          onChange={setUnit}
          testId="topicconfig.board.unit"
        />
        {busy && (
          <p className="text-sm text-theme-text-body" role="status" data-testid="topicconfig.board.saving">
            {t('topicconfig.boards.saving')}
          </p>
        )}
        {failure !== null && (
          <Failure code={failure.code} failed={failure.key} onConflict={onConflict} testId="topicconfig.board.failed" />
        )}
        <DialogActions>
          <button
            type="button"
            className={DIALOG_BUTTON}
            disabled={busy}
            onClick={close}
            data-testid="topicconfig.board.cancel"
          >
            {t('topicconfig.cancel')}
          </button>
          <button type="submit" className={PRIMARY} aria-disabled={busy} data-testid="topicconfig.board.save">
            {t('topicconfig.save')}
          </button>
        </DialogActions>
      </form>
    </Sheet>
  );
}

/** The dialog of a board's columns: their order, names and limits, and the column each status stands in. */
function ColumnsDialog({ org, board, onClose, onSaved, onConflict }: DialogProps & { readonly board: Board }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const scope = useStore((state) => state.events[org], app.store);
  const reason = useReason();
  const statusNames = useStore(
    useMemo(() => selectWorkNames(org), [org]),
    app.store,
  ).statuses;
  // the profile as the dialog opened it: a save writes only the names changed since, over the newest profile; the
  // inputs of the names follow the same, so no name is typed that the save would not write
  const [held] = useState(() => boardProfile(scope, board.id));
  const opened = held.kind === 'set' ? held.profile : null;
  const [draft, setDraft] = useState(() => columnsDraft(board, opened?.columns ?? new Map()));
  const [problem, setProblem] = useState<{ readonly problem: 'name' | 'wip'; readonly column: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  // a save whose `PUT` got no answer (`putChange`)
  const lost = useRef(false);
  const keys = liveKeys(board);
  const change = (id: string, field: 'name' | 'wip', text: string) =>
    setDraft((before) => ({
      ...before,
      columns: before.columns.map((item) => (item.id === id ? { ...item, [field]: text } : item)),
    }));
  // a column without a name is named by its statuses, else by its place
  const columnLabel = (id: string, place: number) => {
    const typed = draft.columns.find((item) => item.id === id)?.name.trim() ?? '';
    if (typed !== '') return typed;
    const shown = keys.filter((key) => draft.placement.get(key) === id).map((key) => statusLabel(key, statusNames, t));
    return shown.length > 0 ? shown.join(', ') : t('topicconfig.boards.column-place', { place });
  };
  const save = async () => {
    const built = columnsBody(board, draft);
    if ('problem' in built) {
      setProblem(built);
      return;
    }
    setProblem(null);
    setBusy(true);
    setFailure(null);
    try {
      await putChange(lost, () => putBoard(app.tasks, org, board.id, built.body));
    } catch (error) {
      setFailure(saveCode(error));
      setBusy(false);
      return;
    }
    // the columns are stored: a failure of their names says so and leaves the columns as saved
    const live = draft.columns.map((item) => item.id);
    try {
      // a save that changed no name neither reads nor seals the profile
      if (opened !== null && changedColumnNames(opened.columns, opened.columns, built.names, live) !== null) {
        // another writer's names since the dialog opened stay: only the names changed here are written
        await writeBoardProfile(app.tasks, org, board.id, (newest) => {
          const base = newest ?? opened;
          const columns = changedColumnNames(base.columns, opened.columns, built.names, live);
          return columns === null ? null : { ...base, columns };
        });
      }
      onSaved('done', t('topicconfig.boards.columns-saved'));
    } catch (error) {
      onSaved('failed', t('topicconfig.boards.names-failed', { reason: reason(writeCode(error)) }));
    }
  };
  const named = held.kind === 'set';
  return (
    <Sheet title={t('topicconfig.boards.columns')} testId="topicconfig.columns.dialog" busy={busy} onClose={onClose}>
      <form
        className="flex min-w-0 flex-col gap-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy) void save();
        }}
        data-testid="topicconfig.columns.form"
      >
        {!named && (
          <p className="text-xs text-theme-text-muted" data-testid="topicconfig.columns.unnamed">
            {t(held.kind === 'locked' ? 'topicconfig.boards.name-locked' : 'topicconfig.boards.name-first')}
          </p>
        )}
        <ol
          className="flex min-w-0 flex-col gap-4"
          aria-label={t('topicconfig.boards.columns')}
          data-testid="topicconfig.columns.list"
        >
          {draft.columns.map((item, index) => (
            <li
              key={item.id}
              className="flex min-w-0 flex-col gap-2 rounded border border-gray-200 p-2"
              data-testid="topicconfig.column"
              data-column={item.id}
              data-problem={problem?.column === item.id ? problem.problem : ''}
            >
              <div className="flex min-w-0 flex-wrap gap-2">
                <label className="flex min-w-0 flex-1 flex-col gap-1 text-sm text-theme-text">
                  {t('topicconfig.boards.column-name', { place: index + 1 })}
                  <input
                    className={INPUT}
                    value={item.name}
                    maxLength={60}
                    disabled={busy || !named}
                    aria-invalid={problem?.column === item.id && problem.problem === 'name' ? true : undefined}
                    onChange={(event) => change(item.id, 'name', event.target.value)}
                    data-testid="topicconfig.column.name"
                  />
                </label>
                <label className="flex w-28 flex-col gap-1 text-sm text-theme-text">
                  {t('topicconfig.boards.wip')}
                  <input
                    className={INPUT}
                    value={item.wip}
                    inputMode="numeric"
                    maxLength={4}
                    disabled={busy}
                    aria-invalid={problem?.column === item.id && problem.problem === 'wip' ? true : undefined}
                    onChange={(event) => change(item.id, 'wip', event.target.value)}
                    data-testid="topicconfig.column.wip"
                  />
                </label>
              </div>
              <div className="flex min-w-0 flex-wrap gap-2">
                <button
                  type="button"
                  className={DIALOG_BUTTON}
                  disabled={busy || index === 0}
                  onClick={() => setDraft((before) => withColumnMoved(before, item.id, -1) ?? before)}
                  data-testid="topicconfig.column.up"
                >
                  {t('topicconfig.types.up')}
                </button>
                <button
                  type="button"
                  className={DIALOG_BUTTON}
                  disabled={busy || index === draft.columns.length - 1}
                  onClick={() => setDraft((before) => withColumnMoved(before, item.id, 1) ?? before)}
                  data-testid="topicconfig.column.down"
                >
                  {t('topicconfig.types.down')}
                </button>
                <button
                  type="button"
                  className={DIALOG_BUTTON}
                  disabled={busy || draft.columns.length <= 1}
                  onClick={() => setDraft((before) => withColumnArchived(before, item.id))}
                  data-testid="topicconfig.column.remove"
                >
                  {t('topicconfig.boards.column-remove')}
                </button>
              </div>
            </li>
          ))}
        </ol>
        {problem !== null && (
          <p className="text-sm text-theme-danger-text" role="alert" data-testid="topicconfig.columns.problem">
            {t(problem.problem === 'wip' ? 'topicconfig.boards.wip-rule' : 'topicconfig.boards.name-rule')}
          </p>
        )}
        {draft.columns.length < LIVE_COLUMNS && (
          <button
            type="button"
            className={`${DIALOG_BUTTON} self-start`}
            disabled={busy}
            onClick={() => setDraft((before) => withColumnAdded(before, uuid7()) ?? before)}
            data-testid="topicconfig.columns.add"
          >
            {t('topicconfig.boards.column-add')}
          </button>
        )}
        <div
          role="group"
          aria-labelledby={`placement-${board.id}`}
          className="flex min-w-0 flex-col gap-2"
          data-testid="topicconfig.columns.statuses"
        >
          <InfoRow
            info={
              <Info topic={t('topicconfig.boards.statuses')} testId="topicconfig.columns.removed">
                {t('topicconfig.boards.column-removed')}
              </Info>
            }
          >
            <span id={`placement-${board.id}`} className="text-sm font-medium text-theme-text">
              {t('topicconfig.boards.statuses')}
            </span>
          </InfoRow>
          <ul className="flex min-w-0 flex-col gap-2" aria-label={t('topicconfig.boards.statuses')}>
            {keys.map((key) => (
              <li
                key={key}
                className="flex min-w-0 flex-wrap items-center gap-2"
                data-testid="topicconfig.status"
                data-status={key}
              >
                <label htmlFor={`placement-${board.id}-${key}`} className="min-w-0 flex-1 text-sm text-theme-text">
                  {statusLabel(key, statusNames, t)}
                </label>
                <select
                  id={`placement-${board.id}-${key}`}
                  className={`${INPUT} sm:w-60`}
                  value={draft.placement.get(key) ?? ''}
                  disabled={busy}
                  onChange={(event) => setDraft((before) => withPlacement(before, key, event.target.value || null))}
                  data-testid="topicconfig.status.column"
                >
                  <option value="">{t('topicconfig.boards.no-column')}</option>
                  {draft.columns.map((item, index) => (
                    <option key={item.id} value={item.id}>
                      {columnLabel(item.id, index + 1)}
                    </option>
                  ))}
                </select>
              </li>
            ))}
          </ul>
        </div>
        {busy && (
          <p className="text-sm text-theme-text-body" role="status" data-testid="topicconfig.columns.saving">
            {t('topicconfig.boards.saving')}
          </p>
        )}
        {failure !== null && (
          <Failure
            code={failure}
            failed="topicconfig.boards.failed-save"
            onConflict={onConflict}
            testId="topicconfig.columns.failed"
          />
        )}
        <DialogActions>
          <button
            type="button"
            className={DIALOG_BUTTON}
            disabled={busy}
            onClick={onClose}
            data-testid="topicconfig.columns.cancel"
          >
            {t('topicconfig.cancel')}
          </button>
          <button type="submit" className={PRIMARY} aria-disabled={busy} data-testid="topicconfig.columns.save">
            {t('topicconfig.save')}
          </button>
        </DialogActions>
      </form>
    </Sheet>
  );
}

/** The dialog of a board's quick filters: each a name and a query of the query language without an order. */
function FiltersDialog({ org, board, onClose, onSaved, onConflict }: DialogProps & { readonly board: Board }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const scope = useStore((state) => state.events[org], app.store);
  // the profile as the dialog opened it: a save writes only the filters changed since, over the newest profile; the
  // inputs and Save follow the same, so nothing is offered that the save would not write
  const [held] = useState(() => boardProfile(scope, board.id));
  const opened = held.kind === 'set' ? held.profile : null;
  const [filters, setFilters] = useState<readonly QuickFilter[]>(() => opened?.quickFilters ?? []);
  const [problem, setProblem] = useState<{ readonly id: string; readonly text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const change = (id: string, part: Partial<QuickFilter>) =>
    setFilters((before) => before.map((item) => (item.id === id ? { ...item, ...part } : item)));
  const save = async () => {
    if (opened === null) return;
    const checked: QuickFilter[] = [];
    for (const item of filters) {
      const found = checkedFilter(item);
      if ('problem' in found) {
        const text =
          found.problem === 'syntax'
            ? t('topicconfig.boards.filter-syntax', { position: found.position + 1 })
            : t(`topicconfig.boards.filter-${found.problem}-problem`, { max: QUERY_MAX });
        setProblem({ id: item.id, text });
        return;
      }
      checked.push(found.filter);
    }
    setProblem(null);
    setBusy(true);
    setFailure(null);
    try {
      // another writer's filters since the dialog opened stay: only the filters changed here are written
      let already = false;
      const sealed = await writeBoardProfile(app.tasks, org, board.id, (newest) => {
        const base = newest ?? opened;
        const quickFilters = changedFilters(base.quickFilters, opened.quickFilters, checked);
        if (quickFilters === null) return null;
        // the newest profile holds these filters already (a save repeated after a lost answer that arrived): saved,
        // and no second event is sealed
        if (sameFilters(quickFilters, base.quickFilters)) {
          already = true;
          return null;
        }
        // the other writer's filters and these would pass the bound of the contract: said as a board changed
        // meanwhile, with "Reload"
        if (quickFilters.length > QUICK_FILTERS_MAX) throw new SendError(CONFLICT);
        return { ...base, quickFilters };
      });
      // nothing changed in the dialog: it closes, as "Name and mode" does
      if (!sealed && !already) onClose();
      else onSaved('done', t('topicconfig.boards.filters-saved'));
    } catch (error) {
      setFailure(saveCode(error));
      setBusy(false);
    }
  };
  return (
    <Sheet title={t('topicconfig.boards.filters')} testId="topicconfig.filters.dialog" busy={busy} onClose={onClose}>
      <form
        className="flex min-w-0 flex-col gap-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy) void save();
        }}
        data-testid="topicconfig.filters.form"
      >
        {held.kind !== 'set' ? (
          <p className="text-sm text-theme-text-body" data-testid="topicconfig.filters.unnamed">
            {t(held.kind === 'locked' ? 'topicconfig.boards.name-locked' : 'topicconfig.boards.name-first')}
          </p>
        ) : (
          <>
            <ul
              className="flex min-w-0 flex-col gap-4"
              aria-label={t('topicconfig.boards.filters')}
              data-testid="topicconfig.filters.list"
            >
              {filters.map((item) => (
                <li
                  key={item.id}
                  className="flex min-w-0 flex-col gap-2 rounded border border-gray-200 p-2"
                  data-testid="topicconfig.filter"
                  data-filter={item.id}
                >
                  <label className="flex min-w-0 flex-col gap-1 text-sm text-theme-text">
                    {t('topicconfig.boards.filter-name')}
                    <input
                      className={INPUT}
                      value={item.name}
                      maxLength={60}
                      disabled={busy}
                      onChange={(event) => change(item.id, { name: event.target.value })}
                      data-testid="topicconfig.filter.name"
                    />
                  </label>
                  <label className="flex min-w-0 flex-col gap-1 text-sm text-theme-text">
                    {t('topicconfig.boards.filter-query')}
                    <input
                      className={`${INPUT} font-mono`}
                      value={item.query}
                      maxLength={QUERY_MAX}
                      disabled={busy}
                      onChange={(event) => change(item.id, { query: event.target.value })}
                      data-testid="topicconfig.filter.query"
                    />
                  </label>
                  <div className="flex min-w-0 flex-wrap items-center gap-4">
                    <label className="flex min-h-11 items-center gap-2 text-sm text-theme-text">
                      <input
                        type="checkbox"
                        checked={item.pinned}
                        disabled={busy}
                        onChange={(event) => change(item.id, { pinned: event.target.checked })}
                        data-testid="topicconfig.filter.pinned"
                      />
                      {t('topicconfig.boards.filter-pinned')}
                    </label>
                    <button
                      type="button"
                      className={DIALOG_BUTTON}
                      disabled={busy}
                      onClick={() => setFilters((before) => before.filter((found) => found.id !== item.id))}
                      data-testid="topicconfig.filter.remove"
                    >
                      {t('topicconfig.boards.filter-remove')}
                    </button>
                  </div>
                  {problem?.id === item.id && (
                    <p className="text-sm text-theme-danger-text" role="alert" data-testid="topicconfig.filter.problem">
                      {problem.text}
                    </p>
                  )}
                </li>
              ))}
            </ul>
            {filters.length < QUICK_FILTERS_MAX && (
              <InfoRow
                info={
                  <Info topic={t('topicconfig.boards.filters')} testId="topicconfig.filters.intro">
                    {t('topicconfig.boards.filters-intro')}
                  </Info>
                }
              >
                <button
                  type="button"
                  className={DIALOG_BUTTON}
                  disabled={busy}
                  onClick={() =>
                    setFilters((before) => [...before, { id: uuid7(), name: '', query: '', pinned: false }])
                  }
                  data-testid="topicconfig.filters.add"
                >
                  {t('topicconfig.boards.filter-add')}
                </button>
              </InfoRow>
            )}
          </>
        )}
        {busy && (
          <p className="text-sm text-theme-text-body" role="status" data-testid="topicconfig.filters.saving">
            {t('topicconfig.boards.saving')}
          </p>
        )}
        {failure !== null && (
          <Failure
            code={failure}
            failed="topicconfig.boards.failed-save"
            onConflict={onConflict}
            testId="topicconfig.filters.failed"
          />
        )}
        <DialogActions>
          <button
            type="button"
            className={DIALOG_BUTTON}
            disabled={busy}
            onClick={onClose}
            data-testid="topicconfig.filters.cancel"
          >
            {t('topicconfig.cancel')}
          </button>
          {held.kind === 'set' && (
            <button type="submit" className={PRIMARY} aria-disabled={busy} data-testid="topicconfig.filters.save">
              {t('topicconfig.save')}
            </button>
          )}
        </DialogActions>
      </form>
    </Sheet>
  );
}
