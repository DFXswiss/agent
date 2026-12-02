// The two presentations of the authenticated task overview. Both consume already filtered and decrypted TaskItemData
// from TaskTable: no card reads a task or starts another request. The list keeps the shared WindowedList; every board
// stage receives its authoritative server list and owns its paging while this component keeps only a bounded card
// window. A title selects the desktop preview; on a phone, and for board cards, it opens the shared accessible Sheet.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { mainHandle, taskNumber } from '../../../core/agents/name';
import { selectQuestion } from '../../../core/attention/view';
import type { ListId } from '../../../core/lists/ids';
import { formatNumber } from '../../../core/i18n';
import type { AttentionRow } from '../../../core/store/slices/attention';
import { PAGE_SIZE } from '../../../core/tasks/list';
import { taskStatus, taskUrgency } from '../../../core/tasks/tickets';
import { AnalysisBadge } from '../../analysis/AnalysisBadge';
import { useAgentLabel, useLabelText } from '../../agents/AgentName';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { WindowedList, type RowAttributes, type RowProps } from '../../lists/WindowedList';
import { ModeChips } from '../../modes/ModeChips';
import { Sheet } from '../../responsive/Sheet';
import { useAppEnv } from '../../shell/context';
import { sameTaskItem, TaskActivity, type TaskItemData, taskHref, taskKey, TaskState, TaskTitle } from './TaskItem';
import { StatusBadge, UrgencyBadge } from './tickets';

export type OverviewPresentation = 'list' | 'board';
export type BoardStage = 'waiting' | 'working' | 'no-agent' | 'closed';

const STAGES: readonly BoardStage[] = ['waiting', 'working', 'no-agent', 'closed'];
const PHONE = '(max-width: 767px)';
const PREVIEW_SHEET = '(max-width: 1179px)';
const BOARD_WINDOW = 50;
const LIST_WINDOW = 200;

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

const samePreviewItem = (a: PreviewItem, b: PreviewItem): boolean =>
  a.selected === b.selected && a.choose === b.choose && sameTaskItem(a, b);

const previewAttributes = (item: PreviewItem): RowAttributes => ({
  className: `border-b border-gray-100 ${item.selected ? 'bg-[var(--primary-soft)]' : ''}`,
  'data-testid': 'tasks.row',
  'data-task': item.row.task_id,
});

function ListSummary({ item, choose }: { readonly item: TaskItemData; readonly choose: () => void }) {
  const { t } = useI18n();
  const agent = useAgentLabel(item.row);
  const agentText = useLabelText();
  const number = taskNumber(item.row);
  const duplicateAgent =
    agent.status === 'automatic' && item.title.status === 'verified' && agent.text === item.title.text;
  const status = taskStatus(item.row);
  const urgency = taskUrgency(item.row);
  const owner = item.owner ?? t('tasks.owner.unknown');
  return (
    <article className="dw-task-row">
      <div className="dw-task-title-cell">
        <button
          type="button"
          className="min-h-11 min-w-0 text-left text-[var(--text)]"
          onClick={choose}
          data-testid="tasks.row.preview"
        >
          <TaskTitle title={item.title} />
        </button>
        {!duplicateAgent && (
          <span
            className="inline-flex flex-wrap items-baseline gap-x-1 text-sm text-gray-700"
            data-testid="tasks.row.agent"
          >
            <span
              className={agent.status === 'given' || agent.status === 'automatic' ? '' : 'text-gray-500'}
              data-testid="tasks.row.agent.name"
              data-status={agent.status}
            >
              {agentText(agent)}
            </span>
            {number !== null && (
              <span className="text-gray-600 tabular-nums" data-testid="tasks.row.agent.handle">
                {mainHandle(number)}
              </span>
            )}
          </span>
        )}
        <ModeChips row={item.row} testId="tasks.row.modes" />
        <span className="flex flex-wrap items-center gap-x-2 gap-y-1" data-testid="tasks.row.ticket">
          {(status !== 'todo' || item.row.main_session_id === null) && (
            <StatusBadge row={item.row} testId="tasks.row.status" />
          )}
          {urgency !== 'normal' && <UrgencyBadge row={item.row} testId="tasks.row.urgency" />}
          {item.assignee !== null && item.assignee !== undefined && (
            <span className="text-xs text-gray-700" data-testid="tasks.row.person" data-person={item.row.assignee_id}>
              {t('tickets.row.person', { name: item.assignee })}
            </span>
          )}
          {item.topic !== null && item.topic !== undefined && (
            <span className="text-xs text-gray-700" data-testid="tasks.row.topic" data-topic={item.row.topic_id}>
              {t('tickets.row.topic', { name: item.topic })}
            </span>
          )}
        </span>
        <AnalysisBadge row={item.row} testId="tasks.row.analysis" />
        <Link
          className="dw-task-open"
          to={taskHref(item)}
          aria-label={t('tasks.preview.open')}
          data-testid="tasks.row.open"
        >
          <span aria-hidden="true">&#8599;</span>
        </Link>
      </div>
      <span className="dw-task-cell text-sm text-gray-700">
        <span className="dw-task-cell-label">{t('tasks.columns.workgroup')}</span>
        <span data-testid="tasks.row.wg" data-wg={item.row.wg_id}>
          {item.workgroup ?? t('tasks.wg.unnamed')}
        </span>
      </span>
      <span className="dw-task-cell">
        <span className="dw-task-cell-label">{t('tasks.columns.state')}</span>
        <TaskState item={item} />
      </span>
      <span className="dw-task-cell dw-task-activity-cell">
        <span className="dw-task-cell-label">{t('tasks.columns.activity')}</span>
        <span className="text-sm text-gray-700" data-testid="tasks.row.owner">
          {owner}
        </span>
        <TaskActivity item={item} />
      </span>
    </article>
  );
}

function TaskQuestion({
  wg,
  row,
  variant,
}: {
  readonly wg: string;
  readonly row: AttentionRow;
  readonly variant: 'board' | 'preview';
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const select = useMemo(() => selectQuestion(wg, row), [wg, row]);
  const question = useStore(select, app.store);
  if (question.status !== 'verified') return null;
  if (variant === 'preview')
    return (
      <section className="flex flex-col gap-1">
        <h2 className="text-sm font-medium text-gray-800" data-testid="tasks.preview.question-heading">
          {t('tasks.preview.question')}
        </h2>
        <p className="whitespace-pre-wrap text-sm text-gray-800" data-testid="tasks.preview.question">
          {question.text}
        </p>
      </section>
    );
  return (
    <p className="dw-task-card-question whitespace-pre-wrap text-sm text-gray-800" data-testid="tasks.board.question">
      {question.text}
    </p>
  );
}

function BoardSummary({ item, choose }: { readonly item: TaskItemData; readonly choose: () => void }) {
  const { t } = useI18n();
  const owner = item.owner ?? t('tasks.owner.unknown');
  return (
    <article className="dw-task-card" data-testid="tasks.row" data-task={item.row.task_id}>
      <div className="dw-task-title-cell">
        <button
          type="button"
          className="min-h-11 min-w-0 text-left text-[var(--text)]"
          onClick={choose}
          data-testid="tasks.board.card.title"
        >
          <TaskTitle title={item.title} />
        </button>
      </div>
      <span className="dw-task-cell text-sm text-gray-700" data-testid="tasks.row.wg" data-wg={item.row.wg_id}>
        {item.workgroup ?? t('tasks.wg.unnamed')}
      </span>
      <span className="dw-task-card-meta">
        <span data-testid="tasks.row.owner">{owner}</span>
        <TaskActivity item={item} />
      </span>
      {item.attention !== null && <TaskQuestion wg={item.row.wg_id} row={item.attention} variant="board" />}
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

function Preview({ item }: { readonly item: TaskItemData }) {
  const { t } = useI18n();
  return (
    <div className="flex flex-col gap-4" data-testid="tasks.preview">
      <TaskTitle title={item.title} testId="tasks.preview.title" />
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-3 text-sm">
        <dt className="text-gray-600">{t('tasks.preview.workgroup')}</dt>
        <dd data-testid="tasks.preview.workgroup">{item.workgroup}</dd>
        <dt className="text-gray-600">{t('tasks.preview.state')}</dt>
        <dd>
          <TaskState item={item} testId="tasks.preview.state" />
        </dd>
        <dt className="text-gray-600">{t('tasks.preview.owner')}</dt>
        <dd data-testid="tasks.preview.owner">{item.owner ?? t('tasks.owner.unknown')}</dd>
        <dt className="text-gray-600">{t('tasks.preview.activity')}</dt>
        <dd>
          <TaskActivity item={item} testId="tasks.preview.activity" />
        </dd>
      </dl>
      {item.attention !== null && <TaskQuestion wg={item.row.wg_id} row={item.attention} variant="preview" />}
      <Link className="dw-btn dw-btn-primary min-h-11 self-start" to={taskHref(item)} data-testid="tasks.preview.open">
        {t('tasks.preview.open')}
      </Link>
    </div>
  );
}

interface Props {
  readonly presentation: OverviewPresentation;
  /** Common filters of the four board lists; changes reset only an empty automatic phone choice. */
  readonly selectionKey: string;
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
  listId,
  items,
  stages,
  hasMore,
  loading,
  onLoadMore,
}: Props) {
  const { t, locale } = useI18n();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [modal, setModal] = useState(false);
  const closeWideListPreview = useCallback(
    (matches: boolean) => {
      if (!matches && presentation === 'list') setModal(false);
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
  const [windows, setWindows] = useState<Readonly<Record<BoardStage, number>>>(() => ({
    waiting: 0,
    working: 0,
    'no-agent': 0,
    closed: 0,
  }));
  const selected = items.find((item) => item.row.task_id === selectedId) ?? items[0] ?? null;
  const choose = useCallback(
    (item: TaskItemData) => {
      setSelectedId(item.row.task_id);
      if (previewSheet || presentation === 'board') setModal(true);
    },
    [previewSheet, presentation],
  );
  const firstPopulated = STAGES.find((stage) => stages[stage].items.length > 0) ?? mobileSelection.stage;
  const changedSelection = mobileSelection.key !== selectionKey;
  const mobileStage =
    (changedSelection || !mobileSelection.manual) && stages[mobileSelection.stage].items.length === 0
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
  const renderStage = (stage: BoardStage) => {
    const data = stages[stage];
    const all = data.items;
    const lastWindow = Math.max(0, Math.floor((all.length - 1) / BOARD_WINDOW) * BOARD_WINDOW);
    const start = Math.min(windows[stage], lastWindow);
    const shown = all.slice(start, start + BOARD_WINDOW);
    return (
      <section className="dw-board-stage" data-testid={`tasks.board.stage.${stage}`}>
        <header>
          <h2>{t(`tasks.board.stage.${stage}`)}</h2>
          <span>{formatNumber(all.length, locale)}</span>
        </header>
        <div className="dw-board-cards">
          {shown.map((item) => (
            <div key={taskKey(item)} data-testid="tasks.board.card">
              <Summary item={item} choose={() => choose(item)} board />
            </div>
          ))}
          {shown.length === 0 && <p className="p-4 text-sm text-gray-600">{t('tasks.board.empty')}</p>}
        </div>
        {(start > 0 || start + BOARD_WINDOW < all.length) && (
          <div className="flex flex-wrap gap-2 p-2">
            {start > 0 && (
              <button
                type="button"
                className="dw-btn dw-btn-ghost min-h-11"
                onClick={() => setWindows({ ...windows, [stage]: Math.max(0, start - BOARD_WINDOW) })}
              >
                {t('tasks.board.newer')}
              </button>
            )}
            {start + BOARD_WINDOW < all.length && (
              <button
                type="button"
                className="dw-btn dw-btn-ghost min-h-11"
                onClick={() => setWindows({ ...windows, [stage]: start + BOARD_WINDOW })}
              >
                {t('tasks.board.older')}
              </button>
            )}
          </div>
        )}
        {data.moreAvailable && (
          <p className="p-2 text-sm text-gray-600" data-testid={`tasks.board.loaded.${stage}`}>
            {t('tasks.board.loaded-more', { count: formatNumber(all.length, locale) })}
          </p>
        )}
        {data.hasMore && (
          <button
            type="button"
            className="m-2 min-h-11 self-start text-blue-800 underline disabled:text-gray-500"
            onClick={data.onLoadMore}
            disabled={data.loading}
            aria-busy={data.loading}
            data-testid={`tasks.more.${stage}`}
          >
            {t(data.loading ? 'lists.loading' : 'lists.load-more')}
          </button>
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
          {selected !== null && (
            <aside className="dw-card dw-task-preview self-start p-5" aria-label={t('tasks.preview.heading')}>
              <Preview item={selected} />
            </aside>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-3" data-testid="tasks.board">
          {phone ? (
            <>
              <label className="flex flex-col gap-1">
                <span className="text-sm">{t('tasks.board.stage')}</span>
                <select
                  className="min-h-11 rounded border border-gray-300 px-2"
                  value={mobileStage}
                  onChange={(event) =>
                    setMobileSelection({ stage: event.target.value as BoardStage, key: selectionKey, manual: true })
                  }
                  data-testid="tasks.board.stage-select"
                >
                  {STAGES.map((stage) => (
                    <option key={stage} value={stage}>
                      {t(`tasks.board.stage.${stage}`)} ({formatNumber(stages[stage].items.length, locale)})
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
      {modal && selected !== null && (
        <Sheet title={t('tasks.preview.heading')} testId="tasks.preview.modal" onClose={() => setModal(false)}>
          <Preview item={selected} />
          <button
            type="button"
            className="dw-btn dw-btn-ghost min-h-11 self-start"
            onClick={() => setModal(false)}
            data-testid="tasks.preview.close"
          >
            {t('tasks.preview.close')}
          </button>
        </Sheet>
      )}
    </>
  );
}
