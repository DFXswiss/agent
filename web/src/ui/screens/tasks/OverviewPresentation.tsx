// The two presentations of the authenticated task overview. Both consume already filtered and decrypted TaskItemData
// from TaskTable: no card reads a task or starts another request. The list keeps the shared WindowedList; every board
// stage receives its authoritative server list and owns its paging while this component keeps only a bounded card
// window. A title selects the desktop preview; on a phone, and for board cards, it opens the shared accessible Sheet.
import { useCallback, useEffect, useId, useMemo, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { selectQuestion, type Question } from '../../../core/attention/view';
import { isAnalysis } from '../../../core/analysis/analysis';
import { parseTime } from '../../../core/encoding/time';
import { formatClock, formatEventTime, formatNumber, localTimeZone, type I18n } from '../../../core/i18n';
import type { ListId } from '../../../core/lists/ids';
import { taskModes } from '../../../core/modes/modes';
import { overviewOf, type AttentionRow } from '../../../core/store/slices/attention';
import type { Title } from '../../../core/tasks/directory';
import { PAGE_SIZE } from '../../../core/tasks/list';
import { AnalysisBadge } from '../../analysis/AnalysisBadge';
import { AgentName } from '../../agents/AgentName';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { WindowedList, type RowAttributes, type RowProps } from '../../lists/WindowedList';
import { ModeChips } from '../../modes/ModeChips';
import { Sheet } from '../../responsive/Sheet';
import { useAppEnv } from '../../shell/context';
import { stageOf, waitsForAnswer, type BoardStage } from './board';
import { OverviewActivity, StageRing } from './StageRing';
import {
  ROW_AGENT,
  sameTaskItem,
  RowFigures,
  type TaskItemData,
  taskHref,
  taskKey,
  TaskTitle,
  useTaskAgent,
} from './TaskItem';
import { StatusBadge, UrgencyBadge } from './tickets';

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
  readonly choose: (item: TaskItemData) => void;
}

interface BoardItem extends TaskItemData {
  readonly choose: (item: TaskItemData) => void;
}

const samePreviewItem = (a: PreviewItem, b: PreviewItem): boolean =>
  a.selected === b.selected && a.choose === b.choose && sameTaskItem(a, b);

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

function ListSummary({ item, choose }: { readonly item: TaskItemData; readonly choose: () => void }) {
  const { t } = useI18n();
  const agent = useTaskAgent(item);
  const stage = stageOf(agent);
  return (
    <article className="dw-task-row">
      <div className="dw-task-title-cell">
        <button type="button" className="dw-task-link" onClick={choose} data-testid="tasks.row.preview">
          <TaskTitle title={item.title} />
        </button>
        {item.figures ? <RowFigures row={item.row} /> : null}
      </div>
      <span className="dw-task-cell">
        <span className="dw-task-cell-label">{t('tasks.columns.workgroup')}</span>
        <span data-testid="tasks.row.wg" data-wg={item.row.wg_id}>
          {item.workgroup}
        </span>
      </span>
      <span className="dw-task-cell">
        <span className="dw-task-cell-label">{t('tasks.columns.state')}</span>
        <StageRing stage={stage} testId="tasks.row.state" state={item.row.state} agent={agent} />
      </span>
      <span className="dw-task-cell dw-task-activity-cell">
        <span className="dw-task-cell-label">{t('tasks.columns.activity')}</span>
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
      <button type="button" className="dw-task-card-title" onClick={choose} data-testid="tasks.board.card.title">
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

function Summary({
  item,
  choose,
  board = false,
}: {
  readonly item: TaskItemData;
  readonly choose: () => void;
  readonly board?: boolean;
}) {
  return board ? <BoardSummary item={item} choose={choose} /> : <ListSummary item={item} choose={choose} />;
}

function PreviewRow({ item }: RowProps<PreviewItem>) {
  return <Summary item={item} choose={() => item.choose(item)} />;
}

function BoardRow({ item }: RowProps<BoardItem>) {
  return <Summary item={item} choose={() => item.choose(item)} board />;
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
        <StageRing stage={stage} testId="tasks.preview.state" state={item.row.state} agent={agent} />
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
          <AgentName
            row={item.row}
            ids={ROW_AGENT}
            dedupeAutomaticAgainst={item.title.status === 'verified' ? item.title.text : undefined}
          />
        </Fact>
        {taskModes(item.row).length > 0 ? (
          <Fact label={t('tasks.preview.modes')}>
            <ModeChips row={item.row} testId="tasks.row.modes" />
          </Fact>
        ) : null}
        <Fact label={t('tasks.preview.ticket')}>
          <StatusBadge row={item.row} testId="tasks.row.status" />
        </Fact>
        <Fact label={t('tasks.preview.urgency')}>
          <UrgencyBadge row={item.row} testId="tasks.row.urgency" />
        </Fact>
        {assignee != null ? (
          <Fact label={t('tasks.preview.person')}>
            <span data-testid="tasks.row.person" data-person={item.row.assignee_id}>
              {t('tickets.row.person', { name: assignee })}
            </span>
          </Fact>
        ) : null}
        {topic != null ? (
          <Fact label={t('tasks.preview.topic')}>
            <span data-testid="tasks.row.topic" data-topic={item.row.topic_id}>
              {t('tickets.row.topic', { name: topic })}
            </span>
          </Fact>
        ) : null}
        {isAnalysis(item.row) ? (
          <Fact label={t('tasks.preview.analysis')}>
            <AnalysisBadge row={item.row} testId="tasks.row.analysis" />
          </Fact>
        ) : null}
        <Fact label={t('tasks.preview.created')}>
          <time dateTime={item.row.created_at} title={createdFull} data-testid="tasks.preview.created">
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

interface Props {
  readonly presentation: OverviewPresentation;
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
    () => items.map((item): PreviewItem => ({ ...item, selected: item.row.task_id === selectedTaskId, choose })),
    [items, selectedTaskId, choose],
  );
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
      <section className="dw-board-stage" data-testid={`tasks.board.stage.${stage}`}>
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
        <div className="dw-task-list-layout">
          <div className="dw-task-list-frame" data-testid="tasks.list.frame">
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
          </div>
          {selected !== null && !previewSheet && (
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
            <div className="dw-task-board">
              {STAGES.map((stage) => (
                <div key={stage}>{renderStage(stage)}</div>
              ))}
            </div>
          )}
        </div>
      )}
      {modalSelected !== null && (
        <Sheet title={shownTitle(modalSelected.title, t)} testId="tasks.preview.modal" onClose={() => setModalId(null)}>
          <Details item={modalSelected} />
          <button
            type="button"
            className="dw-btn dw-btn-ghost min-h-11 self-start"
            onClick={() => setModalId(null)}
            data-testid="tasks.preview.close"
          >
            {t('tasks.preview.close')}
          </button>
        </Sheet>
      )}
    </>
  );
}
