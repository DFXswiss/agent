// The two presentations of the authenticated task overview. Both consume already filtered and decrypted TaskItemData
// from TaskTable: no card reads a task or starts another request. The list keeps the shared WindowedList; every board
// stage receives its authoritative server list and owns its paging while this component keeps only a bounded card
// window. A title selects the desktop preview; at 860 px and below, and for board cards, it opens the preview dialog.
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router-dom';
import type { AgentState } from '../../../core/attention/agent-state';
import { selectQuestion, type Question } from '../../../core/attention/view';
import { mainHandle, taskNumber } from '../../../core/agents/name';
import { isAnalysis } from '../../../core/analysis/analysis';
import { parseTime } from '../../../core/encoding/time';
import { formatClock, formatEventTime, formatNumber, localTimeZone, type I18n } from '../../../core/i18n';
import type { ListId } from '../../../core/lists/ids';
import { taskModes } from '../../../core/modes/modes';
import {
  overviewOf,
  situationOf as attentionSituationOf,
  type AttentionRow,
} from '../../../core/store/slices/attention';
import type { Title } from '../../../core/tasks/directory';
import { OVERVIEWS, type Overview } from '../../../core/tasks/filters';
import { PAGE_SIZE } from '../../../core/tasks/list';
import { taskStatus, taskUrgency } from '../../../core/tasks/tickets';
import { trapKey, useInitialFocus } from '../../a11y/focus';
import { AnalysisBadge } from '../../analysis/AnalysisBadge';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { WindowedList, type RowAttributes, type RowProps } from '../../lists/WindowedList';
import { ModeChips } from '../../modes/ModeChips';
import { useAppEnv } from '../../shell/context';
import { BOARD_OF_SITUATION, stageOf, waitsForAnswer, type BoardStage } from './board';
import { OverviewActivity, StageRing, type TaskSituation } from './StageRing';
import { sameTaskItem, RowFigures, type TaskItemData, taskHref, taskKey, TaskTitle, useTaskAgent } from './TaskItem';

export type OverviewPresentation = 'list' | 'board';
export type { BoardStage } from './board';

const STAGES: readonly BoardStage[] = ['waiting', 'working', 'no-agent', 'closed'];
/** One column, chosen with the stage select, from the template's phone width. */
const PHONE = '(max-width: 860px)';
/** Below this width the list preview is the shared sheet; from 861 px it is the sticky column. */
const PREVIEW_SHEET = '(max-width: 860px)';
const BOARD_WINDOW = 50;
const LIST_WINDOW = 200;
const BOARD_LIST_IDS: Readonly<Record<BoardStage, ListId>> = {
  waiting: 'tasks.board.waiting',
  working: 'tasks.board.working',
  'no-agent': 'tasks.board.no-agent',
  closed: 'tasks.board.closed',
};

function useMedia(query: string, onChange?: (matches: boolean) => void): boolean {
  const read = () => typeof window.matchMedia === 'function' && window.matchMedia(query).matches;
  const [matches, setMatches] = useState(read);
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const media = window.matchMedia(query);
    const change = () => {
      setMatches(media.matches);
      onChange?.(media.matches);
    };
    media.addEventListener('change', change);
    return () => media.removeEventListener('change', change);
  }, [onChange, query]);
  return matches;
}

interface PreviewItem extends TaskItemData {
  readonly selected: boolean;
  /** At ≤860 px the title opens the preview dialog instead of marking the row. */
  readonly sheet: boolean;
  readonly choose: (item: TaskItemData) => void;
}

interface BoardItem extends TaskItemData {
  readonly choose: (item: TaskItemData) => void;
}

const samePreviewItem = (a: PreviewItem, b: PreviewItem): boolean =>
  a.selected === b.selected && a.sheet === b.sheet && a.choose === b.choose && sameTaskItem(a, b);

const sameBoardItem = (a: BoardItem, b: BoardItem): boolean => a.choose === b.choose && sameTaskItem(a, b);

const previewAttributes = (item: PreviewItem): RowAttributes => ({
  className: item.selected ? 'is-selected' : '',
  'data-testid': 'tasks.row',
  'data-task': item.row.task_id,
});

const boardAttributes = (item: BoardItem): RowAttributes => ({
  'data-testid': 'tasks.board.card',
  'data-task': item.row.task_id,
});

/** Sheet title: the verified text, or the same loading and unverifiable words as the title itself. */
function shownTitle(title: Title, t: I18n['t']): string {
  if (title.status === 'verified') return title.text;
  if (title.status === 'missing') return t('tasks.title.loading');
  return t('tasks.title.unverifiable', { code: title.code });
}

const isOverview = (value: string | null | undefined): value is Overview =>
  value !== null && value !== undefined && (OVERVIEWS as readonly string[]).includes(value);

const SITUATION_OF_AGENT: Readonly<Partial<Record<AgentState, Overview>>> = {
  assigned: 'person',
  merge: 'merge',
  working: 'working',
  starting: 'working',
  failed: 'stuck',
  paused: 'paused',
  result: 'result',
  none: 'todo',
};

/** Exact situation established by the authoritative list, attention record or unambiguous agent state. */
function knownSituation(item: TaskItemData, agent: AgentState): TaskSituation | null {
  if (item.row.state === 'closed') return 'closed';
  if (isOverview(item.overview)) return item.overview;
  const attentionSituation = item.attention === null ? null : attentionSituationOf(item.attention);
  if (attentionSituation !== null) {
    const expectedStage = item.overview === 'waiting' ? 'waiting' : item.overview === 'no_agent' ? 'no-agent' : null;
    if (expectedStage === null || BOARD_OF_SITUATION[attentionSituation] === expectedStage) return attentionSituation;
  }
  return SITUATION_OF_AGENT[agent] ?? null;
}

function ListSummary({ item }: { readonly item: PreviewItem }) {
  const { t } = useI18n();
  const agent = useTaskAgent(item);
  const stage = stageOf(agent);
  const situation = knownSituation(item, agent);
  return (
    <article className="dw-task-row">
      <div className="dw-task-title-cell">
        <button
          type="button"
          className="dw-task-link"
          onClick={() => item.choose(item)}
          data-testid="tasks.row.preview"
          aria-current={item.selected && !item.sheet ? 'true' : undefined}
          aria-haspopup={item.sheet ? 'dialog' : undefined}
        >
          <TaskTitle title={item.title} />
        </button>
        {item.figures ? <RowFigures row={item.row} /> : null}
      </div>
      <span className="dw-task-cell" data-label={t('tasks.columns.workgroup')}>
        <span className="dw-task-cell-label">{t('tasks.columns.workgroup')}</span>
        <span data-testid="tasks.row.wg" data-wg={item.row.wg_id}>
          {item.workgroup}
        </span>
      </span>
      <span className="dw-task-cell" data-label={t('tasks.columns.state')}>
        <span className="dw-task-cell-label">{t('tasks.columns.state')}</span>
        <StageRing stage={stage} situation={situation} testId="tasks.row.state" state={item.row.state} agent={agent} />
      </span>
      <span className="dw-task-cell dw-task-activity-cell" data-label={t('tasks.preview.activity')}>
        <span className="dw-task-cell-label">{t('tasks.preview.activity')}</span>
        <OverviewActivity stage={stage} at={item.row.last_activity_at} now={item.now} testId="tasks.row.activity" />
      </span>
    </article>
  );
}

const MISSING_QUESTION: Question = { status: 'missing' };
const missingQuestion = (): Question => MISSING_QUESTION;

/** Verified question text when this card is allowed to show one; otherwise nothing. */
function useShownQuestion(item: TaskItemData): string | null {
  const { app } = useAppEnv();
  const attention = item.attention;
  const overview = item.overview ?? null;
  const wg = item.row.wg_id;
  const select = useMemo(() => {
    if (attention === null || !waitsForAnswer(overview) || overviewOf(attention) !== 'waiting') return missingQuestion;
    return selectQuestion(wg, attention);
  }, [attention, overview, wg]);
  const question = useStore(select, app.store);
  return question.status === 'verified' ? question.text : null;
}

function TaskQuestion({ wg, row }: { readonly wg: string; readonly row: AttentionRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const select = useMemo(() => selectQuestion(wg, row), [wg, row]);
  const question = useStore(select, app.store);
  if (question.status !== 'verified') return null;
  return (
    <section className="dw-task-question">
      <h3 data-testid="tasks.preview.question-heading">{t('tasks.preview.question')}</h3>
      <p className="whitespace-pre-wrap" data-testid="tasks.preview.question">
        {question.text}
      </p>
    </section>
  );
}

function BoardSummary({ item, choose }: { readonly item: TaskItemData; readonly choose: () => void }) {
  const { t } = useI18n();
  const agent = useTaskAgent(item);
  const stage = stageOf(agent);
  const question = useShownQuestion(item);
  const owner = item.owner ?? t('tasks.preview.unassigned');
  const activity = (
    <OverviewActivity stage={stage} at={item.row.last_activity_at} now={item.now} testId="tasks.row.activity" />
  );
  return (
    <article className="dw-task-card" data-testid="tasks.row">
      <button
        type="button"
        className="dw-task-card-title"
        onClick={choose}
        data-testid="tasks.board.card.title"
        aria-haspopup="dialog"
      >
        <TaskTitle title={item.title} />
      </button>
      <span className="dw-task-card-meta">
        <span data-testid="tasks.row.wg" data-wg={item.row.wg_id}>
          {item.workgroup}
        </span>
        {question !== null ? activity : null}
      </span>
      {question !== null ? (
        <p className="dw-task-card-question whitespace-pre-wrap" data-testid="tasks.board.question">
          {question}
        </p>
      ) : (
        <span className="dw-task-card-meta">
          <span data-testid="tasks.row.owner">{owner}</span>
          {activity}
        </span>
      )}
    </article>
  );
}

function PreviewRow({ item }: RowProps<PreviewItem>) {
  return <ListSummary item={item} />;
}

function BoardRow({ item }: RowProps<BoardItem>) {
  return <BoardSummary item={item} choose={() => item.choose(item)} />;
}

function Fact({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function Details({ item, headingId }: { readonly item: TaskItemData; readonly headingId?: string }) {
  const { t, locale } = useI18n();
  const agent = useTaskAgent(item);
  const stage = stageOf(agent);
  const situation = knownSituation(item, agent);
  const number = taskNumber(item.row);
  const status = taskStatus(item.row);
  const urgency = taskUrgency(item.row);
  const created = parseTime(item.row.created_at);
  const zone = localTimeZone();
  const createdFull = formatEventTime(created, { locale, timeZone: zone, now: item.now });
  const attention = item.attention;
  const assignee = item.assignee;
  const topic = item.topic;
  return (
    <div className="dw-task-preview-body" data-testid="tasks.preview">
      <div className="dw-task-preview-title">
        {headingId !== undefined && (
          <h2 id={headingId}>
            <TaskTitle title={item.title} testId="tasks.preview.title" />
          </h2>
        )}
        <StageRing
          stage={stage}
          situation={situation}
          testId="tasks.preview.state"
          state={item.row.state}
          agent={agent}
        />
      </div>
      <dl className="dw-task-facts">
        <Fact label={t('tasks.columns.workgroup')}>
          <span data-wg={item.row.wg_id}>{item.workgroup}</span>
        </Fact>
        <Fact label={t('tasks.preview.owner')}>
          <span data-testid="tasks.row.owner">{item.owner ?? t('tasks.preview.unassigned')}</span>
        </Fact>
        <Fact label={t('tasks.preview.activity')}>
          <OverviewActivity
            stage={stage}
            at={item.row.last_activity_at}
            now={item.now}
            testId="tasks.preview.activity"
          />
        </Fact>
        <Fact label={t('tasks.preview.agent')}>
          <span className="dw-mono-value" data-testid="tasks.row.agent">
            {number === null ? (
              t('tickets.panel.none')
            ) : (
              <span data-testid="tasks.row.agent.handle">{mainHandle(number)}</span>
            )}
          </span>
        </Fact>
        {taskModes(item.row).length > 0 ? (
          <Fact label={t('tasks.preview.modes')}>
            <ModeChips row={item.row} testId="tasks.row.modes" />
          </Fact>
        ) : null}
        <Fact label={t('tasks.preview.ticket')}>
          <span data-testid="tasks.row.status" data-status={status}>
            {t(`tickets.status.${status}`)}
          </span>
        </Fact>
        <Fact label={t('tasks.preview.urgency')}>
          <span data-testid="tasks.row.urgency" data-urgency={urgency}>
            {t(`tickets.urgency.${urgency}`)}
          </span>
        </Fact>
        {assignee != null ? (
          <Fact label={t('tasks.preview.person')}>
            <span data-testid="tasks.row.person" data-person={item.row.assignee_id}>
              {assignee}
            </span>
          </Fact>
        ) : null}
        {topic != null ? (
          <Fact label={t('tasks.preview.topic')}>
            <span data-testid="tasks.row.topic" data-topic={item.row.topic_id}>
              {topic}
            </span>
          </Fact>
        ) : null}
        {isAnalysis(item.row) ? (
          <Fact label={t('tasks.preview.analysis')}>
            <AnalysisBadge row={item.row} testId="tasks.row.analysis" />
          </Fact>
        ) : null}
        <Fact label={t('tasks.preview.created')}>
          <time
            className="dw-mono-value"
            dateTime={item.row.created_at}
            title={createdFull}
            data-testid="tasks.preview.created"
          >
            {formatClock(created, { locale, timeZone: zone, now: item.now })}
          </time>
        </Fact>
      </dl>
      {attention !== null && stage === 'waiting' ? <TaskQuestion wg={item.row.wg_id} row={attention} /> : null}
      <Link className="dw-btn dw-btn-ghost dw-task-open-full" to={taskHref(item)} data-testid="tasks.preview.open">
        {t('tasks.preview.open')}
      </Link>
    </div>
  );
}

/** Preview as a modal at 860 px and below, and a bottom sheet below 560 px. Focus returns to the opener on close. */
function TaskDialog({ item, onClose }: { readonly item: TaskItemData; readonly onClose: () => void }) {
  const { t } = useI18n();
  const titleId = useId();
  const box = useRef<HTMLDialogElement>(null);
  useInitialFocus(box as unknown as RefObject<HTMLElement | null>);
  return createPortal(
    <div className="dw-task-dialog-layer">
      <dialog
        ref={box}
        open
        className="dw-task-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="tasks.preview.modal"
        onKeyDown={(event) => trapKey(event, box.current!, onClose)}
      >
        <div className="dw-dialog-head">
          <h2 id={titleId}>{shownTitle(item.title, t)}</h2>
          <button
            type="button"
            className="dw-dialog-close"
            aria-label={t('tasks.preview.close-label')}
            onClick={onClose}
            data-testid="tasks.preview.close"
          >
            {t('tasks.preview.close')}
          </button>
        </div>
        <div className="dw-dialog-body">
          <Details item={item} />
        </div>
      </dialog>
    </div>,
    document.body,
  );
}

interface Props {
  readonly presentation: OverviewPresentation;
  /** Filter miss for the list card. The board keeps the table's own empty state. */
  readonly empty: ReactNode;
  /** Common filters of the four board lists; changes reset only an empty automatic phone choice. */
  readonly selectionKey: string;
  /** Every enabled authoritative board list has answered its first page. */
  readonly firstPagesReady: boolean;
  readonly listId: ListId;
  readonly items: readonly TaskItemData[];
  /** The four authoritative server lists of the board; ignored by the list presentation. */
  readonly stages: Readonly<Record<BoardStage, BoardStageData>>;
  readonly hasMore: boolean;
  readonly loading: boolean;
  readonly onLoadMore: () => void;
}

export interface BoardStageData {
  readonly items: readonly TaskItemData[];
  readonly hasMore: boolean;
  readonly moreAvailable: boolean;
  readonly loading: boolean;
  readonly onLoadMore: () => void;
}

export function OverviewPresentationView({
  presentation,
  selectionKey,
  firstPagesReady,
  listId,
  items,
  stages,
  hasMore,
  loading,
  onLoadMore,
  empty,
}: Props) {
  const { t, locale } = useI18n();
  const previewHeading = useId();
  const stageSelectId = useId();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [modalId, setModalId] = useState<string | null>(null);
  const closeWideListPreview = useCallback(
    (matches: boolean) => {
      if (!matches && presentation === 'list') setModalId(null);
    },
    [presentation],
  );
  const phone = useMedia(PHONE);
  const previewSheet = useMedia(PREVIEW_SHEET, closeWideListPreview);
  const [mobileSelection, setMobileSelection] = useState<{
    readonly stage: BoardStage;
    readonly key: string | null;
    readonly manual: boolean;
  }>({ stage: 'waiting', key: null, manual: false });
  const selected = items.find((item) => item.row.task_id === selectedId) ?? items[0] ?? null;
  const modalSelected = modalId === null ? null : (items.find((item) => item.row.task_id === modalId) ?? null);
  if (modalId !== null && modalSelected === null) setModalId(null);
  const choose = useCallback(
    (item: TaskItemData) => {
      setSelectedId(item.row.task_id);
      if (previewSheet || presentation === 'board') setModalId(item.row.task_id);
    },
    [previewSheet, presentation],
  );
  const firstPopulated = STAGES.find((stage) => stages[stage].items.length > 0) ?? mobileSelection.stage;
  const changedSelection = mobileSelection.key !== selectionKey;
  const mobileStage =
    firstPagesReady && (changedSelection || !mobileSelection.manual) && stages[mobileSelection.stage].items.length === 0
      ? firstPopulated
      : mobileSelection.stage;
  // React's guarded render adjustment keeps the choice in step with asynchronously loaded stages without an effect.
  if (changedSelection || mobileStage !== mobileSelection.stage)
    setMobileSelection({ stage: mobileStage, key: selectionKey, manual: false });
  const selectedTaskId = selected?.row.task_id;
  const listItems = useMemo(
    () =>
      items.map((item): PreviewItem => ({
        ...item,
        selected: item.row.task_id === selectedTaskId,
        sheet: previewSheet,
        choose,
      })),
    [items, selectedTaskId, previewSheet, choose],
  );
  const listEmpty = presentation === 'list' && items.length === 0;
  const boardItems = useMemo<Readonly<Record<BoardStage, readonly BoardItem[]>>>(() => {
    const itemsFor = (stage: BoardStage) => stages[stage].items.map((item): BoardItem => ({ ...item, choose }));
    return {
      waiting: itemsFor('waiting'),
      working: itemsFor('working'),
      'no-agent': itemsFor('no-agent'),
      closed: itemsFor('closed'),
    };
  }, [choose, stages]);
  const renderStage = (stage: BoardStage) => {
    const data = stages[stage];
    const all = boardItems[stage];
    return (
      <section key={stage} className="dw-board-stage" data-testid={`tasks.board.stage.${stage}`}>
        <header>
          <h2>{t(`tasks.board.stage.${stage}`)}</h2>
          <span>{formatNumber(all.length, locale)}</span>
        </header>
        <WindowedList
          key={`${stage}:${selectionKey}`}
          listId={BOARD_LIST_IDS[stage]}
          items={all}
          getKey={taskKey}
          Row={BoardRow}
          same={sameBoardItem}
          newest="start"
          size={BOARD_WINDOW}
          page={BOARD_WINDOW}
          maxRows={BOARD_WINDOW}
          testId={`tasks.board.list.${stage}`}
          testIds={{
            older: `tasks.board.${stage}.older`,
            newer: `tasks.board.${stage}.newer`,
            newest: `tasks.board.${stage}.newest`,
            loadMore: `tasks.board.${stage}.load-more`,
            status: `tasks.board.${stage}.status`,
          }}
          labels={{ older: 'tasks.board.older', newer: 'tasks.board.newer' }}
          className="dw-board-cards"
          rowAttributes={boardAttributes}
          rowHeight="lg"
          hasMore={data.hasMore}
          loading={data.loading}
          onLoadMore={data.onLoadMore}
          empty={<p className="dw-board-empty">{t('tasks.board.empty')}</p>}
        />
        {data.moreAvailable && !data.hasMore && (
          <p className="p-2 text-sm text-gray-600" data-testid={`tasks.board.loaded.${stage}`}>
            {t('tasks.board.more-available')}
          </p>
        )}
      </section>
    );
  };
  return (
    <>
      {presentation === 'list' ? (
        <div className={listEmpty ? 'dw-task-list-layout is-empty' : 'dw-task-list-layout'}>
          <div className="dw-task-list-frame" data-testid="tasks.list.frame">
            {listEmpty ? (
              <div className="dw-empty-state" data-testid="tasks.empty">
                {empty}
              </div>
            ) : (
              <>
                <div className="dw-task-list-head" aria-hidden="true">
                  <span>{t('tasks.columns.title')}</span>
                  <span>{t('tasks.columns.workgroup')}</span>
                  <span>{t('tasks.columns.state')}</span>
                  <span>{t('tasks.columns.activity')}</span>
                </div>
                <WindowedList
                  listId={listId}
                  items={listItems}
                  getKey={taskKey}
                  Row={PreviewRow}
                  same={samePreviewItem}
                  newest="start"
                  page={PAGE_SIZE}
                  maxRows={LIST_WINDOW}
                  testId="tasks.list"
                  testIds={{ loadMore: 'tasks.more' }}
                  className="dw-task-list"
                  rowAttributes={previewAttributes}
                  hasMore={hasMore}
                  loading={loading}
                  onLoadMore={onLoadMore}
                />
              </>
            )}
          </div>
          {selected !== null && !previewSheet && !listEmpty && (
            <aside className="dw-card dw-task-preview" aria-labelledby={previewHeading}>
              <Details item={selected} headingId={previewHeading} />
            </aside>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-3" data-testid="tasks.board">
          {phone ? (
            <>
              <label className="dw-board-phone" htmlFor={stageSelectId}>
                <span>{t('tasks.board.stage')}</span>
                <select
                  id={stageSelectId}
                  value={mobileStage}
                  onChange={(event) =>
                    setMobileSelection({ stage: event.target.value as BoardStage, key: selectionKey, manual: true })
                  }
                  data-testid="tasks.board.stage-select"
                >
                  {STAGES.map((stage) => (
                    <option key={stage} value={stage}>
                      {t('tasks.filter.stage.counted', {
                        label: t(`tasks.board.stage.${stage}`),
                        count: formatNumber(stages[stage].items.length, locale),
                      })}
                    </option>
                  ))}
                </select>
              </label>
              {renderStage(mobileStage)}
            </>
          ) : (
            <div className="dw-task-board">{STAGES.map(renderStage)}</div>
          )}
        </div>
      )}
      {modalSelected !== null && <TaskDialog item={modalSelected} onClose={() => setModalId(null)} />}
    </>
  );
}
